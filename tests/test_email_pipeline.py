from __future__ import annotations

import json
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import MagicMock

from application_engine.completion_queue import CompletionQueueManager
from application_engine.email_pipeline import EmailApplicationPipeline, validate_pdf_attachment
from core.config import AppConfig, ensure_directories
from core.statuses import ApplicationStatus, AuthorizationMode
from database.db import Database
from database.models import CandidateProfile
from job_engine.job_normalizer import build_normalized_job
from resume_engine.resume_exporter import export_pdf


def _setup(tmp_path: Path, mode: str, max_emails: int = 5):
    ensure_directories(tmp_path)
    cfg = AppConfig(
        root=tmp_path,
        application_policy={
            "mode": mode,
            "autonomous_criteria": {
                "min_match_score": 70.0,
                "require_eligible": True,
                "require_content_validated": True,
                "require_clever_humanized": True,
            },
            "email_automation": {
                "default_transport": "gmail_api",
                "max_emails_per_run": max_emails,
                "attach_cover_letter_by_default": False,
                "require_tailored_resume": True,
                "allow_master_resume_fallback": False,
            },
        },
    )
    db = Database(cfg.db_path)
    master_pdf = export_pdf({"name": "Joydeep", "email": "j@e.com"}, tmp_path / "profile" / "master_resume.pdf")
    prof = CandidateProfile(
        name="SAMPLE CANDIDATE",
        email="candidate@example.com",
        phone="+1-555-0100",
        master_resume_path=str(master_pdf),
    )
    fake_gmail = MagicMock()
    fake_gmail.status.return_value = {"authenticated": True}
    pipe = EmailApplicationPipeline(db, cfg, gmail_client=fake_gmail)
    return cfg, db, prof, master_pdf, fake_gmail, pipe


def _add_email_job(db: Database, tmp_path: Path, jid_suffix: str, company: str, recipient: str, hum: str = "HUMANIZED", score: float = 85.0):
    job = build_normalized_job(
        source_name="hn_hiring", source_job_id=jid_suffix, ats_platform="direct_career",
        company=company, title="Student SWE",
        description_plain=f"{company} hiring! Apply: {recipient} with your CV.",
        location="Remote (anywhere)",
    ).model_dump()
    db.upsert_job(job)
    db.save_job_score(job["job_id"], {
        "overall_score": score, "classification": "Excellent Match", "eligible": True,
    })
    pdf = export_pdf({"name": "Joydeep", "email": "joydeep@example.com"}, tmp_path / f"{company}_{jid_suffix}.pdf")
    res_id = db.save_resume_version({
        "job_id": job["job_id"], "company": company, "role": "Student SWE",
        "pdf_path": str(pdf), "validation_passed": True,
    })
    app = db.get_or_create_application(job["job_id"])
    db.update_application_status(
        app["application_id"], ApplicationStatus.PREPARED.value,
        extra_fields={"resume_id": res_id, "humanization_status": hum, "content_validated": 1},
    )
    CompletionQueueManager(db).enqueue(
        application_id=app["application_id"], job_id=job["job_id"], stage="READY_FOR_EMAIL"
    )
    return job, app, pdf


def test_attachment_integrity_checks(tmp_path: Path) -> None:
    master = tmp_path / "master.pdf"
    master.write_bytes(b"%PDF-1.4 " + b"x" * 200)
    fake_txt = tmp_path / "fake.pdf"
    fake_txt.write_bytes(b"NOT A PDF " + b"x" * 200)
    tailored = tmp_path / "tailored.pdf"
    tailored.write_bytes(b"%PDF-1.4 " + b"y" * 200)

    assert validate_pdf_attachment(None)[0] is False
    assert validate_pdf_attachment(fake_txt)[0] is False
    assert validate_pdf_attachment(master, master_resume_path=str(master), allow_master_fallback=False)[0] is False
    assert validate_pdf_attachment(tailored, master_resume_path=str(master), allow_master_fallback=False)[0] is True


def test_extract_apply_email_rejects_ats_and_utility_addresses() -> None:
    from application_engine.adapters.email_app import extract_apply_email

    # Must NEVER route Greenhouse/Lever/Ashby web-form jobs to email
    assert extract_apply_email("Apply: hiring@figma.com", ats_platform="greenhouse") is None
    assert extract_apply_email("Apply: hiring@cred.club", ats_platform="lever") is None
    # Must NEVER pick disability accommodations / privacy / legal / support footer emails
    assert extract_apply_email("For accommodations, contact accommodations-ext@figma.com") is None
    assert extract_apply_email("Privacy questions: privacy@company.com") is None
    assert extract_apply_email("Apply: hiring@company.com") == "hiring@company.com"
    assert extract_apply_email("Send your CV to talent@startup.dev") == "talent@startup.dev"


def test_email_pipeline_dry_run_never_sends(tmp_path: Path) -> None:
    _, db, prof, _, fake_gmail, pipe = _setup(tmp_path, AuthorizationMode.MODE_3_AUTONOMOUS_AUTHORIZED.value)
    _add_email_job(db, tmp_path, "dr1", "DryCo", "jobs@dryco.test", hum="HUMANIZED", score=88.0)

    res = pipe.process_email_queue(profile=prof, dry_run=True)
    assert res["dry_run"] is True
    assert res["sent_count"] == 0
    assert res["processed"][0]["status"] == "DRY_RUN_WOULD_SEND"
    assert res["processed"][0]["recipient"] == "jobs@dryco.test"
    assert res["processed"][0]["cover_letter_attached"] is False
    fake_gmail.send_mime_message.assert_not_called()


def test_email_pipeline_mode2_and_mode3_cap_and_evidence(tmp_path: Path) -> None:
    _, db, prof, _, fake_gmail, pipe = _setup(tmp_path, AuthorizationMode.MODE_2_BATCH_APPROVAL.value, max_emails=1)
    _, a1, _ = _add_email_job(db, tmp_path, "m2_1", "CoA", "a@coa.test", hum="HUMANIZED", score=88.0)
    _, a2, _ = _add_email_job(db, tmp_path, "m2_2", "CoB", "b@cob.test", hum="HUMANIZED", score=90.0)

    # Without batch_approved -> blocked
    r_hold = pipe.process_email_queue(profile=prof, dry_run=False, batch_approved=False)
    assert r_hold["sent_count"] == 0
    fake_gmail.send_mime_message.assert_not_called()

    # With batch_approved=True -> respects max_emails_per_run=1, marks EMAIL_SENT (NOT APPLIED!)
    fake_gmail.send_mime_message.return_value = {
        "sent": True, "gmail_message_id": "gm_test_001", "thread_id": "th_001", "sent_at": "2026-12-24T16:15:00+00:00",
    }
    r_ok = pipe.process_email_queue(profile=prof, dry_run=False, batch_approved=True)
    assert r_ok["sent_count"] == 1
    assert fake_gmail.send_mime_message.call_count == 1

    updated = db.get_application(a1["application_id"])
    assert updated["status"] == ApplicationStatus.EMAIL_SENT.value  # NOT APPLIED!
    assert updated["submission_verified"] == 0  # delivery NOT claimed verified!
    assert updated["confirmation_reference"] == "gm_test_001"

    # Re-running must NOT resend CoA (duplicate guard)
    r_dup = pipe.evaluate_and_execute_single(application_id=a1["application_id"], profile=prof, dry_run=False, batch_approved=True)
    assert r_dup["status"] == "SKIPPED_DUPLICATE_GUARD"


def test_email_pipeline_clever_gate_and_uncertain_failure_recovery(tmp_path: Path) -> None:
    _, db, prof, _, fake_gmail, pipe = _setup(tmp_path, AuthorizationMode.MODE_3_AUTONOMOUS_AUTHORIZED.value)
    _, a_unhum, _ = _add_email_job(db, tmp_path, "c1", "UnHumCo", "hr@unhum.test", hum="WAITING_FOR_CLEVER", score=92.0)
    _, a_unc, _ = _add_email_job(db, tmp_path, "u1", "UncCo", "hr@unc.test", hum="HUMANIZED", score=86.0)

    # Unhumanized app MUST be blocked even in Mode 3
    r_block = pipe.evaluate_and_execute_single(application_id=a_unhum["application_id"], profile=prof, dry_run=False)
    assert r_block["sent"] is False
    assert any("humanization_unresolved" in g for g in r_block["gates_blocked"])

    # Uncertain timeout -> SUBMISSION_UNVERIFIED & task PAUSED (never blind-retried)
    fake_gmail.send_mime_message.return_value = {
        "sent": False, "status": "SUBMISSION_UNVERIFIED", "uncertain_outcome": True, "retry_safe": False, "error": "timeout"
    }
    r_unc = pipe.process_email_queue(profile=prof, dry_run=False)
    assert db.get_application(a_unc["application_id"])["status"] == ApplicationStatus.SUBMISSION_UNVERIFIED.value
    # Second call hits duplicate guard
    r_again = pipe.evaluate_and_execute_single(application_id=a_unc["application_id"], profile=prof, dry_run=False)
    assert r_again["status"] == "SKIPPED_DUPLICATE_GUARD"
