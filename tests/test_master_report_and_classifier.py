from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.inbox_monitor import classify_employer_email
from application_engine.six_hour_report import (
    REQUIRED_SHEETS,
    SixHourReportGenerator,
    current_six_hour_window_ist,
    validate_workbook,
)
from database.db import Database
from scheduler.windows_task_scheduler import write_all_schedule_xmls


def _seed_job_and_app(db: Database, jid: str = "j_r1") -> str:
    db.upsert_job({
        "job_id": jid, "source_name": "greenhouse", "source_job_id": jid,
        "ats_platform": "greenhouse", "company": "TestCo", "title": "SWE",
        "description": "Python FastAPI", "location": "Bengaluru, India",
        "work_mode": "Onsite", "employment_type": "Full-time",
        "original_url": f"https://boards.greenhouse.io/testco/jobs/{jid}",
        "application_url": f"https://boards.greenhouse.io/testco/jobs/{jid}",
        "dedup_key": f"dk_{jid}", "content_hash": f"ch_{jid}",
    })
    return db.get_or_create_application(jid, initial_status="EMAIL_SENT")["application_id"]


def test_six_hour_report_ist_window_validation_dedup_and_retry(tmp_path: Path):
    wk, st, end = current_six_hour_window_ist(datetime(2026, 12, 25, 11, 30, tzinfo=timezone.utc))
    # 11:30 UTC == 17:00 IST -> bucket 12:00 IST
    assert wk == "2026-12-25_12_IST"
    assert st.utcoffset().total_seconds() == 5.5 * 3600

    db = Database(tmp_path / "r.db")
    _seed_job_and_app(db)
    tracker = tmp_path / "Job_Application_Tracker.xlsx"
    gmail = MagicMock()
    gmail.send_mime_message.side_effect = [
        {"sent": False, "error": "Transient 500"},
        {"sent": True, "gmail_message_id": "g_rpt_1"},
    ]
    gen = SixHourReportGenerator(db, tracker, gmail, "candidate@example.com")

    # Dry run validates all 7 required sheets without sending
    dr = gen.generate_and_send(dry_run=True, window_key_override="w1")
    assert dr["status"] == "DRY_RUN_READY"
    assert dr["workbook_valid"] is True
    ok, issues, counts = validate_workbook(tracker)
    assert ok is True and issues == []
    assert REQUIRED_SHEETS.issubset(set(counts))

    # First live attempt fails -> PENDING_RETRY
    r1 = gen.generate_and_send(window_key_override="w1")
    assert r1["sent"] is False
    assert r1["status"] == "PENDING_RETRY"

    # Retry succeeds -> ACCEPTED_BY_GMAIL with real .xlsx attachment
    r2 = gen.generate_and_send(window_key_override="w1")
    assert r2["sent"] is True
    assert r2["status"] == "ACCEPTED_BY_GMAIL"
    assert r2["gmail_message_id"] == "g_rpt_1"
    sent_mime = gmail.send_mime_message.call_args[0][0]
    attachments = list(sent_mime.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "Job_Application_Tracker.xlsx"

    # Duplicate window skipped!
    r3 = gen.generate_and_send(window_key_override="w1")
    assert r3["sent"] is False
    assert r3["status"] == "DUPLICATE_WINDOW_SKIPPED"
    assert gmail.send_mime_message.call_count == 2


def test_classifier_returns_outgoing_message_and_confidence():
    own = classify_employer_email(
        "Sample Candidate <candidate@example.com>",
        "Application: Software Engineer",
        "Hi team, please find my resume attached.",
        candidate_email="candidate@example.com",
        label_ids=["SENT"],
    )
    assert own["event_type"] == "OUTGOING_MESSAGE"
    assert own["confidence"] == 1.0

    nptel = classify_employer_email(
        "NPTEL <onlinecourses@nptel.iitm.ac.in>",
        "Early Bird Offer — Build AI Apps",
        "Enroll now for a discount.",
        candidate_email="candidate@example.com",
    )
    assert nptel["event_type"] == "IRRELEVANT"

    gh = classify_employer_email(
        "GitHub <noreply@github.com>",
        "[GitHub] A third-party OAuth application has been added",
        "An OAuth app was authorized.",
        candidate_email="candidate@example.com",
    )
    assert gh["event_type"] == "IRRELEVANT"

    ms = classify_employer_email(
        "Microsoft Careers <donotreply@email.careers.microsoft.com>",
        "Thank you for your application!",
        "If you see the job moved to inactive, you were not selected.",
        candidate_email="candidate@example.com",
    )
    assert ms["event_type"] == "APPLICATION_RECEIVED"
    assert ms["confidence"] >= 0.8


def test_write_all_schedule_xmls_generates_pt2h_and_pt6h(tmp_path: Path):
    xmls = write_all_schedule_xmls(tmp_path, ROOT)
    assert set(xmls) == {"JOBHUNTER_AI", "JOBHUNTER_AI_MONITOR", "JOBHUNTER_AI_REPORT"}
    assert "PT2H" in xmls["JOBHUNTER_AI"].read_text(encoding="utf-16")
    assert "PT2H" in xmls["JOBHUNTER_AI_MONITOR"].read_text(encoding="utf-16")
    assert "PT6H" in xmls["JOBHUNTER_AI_REPORT"].read_text(encoding="utf-16")
    assert "send-report" in xmls["JOBHUNTER_AI_REPORT"].read_text(encoding="utf-16")
