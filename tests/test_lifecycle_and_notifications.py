from __future__ import annotations

import base64
import sys
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.inbox_monitor import GmailInboxMonitor, classify_employer_email
from application_engine.lifecycle import LifecycleManager
from application_engine.notifications import CandidateNotifier
from core.process_lock import acquire_process_lock
from core.statuses import ApplicationStatus
from dashboard.local_server import create_app
from database.db import Database
from tracker.excel_manager import ExcelTrackerManager


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def _gmail_msg(gid: str, sender: str, subject: str, body: str, labels: list[str] | None = None) -> dict:
    return {
        "id": gid,
        "threadId": f"th_{gid}",
        "labelIds": labels or ["INBOX"],
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
                {"name": "Date", "value": "Thu, 25 Dec 2026 10:00:00 +0000"},
            ],
            "body": {"data": _b64(body)},
        },
    }


def _seed_app(db: Database, jid: str = "j_acme", comp: str = "AcmeCorp", title: str = "Software Engineer", status: str = "APPLIED") -> str:
    db.upsert_job({
        "job_id": jid, "source_name": "greenhouse", "source_job_id": jid,
        "ats_platform": "greenhouse", "company": comp, "title": title,
        "description": "Python backend", "location": "Bengaluru, India",
        "work_mode": "Onsite", "employment_type": "Full-time",
        "original_url": f"https://boards.greenhouse.io/acme/jobs/{jid}",
        "application_url": f"https://boards.greenhouse.io/acme/jobs/{jid}",
        "dedup_key": f"dk_{jid}", "content_hash": f"ch_{jid}",
    })
    app = db.get_or_create_application(jid, initial_status=status)
    return app["application_id"]


def test_full_lifecycle_transitions_precedence_and_timeline(tmp_path: Path):
    db = Database(tmp_path / "lc.db")
    aid = _seed_app(db, status=ApplicationStatus.APPLIED.value)
    mon = GmailInboxMonitor(db, MagicMock(expected_email="cand@example.com"))
    tracked, comps, doms = mon._known_targets()

    sequence = [
        ("m1", "Thank you for applying", "We have received your application for Software Engineer.", "APPLICATION_RECEIVED", "APPLICATION_RECEIVED"),
        ("m2", "Application status", "Your application is under review by our engineering team.", "UNDER_REVIEW", "UNDER_REVIEW"),
        ("m3", "Next round update", "You have been shortlisted for the next round at AcmeCorp!", "SHORTLISTED", "SHORTLISTED"),
        ("m4", "Coding Challenge", "Please complete the online assessment on HackerRank. Deadline: 2027-01-04 https://www.hackerrank.com/test/abc123", "ASSESSMENT_INVITATION", "ASSESSMENT_SCHEDULED"),
        ("m5", "Interview Invitation", "You are invited to an interview on Jan 10, 2027 at 10:30 AM IST. Join: https://meet.google.com/xyz-abcd-efg", "INTERVIEW_INVITATION", "INTERVIEW_SCHEDULED"),
        # Older/weaker ack MUST NOT downgrade INTERVIEW_SCHEDULED back to APPLICATION_RECEIVED!
        ("m6", "Received confirmation", "Thank you for applying!", "APPLICATION_RECEIVED", "INTERVIEW_SCHEDULED"),
    ]
    for gid, subj, body, exp_etype, exp_app_status in sequence:
        ev = mon.process_message_dict(
            _gmail_msg(gid, "AcmeCorp Careers <careers@acmecorp.com>", subj, body),
            tracked=tracked, companies=comps, domains=doms, candidate_email="cand@example.com",
        )
        assert ev is not None
        assert ev["event_type"] == exp_etype
        assert db.get_application(aid)["status"] == exp_app_status

    # Verify timeline distinguishes actual verified events from pending actions
    lm = LifecycleManager(db)
    tl = lm.get_application_timeline(aid)
    assert tl["ok"] is True
    assert any("gmail:m4" == e["evidence_source"] for e in tl["events"])
    assert any("gmail:m5" == e["evidence_source"] for e in tl["events"])

    # Verify Upcoming Events extracts deadline + shows "Time unknown" when date lacks time
    up = lm.list_upcoming_events()
    m4_ev = next(e for e in up["events"] if e["source"] == "gmail:m4")
    assert m4_ev["event_date"] == "2027-01-04"
    assert m4_ev["event_time"] == "Time unknown"
    assert "hackerrank.com" in m4_ev["meeting_url"]


def test_gmail_notification_format_dedup_and_retry(tmp_path: Path):
    db = Database(tmp_path / "notif.db")
    aid = _seed_app(db, comp="BetaTech", title="AI Engineer")
    gmail = MagicMock()
    # First call fails transiently -> must remain PENDING_RETRY!
    gmail.send_mime_message.side_effect = [
        {"sent": False, "error": "Temporary HTTP 503"},
        {"sent": True, "gmail_message_id": "g_sent_1"},
    ]
    notifier = CandidateNotifier(db, gmail, "candidate@example.com", allow_individual_override=True)
    event = {
        "gmail_message_id": "ev_001",
        "application_id": aid,
        "company": "BetaTech",
        "job_title": "AI Engineer",
        "previous_status": "UNDER_REVIEW",
        "new_status": "ASSESSMENT_SCHEDULED",
        "event_type": "ASSESSMENT_INVITATION",
        "sender": "recruiting@betatech.com",
        "subject": "Online Assessment",
        "deadline": "2027-01-04",
        "meeting_url": "https://www.hackerrank.com/test/beta",
        "next_action": "Complete assessment before deadline",
    }

    fail = notifier.notify_employer_event(event)
    assert fail["sent"] is False
    assert fail["status"] == "NOTIFY_FAILED_QUEUED_FOR_RETRY"

    # Retry succeeds once Gmail recovers
    retried = notifier.retry_pending_notifications()
    assert len(retried) == 1
    assert retried[0]["sent"] is True
    assert retried[0]["subject"] == "JOBHUNTER AI — BetaTech | AI Engineer | Assessment / Coding Test"
    sent_mime = gmail.send_mime_message.call_args[0][0]
    body_txt = sent_mime.get_content()
    assert "DEADLINE: 2027-01-04" in body_txt
    assert "https://www.hackerrank.com/test/beta" in body_txt
    assert "Human Intervention Required: YES" in body_txt

    # Duplicate send MUST be skipped!
    dup = notifier.notify_employer_event(event)
    assert dup["sent"] is False
    assert dup["status"] == "DUPLICATE_SKIPPED"
    assert gmail.send_mime_message.call_count == 2


def test_ambiguous_rejection_and_verified_offer_classification():
    # Ambiguous boilerplate must NOT classify as REJECTION
    ack = classify_employer_email(
        "Microsoft Careers <donotreply@email.careers.microsoft.com>",
        "Thank you for your application!",
        "Thank you for applying. If you see the job moved to inactive, you were not selected.",
        candidate_email="candidate@example.com",
    )
    assert ack["event_type"] == "APPLICATION_RECEIVED"

    rej = classify_employer_email(
        "recruiting@acmecorp.com",
        "Update on your application",
        "We regret to inform you that we will not be moving forward with your application.",
        candidate_email="candidate@example.com",
        known_companies={"acmecorp"},
    )
    assert rej["event_type"] == "REJECTION"

    off = classify_employer_email(
        "hiring@acmecorp.com",
        "Offer Letter — Software Engineer",
        "We are pleased to extend you an offer of employment for the Software Engineer role.",
        candidate_email="candidate@example.com",
        known_companies={"acmecorp"},
    )
    assert off["event_type"] == "OFFER"

    info = classify_employer_email(
        "hiring@acmecorp.com",
        "Additional documents required",
        "Please provide your updated transcript and resume to proceed.",
        candidate_email="candidate@example.com",
        known_companies={"acmecorp"},
    )
    assert info["event_type"] == "ADDITIONAL_INFO_REQUESTED"


def test_excel_includes_notification_history_sheet(tmp_path: Path):
    db = Database(tmp_path / "ex.db")
    aid = _seed_app(db)
    gmail = MagicMock()
    gmail.send_mime_message.return_value = {"sent": True, "gmail_message_id": "gm_123"}
    CandidateNotifier(db, gmail, "candidate@example.com", allow_individual_override=True).send_notification(
        notification_key="k1",
        application_id=aid,
        notification_type="UNDER_REVIEW",
        subject="JOBHUNTER AI — AcmeCorp | Software Engineer | Under Review",
        body="Moved to Under Review.",
        company="AcmeCorp",
        job_title="Software Engineer",
        previous_status="APPLIED",
        new_status="UNDER_REVIEW",
    )
    xlsx = ExcelTrackerManager(db, tmp_path / "tracker.xlsx").sync()
    wb = load_workbook(str(xlsx), read_only=True)
    assert "Notification History" in wb.sheetnames
    rows = list(wb["Notification History"].iter_rows(values_only=True))
    wb.close()
    assert len(rows) == 2
    assert rows[1][0] == "k1"
    assert rows[1][8] == "SENT"


def test_dashboard_my_applications_events_and_ops_lock():
    client = TestClient(create_app())
    r_ma = client.get("/api/my-applications?stage=email_sent")
    assert r_ma.status_code == 200
    d_ma = r_ma.json()
    assert d_ma["bucket_counts"]["email_sent"] >= 0
    # EMAIL_SENT must never be labeled Submitted — ATS-confirmed!
    for item in d_ma["applications"]:
        assert item["submission_verified"] is False
        assert "ATS-confirmed" not in item["lifecycle_stage"]

    # Timeline & upcoming events endpoints (checked when seeded data is present)
    if d_ma["applications"]:
        aid = d_ma["applications"][0]["application_id"]
        assert client.get(f"/api/applications/{aid}/timeline").status_code == 200
    assert client.get("/api/upcoming-events").status_code == 200
    assert client.get("/api/notifications").status_code == 200
    assert client.get("/api/ops/status").status_code == 200

    # Concurrent execution lock returns 409 LOCKED
    lock_file = ROOT / "logs" / "locks" / "monitor_applications.lock"
    with acquire_process_lock(lock_file, owner="pytest-concurrency"):
        r_lock = client.post("/api/ops/check-updates")
        assert r_lock.status_code == 409
        assert r_lock.json()["status"] == "LOCKED"
