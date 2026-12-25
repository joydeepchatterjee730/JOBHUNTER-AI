from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.action_workflow import ActionWorkflowManager
from application_engine.email_pipeline import EmailApplicationPipeline
from application_engine.submission_controller import SubmissionController
from core.config import load_config
from core.statuses import ApplicationStatus, AuthorizationMode, HumanizationStatus
from database.db import Database
from database.models import CandidateProfile
from tracker.excel_manager import ExcelTrackerManager


def _profile(work_auth: str = "UNKNOWN") -> CandidateProfile:
    return CandidateProfile(
        name="SAMPLE CANDIDATE",
        email="candidate@example.com",
        phone="+1-555-0100",
        location="Chennai, India",
        university="SRM Institute of Science and Technology",
        branch="CSE (AI/ML)",
        graduation_year="2027",
        cgpa="8.1",
        work_authorization=work_auth,
    )


def _dummy_pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n" + b"0" * 120)
    return path


def _make_cfg(tmp_path: Path, **overrides):
    cfg = load_config(ROOT)
    cfg.root = tmp_path
    cfg.application_policy = {
        "mode": AuthorizationMode.AUTO_SUBMIT_WITH_HUMAN_VERIFICATION.value,
        "autonomous_criteria": {
            "min_match_score": 70.0,
            "require_eligible": True,
            "require_content_validated": True,
            "require_clever_humanized": True,
            "hold_unknown_international_work_auth": True,
            "allowed_ats_platforms": ["greenhouse", "lever", "ashby", "direct_career", "local_test_form"],
            "max_submissions_per_run": 10,
            "max_submissions_per_day": 25,
            "headless": True,
            "capture_screenshots": False,
            "persist_browser_sessions": False,
            **overrides,
        },
        "email_automation": {
            "default_transport": "gmail_api",
            "max_emails_per_run": 5,
            "require_tailored_resume": True,
            "allow_master_resume_fallback": False,
        },
    }
    return cfg


def test_auto_submit_submits_eligible_local_form_uploads_pdf_and_syncs_excel(tmp_path: Path):
    form_html = tmp_path / "apply_ok.html"
    form_html.write_text(
        """<!doctype html><html><body>
        <h1>Software Engineer Intern</h1>
        <form onsubmit="event.preventDefault(); document.body.innerHTML='<h2>Thank you for applying! Confirmation ID: CONF-98765</h2>';">
          <label>First Name <input name="first_name" required /></label>
          <label>Last Name <input name="last_name" required /></label>
          <label>Email <input type="email" name="email" required /></label>
          <label>Phone <input name="phone" /></label>
          <label>Resume <input type="file" name="resume" /></label>
          <button type="submit">Submit Application</button>
        </form></body></html>""",
        encoding="utf-8",
    )
    pdf = _dummy_pdf(tmp_path / "output" / "tailored_resumes" / "acme_resume.pdf")
    db = Database(tmp_path / "auto1.db")
    db.upsert_job({
        "job_id": "j_ok1", "source_name": "local_test_form", "source_job_id": "1",
        "ats_platform": "local_test_form", "company": "AcmeIndia", "title": "SWE Intern",
        "description": "Python FastAPI Bengaluru", "location": "Bengaluru, India",
        "work_mode": "Onsite", "employment_type": "Internship",
        "original_url": form_html.as_uri(), "application_url": form_html.as_uri(),
        "dedup_key": "dk_ok1", "content_hash": "ch_ok1",
    })
    with db.transaction() as conn:
        conn.execute("UPDATE discovered_jobs SET remote_scope='india_onsite_or_hybrid' WHERE job_id='j_ok1'")
    aid = db.get_or_create_application("j_ok1", initial_status="CONTENT_VALIDATED")["application_id"]
    with db.transaction() as conn:
        conn.execute("INSERT INTO job_scores (job_id, overall_score, eligible, classification, scored_at) VALUES ('j_ok1', 88.0, 1, 'Strong Match', '2026-12-25T00:00:00+00:00')")
        conn.execute("INSERT INTO resume_versions (resume_id, job_id, company, role, docx_path, pdf_path, ats_score, validation_passed, source_provider, created_at) VALUES ('res1', 'j_ok1', 'AcmeIndia', 'SWE Intern', 'x.docx', ?, 92.0, 1, 'siwc', '2026-12-25T00:00:00+00:00')", (str(pdf),))
        conn.execute("UPDATE applications SET resume_id='res1', humanization_status='HUMANIZED', content_validated=1 WHERE application_id=?", (aid,))

    gmail = MagicMock()
    ctrl = SubmissionController(db, _make_cfg(tmp_path), gmail_client=gmail, recipient_email="candidate@example.com")
    app_row = next(a for a in db.list_applications() if a["application_id"] == aid)
    res = ctrl.process_application(app_row=app_row, profile=_profile(), headless=True)

    assert res["status"] == "APPLIED"
    assert res["verified"] is True
    assert db.get_application(aid)["submission_verified"] == 1
    # Exceptional notifications only: NO routine action email sent for clean auto-submit!
    assert gmail.send_mime_message.call_count == 0

    # Excel stays synchronized with SQLite
    xlsx = tmp_path / "tracker" / "Job_Application_Tracker.xlsx"
    ExcelTrackerManager(db, xlsx).sync()
    assert xlsx.exists() and xlsx.stat().st_size > 1024


def test_auto_submit_pauses_on_captcha_emails_once_and_never_submits(tmp_path: Path):
    cap_html = tmp_path / "apply_captcha.html"
    cap_html.write_text(
        """<!doctype html><html><body>
        <h1>Software Engineer</h1>
        <p>Please verify you are human (hCaptcha) before submitting.</p>
        <div class="h-captcha"></div>
        <button type="submit">Submit</button>
        </body></html>""",
        encoding="utf-8",
    )
    db = Database(tmp_path / "cap1.db")
    db.upsert_job({
        "job_id": "j_cap1", "source_name": "local_test_form", "source_job_id": "1",
        "ats_platform": "local_test_form", "company": "CapCo", "title": "SWE",
        "description": "Python", "location": "Bengaluru, India", "work_mode": "Onsite",
        "employment_type": "Full-time", "original_url": cap_html.as_uri(),
        "application_url": cap_html.as_uri(), "dedup_key": "dk_cap1", "content_hash": "ch_cap1",
    })
    aid = db.get_or_create_application("j_cap1", initial_status="CONTENT_VALIDATED")["application_id"]
    with db.transaction() as conn:
        conn.execute("UPDATE applications SET humanization_status='HUMANIZED', content_validated=1 WHERE application_id=?", (aid,))

    gmail = MagicMock()
    gmail.send_mime_message.return_value = {"sent": True, "gmail_message_id": "g_cap_1"}
    ctrl = SubmissionController(db, _make_cfg(tmp_path), gmail_client=gmail, recipient_email="candidate@example.com")
    app_row = next(a for a in db.list_applications() if a["application_id"] == aid)
    res = ctrl.process_application(app_row=app_row, profile=_profile(), headless=True)

    assert res["status"] == "AWAITING_USER_INPUT"
    assert db.get_application(aid)["status"] == "AWAITING_USER_INPUT"
    assert gmail.send_mime_message.call_count == 1
    sent_subj = gmail.send_mime_message.call_args[0][0]["Subject"]
    assert "[JOBHUNTER ACTION REQUIRED]" in sent_subj
    assert "CapCo" in sent_subj

    # Running a second time does NOT send duplicate action email!
    res2 = ctrl.process_application(app_row=app_row, profile=_profile(), headless=True)
    assert res2["status"] == "AWAITING_USER_INPUT"
    assert gmail.send_mime_message.call_count == 1

    # False completion claim does NOT bypass CAPTCHA
    awm = ActionWorkflowManager(db)
    intv = awm.list_interventions()[0]
    raw_t, csrf_t, _ = awm.issue_action_token(intervention_id=intv["intervention_id"], application_id=aid, action_type="recheck")
    rec_false = awm.handle_recheck(raw_t, csrf_t)
    assert rec_false["state"] == "STILL_BLOCKED"
    assert rec_false["resumed"] is False

    # Verified CAPTCHA clearance moves to AUTHORIZED_RESUMPTION
    raw_v, csrf_v, _ = awm.issue_action_token(intervention_id=intv["intervention_id"], application_id=aid, action_type="recheck")
    rec_ok = awm.handle_recheck(raw_v, csrf_v, verifier_fn=lambda app: {"verified": True, "outcome": "VERIFIED", "detail": "CAPTCHA cleared"})
    assert rec_ok["state"] == "AUTHORIZED_RESUMPTION"
    assert rec_ok["resumed"] is True


def test_auto_submit_blocks_non_india_unknown_auth_duplicates_ineligible_and_unverified(tmp_path: Path):
    db = Database(tmp_path / "gates.db")
    cfg = _make_cfg(tmp_path)
    ctrl = SubmissionController(db, cfg)

    # 1. Non-India held while work_authorization=UNKNOWN
    allowed, reason = ctrl._allowed_for_autonomous(
        {"overall_score": 90.0, "eligible": 1, "content_validated": 1, "humanization_status": "HUMANIZED", "remote_scope": "non_india_onsite_or_hybrid"},
        "lever",
        profile=_profile("UNKNOWN"),
    )
    assert allowed is False and "work_authorization=UNKNOWN" in reason

    # 2. Ineligible / low score / unvalidated / unhumanized blocked
    assert ctrl._allowed_for_autonomous({"overall_score": 90.0, "eligible": 0, "content_validated": 1, "humanization_status": "HUMANIZED", "remote_scope": "india_remote"}, "lever")[0] is False
    assert ctrl._allowed_for_autonomous({"overall_score": 55.0, "eligible": 1, "content_validated": 1, "humanization_status": "HUMANIZED", "remote_scope": "india_remote"}, "lever")[0] is False
    assert ctrl._allowed_for_autonomous({"overall_score": 90.0, "eligible": 1, "content_validated": 0, "humanization_status": "HUMANIZED", "remote_scope": "india_remote"}, "lever")[0] is False
    assert ctrl._allowed_for_autonomous({"overall_score": 90.0, "eligible": 1, "content_validated": 1, "humanization_status": "WAITING_FOR_CLEVER", "remote_scope": "india_remote"}, "lever")[0] is False

    # 3. Protected EMAIL_SENT (Dreamshift/ALBERT) cannot be resubmitted!
    db.upsert_job({
        "job_id": "j_sent", "source_name": "hn_hiring", "source_job_id": "1",
        "ats_platform": "email", "company": "ALBERT", "title": "SWE",
        "description": "Email recruiting@albert.com", "location": "Remote",
        "work_mode": "Remote", "employment_type": "Full-time",
        "original_url": "https://news.ycombinator.com/item?id=1",
        "application_url": "https://news.ycombinator.com/item?id=1",
        "dedup_key": "dk_s1", "content_hash": "ch_s1",
    })
    aid_s = db.get_or_create_application("j_sent", initial_status="EMAIL_SENT")["application_id"]
    row_s = next(a for a in db.list_applications() if a["application_id"] == aid_s)
    assert ctrl.process_application(app_row=row_s, profile=_profile())["status"] == "SKIPPED_ALREADY_SENT_EMAIL"

    # 4. Non-India email application held when work_authorization=UNKNOWN
    pdf = _dummy_pdf(tmp_path / "output" / "tailored_resumes" / "us_resume.pdf")
    db.upsert_job({
        "job_id": "j_us_em", "source_name": "hn_hiring", "source_job_id": "2",
        "ats_platform": "email", "company": "USOnlyCo", "title": "SWE",
        "description": "Email jobs@usonlyco.com — onsite NYC", "location": "New York, USA",
        "work_mode": "Onsite", "employment_type": "Full-time",
        "original_url": "https://example.com/2", "application_url": "https://example.com/2",
        "dedup_key": "dk_us2", "content_hash": "ch_us2",
    })
    with db.transaction() as conn:
        conn.execute("UPDATE discovered_jobs SET remote_scope='non_india_onsite_or_hybrid' WHERE job_id='j_us_em'")
        conn.execute("INSERT INTO job_scores (job_id, overall_score, eligible, classification, scored_at) VALUES ('j_us_em', 85.0, 1, 'Strong Match', '2026-12-25T00:00:00+00:00')")
        conn.execute("INSERT INTO resume_versions (resume_id, job_id, company, role, docx_path, pdf_path, ats_score, validation_passed, source_provider, created_at) VALUES ('r_us', 'j_us_em', 'USOnlyCo', 'SWE', 'x.docx', ?, 90.0, 1, 'siwc', '2026-12-25T00:00:00+00:00')", (str(pdf),))
    aid_us = db.get_or_create_application("j_us_em", initial_status="CONTENT_VALIDATED")["application_id"]
    with db.transaction() as conn:
        conn.execute("UPDATE applications SET resume_id='r_us', humanization_status='HUMANIZED', content_validated=1 WHERE application_id=?", (aid_us,))
    gmail = MagicMock()
    ep = EmailApplicationPipeline(db, cfg, gmail_client=gmail)
    em_res = ep.evaluate_and_execute_single(application_id=aid_us, profile=_profile("UNKNOWN"), dry_run=False)
    assert em_res["sent"] is False
    assert "non_india_work_authorization_unknown" in em_res["gates_blocked"]
    assert gmail.send_mime_message.call_count == 0


def test_auto_submit_without_confirmation_evidence_marks_unverified(tmp_path: Path):
    form_html = tmp_path / "apply_noconf.html"
    form_html.write_text(
        """<!doctype html><html><body>
        <form onsubmit="event.preventDefault(); document.body.innerHTML='<p>Done.</p>';">
          <label>First Name <input name="first_name" /></label>
          <label>Email <input type="email" name="email" /></label>
          <button type="submit">Submit</button>
        </form></body></html>""",
        encoding="utf-8",
    )
    db = Database(tmp_path / "noconf.db")
    db.upsert_job({
        "job_id": "j_nc", "source_name": "local_test_form", "source_job_id": "1",
        "ats_platform": "local_test_form", "company": "NoConfCo", "title": "SWE",
        "description": "Python", "location": "Bengaluru, India", "work_mode": "Onsite",
        "employment_type": "Full-time", "original_url": form_html.as_uri(),
        "application_url": form_html.as_uri(), "dedup_key": "dk_nc", "content_hash": "ch_nc",
    })
    with db.transaction() as conn:
        conn.execute("UPDATE discovered_jobs SET remote_scope='india_onsite_or_hybrid' WHERE job_id='j_nc'")
        conn.execute("INSERT INTO job_scores (job_id, overall_score, eligible, classification, scored_at) VALUES ('j_nc', 85.0, 1, 'Strong Match', '2026-12-25T00:00:00+00:00')")
    aid = db.get_or_create_application("j_nc", initial_status="CONTENT_VALIDATED")["application_id"]
    with db.transaction() as conn:
        conn.execute("UPDATE applications SET humanization_status='HUMANIZED', content_validated=1 WHERE application_id=?", (aid,))

    ctrl = SubmissionController(db, _make_cfg(tmp_path))
    app_row = next(a for a in db.list_applications() if a["application_id"] == aid)
    res = ctrl.process_application(app_row=app_row, profile=_profile(), headless=True)
    assert res["status"] == "SUBMISSION_UNVERIFIED"
    assert res["verified"] is False
    assert db.get_application(aid)["submission_verified"] == 0
    assert db.get_application(aid)["status"] != "APPLIED"
