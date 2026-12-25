from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.action_workflow import ActionWorkflowManager
from application_engine.notifications import CandidateNotifier
from application_engine.six_hour_report import REQUIRED_SHEETS, SixHourReportGenerator
from database.db import Database
from tracker.excel_manager import ExcelTrackerManager


def _seed_app(db: Database, jid: str, company: str = "Co", title: str = "SWE") -> str:
    db.upsert_job({
        "job_id": jid, "source_name": "lever", "source_job_id": jid,
        "ats_platform": "lever", "company": company, "title": title,
        "description": "Python FastAPI", "location": "Bengaluru, India",
        "work_mode": "Onsite", "employment_type": "Full-time",
        "original_url": f"https://jobs.lever.co/{company.lower()}/{jid}",
        "application_url": f"https://jobs.lever.co/{company.lower()}/{jid}/apply",
        "dedup_key": f"dk_{jid}", "content_hash": f"ch_{jid}",
    })
    return db.get_or_create_application(jid, initial_status="AWAITING_USER_INPUT")["application_id"]


def test_100_discoveries_100_status_changes_and_submission_send_zero_emails(tmp_path: Path):
    db = Database(tmp_path / "ln1.db")
    gmail = MagicMock()
    notifier = CandidateNotifier(db, gmail, "candidate@example.com")

    # 100 job discoveries -> 0 emails sent, all recorded as SUPPRESSED_BY_POLICY
    for i in range(100):
        r = notifier.send_notification(
            notification_key=f"disc:{i}", application_id=None,
            notification_type="JOB_DISCOVERED", subject=f"New Job {i}", body="...",
        )
        assert r["sent"] is False
        assert r["status"] == "SUPPRESSED_BY_POLICY"

    # 100 routine employer/status updates -> 0 emails sent
    aid = _seed_app(db, "j_s1", "Acme", "SWE")
    for i in range(100):
        ev = {
            "gmail_message_id": f"em_{i}", "application_id": aid, "company": "Acme",
            "job_title": "SWE", "event_type": "UNDER_REVIEW", "previous_status": "EMAIL_SENT",
            "new_status": "UNDER_REVIEW", "sender": "hr@acme.com", "subject": f"Update {i}",
        }
        r = notifier.notify_employer_event(ev)
        assert r["sent"] is False
        assert r["status"] == "SUPPRESSED_BY_POLICY"

    # Verified submission -> 0 individual emails under low-noise policy
    r_sub = notifier.notify_verified_submission(
        {"application_id": aid, "company": "Acme", "title": "SWE", "status": "APPLIED", "submission_verified": 1}
    )
    assert r_sub["sent"] is False
    assert r_sub["status"] == "SUPPRESSED_BY_POLICY"

    # Routine scheduler / health-check OK -> 0 emails
    for ntype in ("SCHEDULER_STARTED", "DISCOVERY_COMPLETED", "HEALTH_CHECK_OK", "BACKUP_COMPLETED"):
        r_sys = notifier.send_notification(
            notification_key=f"sys:{ntype}", application_id=None,
            notification_type=ntype, subject=ntype, body="ok",
        )
        assert r_sys["sent"] is False
        assert r_sys["status"] == "SUPPRESSED_BY_POLICY"

    assert gmail.send_mime_message.call_count == 0

    # Excel Notification History retains suppressed audit entries!
    xlsx = tmp_path / "Job_Application_Tracker.xlsx"
    ExcelTrackerManager(db, xlsx).sync()
    wb = load_workbook(str(xlsx), read_only=True)
    nh_rows = list(wb["Notification History"].iter_rows(values_only=True))
    wb.close()
    assert len(nh_rows) > 100
    assert any("SUPPRESSED_BY_POLICY" in str(row) for row in nh_rows[1:])


def test_10_captchas_consolidated_into_one_digest_and_deduplicated(tmp_path: Path):
    db = Database(tmp_path / "ln2.db")
    gmail = MagicMock()
    gmail.send_mime_message.return_value = {"sent": True, "gmail_message_id": "g_dig_1"}
    awm = ActionWorkflowManager(db, gmail, "candidate@example.com")

    items = []
    for i in range(10):
        aid = _seed_app(db, f"j_cap_{i}", f"CapCo{i}", f"Role{i}")
        items.append({
            "application_id": aid,
            "company": f"CapCo{i}",
            "job_title": f"Role{i}",
            "app_status": "AWAITING_USER_INPUT",
            "action_type": "CAPTCHA_REQUIRED",
            "reason": "hCaptcha detected",
            "application_url": f"https://jobs.lever.co/capco{i}/j_cap_{i}/apply",
        })

    # 10 simultaneous checkpoints -> EXACTLY 1 Gmail message!
    res = awm.send_consolidated_action_digest(items)
    assert res["sent"] is True
    assert res["count"] == 10
    assert res["subject"] == "[JOBHUNTER ACTION REQUIRED] 10 Applications Awaiting Your Verification"
    assert gmail.send_mime_message.call_count == 1

    body = gmail.send_mime_message.call_args[0][0].get_content()
    for i in range(10):
        assert f"https://jobs.lever.co/capco{i}/j_cap_{i}/apply" in body
        assert f"CapCo{i}" in body

    # Re-running digest on same pending checkpoints -> 0 duplicate emails!
    dup = awm.send_consolidated_action_digest(items)
    assert dup["sent"] is False
    assert dup["status"] == "DUPLICATE_INTERVENTION_SKIPPED"
    assert gmail.send_mime_message.call_count == 1

    # A NEW distinct MFA intervention IS sent immediately (never suppressed!)
    gmail.send_mime_message.return_value = {"sent": True, "gmail_message_id": "g_mfa_1"}
    mfa_aid = _seed_app(db, "j_mfa_new", "MfaCo", "AI Engineer")
    mfa_res = awm.create_and_send_action_email(
        application_id=mfa_aid, company="MfaCo", job_title="AI Engineer",
        app_status="AWAITING_USER_INPUT", action_type="MFA_REQUIRED",
        reason="OTP challenge on portal",
        application_url="https://jobs.example.com/mfa",
    )
    assert mfa_res["sent"] is True
    assert gmail.send_mime_message.call_count == 2


def test_critical_failure_alert_and_six_hour_report_format_and_dedup(tmp_path: Path):
    db = Database(tmp_path / "ln3.db")
    gmail = MagicMock()
    gmail.send_mime_message.return_value = {"sent": True, "gmail_message_id": "g_crit_1"}
    notifier = CandidateNotifier(db, gmail, "candidate@example.com")

    # Genuine critical system failure sends 1 deduplicated alert
    c1 = notifier.notify_critical_failure(issue_key="gmail_token_revoked", title="Gmail OAuth Revoked", details="Re-auth required")
    c2 = notifier.notify_critical_failure(issue_key="gmail_token_revoked", title="Gmail OAuth Revoked", details="Re-auth required")
    assert c1["sent"] is True
    assert c2["sent"] is False and c2["status"] == "DUPLICATE_SKIPPED"
    assert gmail.send_mime_message.call_count == 1

    # Six-hour report subject, no-change notice, 8 sheets, attachment, and window dedup
    gmail.send_mime_message.return_value = {"sent": True, "gmail_message_id": "g_rpt_ln"}
    tracker = tmp_path / "Job_Application_Tracker.xlsx"
    gen = SixHourReportGenerator(db, tracker, gmail, "candidate@example.com")
    r1 = gen.generate_and_send(window_key_override="w_ln_1")
    assert r1["sent"] is True
    assert r1["subject"].startswith("[JOBHUNTER AI REPORT] Job Search & Application Progress — ")
    assert set(r1["sheet_counts"]) == REQUIRED_SHEETS
    sent_msg = gmail.send_mime_message.call_args[0][0]
    assert "No material new job discoveries" in sent_msg.get_body(preferencelist=("plain",)).get_content()
    assert len(list(sent_msg.iter_attachments())) == 1

    # Duplicate window skipped!
    r2 = gen.generate_and_send(window_key_override="w_ln_1")
    assert r2["sent"] is False
    assert r2["status"] == "DUPLICATE_WINDOW_SKIPPED"
    assert gmail.send_mime_message.call_count == 2
