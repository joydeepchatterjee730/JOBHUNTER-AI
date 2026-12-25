from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.batch_review import BatchReviewManager
from application_engine.email_pipeline import EmailApplicationPipeline
from application_engine.submission_controller import SubmissionController, get_ats_adapter
from core.config import load_config
from core.statuses import ApplicationStatus, HumanizationStatus, ListingStatus, PASSED_HUMANIZATION_STATUSES
from dashboard.local_server import create_app
from database.db import Database
from database.models import CandidateProfile, ExperienceItem, ProjectItem
from humanizer.clever_workbench import CleverWorkbench, strip_pii_for_clever
from job_engine.db_refresh import classify_and_refresh_database
from job_engine.eligibility import evaluate_eligibility_detailed
from job_engine.freshness_filter import classify_remote_scope
from profile_engine.integrity_check import check_profile_integrity
from scheduler.windows_task_scheduler import build_task_xml


def _sample_profile() -> CandidateProfile:
    return CandidateProfile(
        name="Test Candidate",
        email="test.candidate@example.com",
        phone="+91-9876543210",
        location="Bengaluru, India",
        linkedin_url="https://linkedin.com/in/test-candidate",
        github_url="https://github.com/test-candidate",
        university="SRM IST",
        branch="CSE",
        graduation_year="2027",
        cgpa="8.5",
        programming_languages=["Python", "TypeScript"],
        frameworks=["React", "FastAPI"],
        tools=["Git", "Docker"],
        internships=[ExperienceItem(company="CodexIntern", role="Intern", start_date="Aug 2025", end_date="Sept 2025", is_internship=True)],
        projects=[ProjectItem(name="Memora", description="Knowledge tool", github_url="https://github.com/test/memora")],
    )


def _seed_job(db: Database, job_id: str, company: str, title: str, location: str, desc: str, ats: str = "greenhouse") -> None:
    db.upsert_job({
        "job_id": job_id,
        "source_name": ats if ats in {"greenhouse", "lever", "ashby"} else "hn_hiring",
        "source_job_id": job_id,
        "ats_platform": ats,
        "company": company,
        "title": title,
        "category": "software_engineering",
        "description": desc,
        "location": location,
        "work_mode": "Remote" if "remote" in location.lower() else "Onsite",
        "employment_type": "Full-time",
        "posting_date": "2026-12-20T00:00:00+00:00",
        "original_url": f"https://example.com/{job_id}",
        "application_url": f"https://example.com/{job_id}/apply",
        "dedup_key": f"dk_{job_id}",
        "content_hash": f"ch_{job_id}",
    })


def test_remote_scope_never_calls_us_remote_worldwide():
    us = classify_remote_scope("San Francisco, CA / Remote (US)", "Must reside in the US", "Remote")
    assert us["remote_scope"] == "region_restricted_remote"
    assert us["is_worldwide_remote"] is False
    assert us["is_india_compatible"] is False

    ww = classify_remote_scope("Remote (Worldwide)", "Hiring from all countries", "Remote")
    assert ww["remote_scope"] == "worldwide_remote"
    assert ww["is_worldwide_remote"] is True
    assert ww["is_india_compatible"] is True

    ww_contradict = classify_remote_scope("Remote (Global)", "US only role", "Remote")
    assert ww_contradict["is_worldwide_remote"] is False
    assert ww_contradict["remote_scope"] == "region_restricted_remote"

    us_or_any = classify_remote_scope("REMOTE (US or anywhere)", "Open globally", "Remote")
    assert us_or_any["is_worldwide_remote"] is True
    assert us_or_any["remote_scope"] == "worldwide_remote"

    in_rem = classify_remote_scope("Remote - India", "India based engineers", "Remote")
    assert in_rem["remote_scope"] == "india_remote"
    assert in_rem["is_india_compatible"] is True


def test_eligibility_excludes_non_target_and_senior_roles():
    prof = _sample_profile()
    cfg = load_config(ROOT)
    for title in ("SDE3 Backend", "Engineering Manager", "associate legal counsel", "influencer marketing", "Cluster Head -Last Mile"):
        res = evaluate_eligibility_detailed({"title": title, "location": "Bengaluru, India", "description": ""}, prof, cfg.job_roles)
        assert res["eligible"] is False, f"Expected '{title}' to be excluded"


def test_profile_integrity_checker_detects_duplicates_and_bad_dates():
    prof = _sample_profile()
    prof.frameworks.append("react")  # duplicate case-insensitive
    prof.internships[0].start_date = "Jan 2026"
    prof.internships[0].end_date = "Dec 2025"  # inverted
    prof.email = "not-an-email"
    res = check_profile_integrity(prof, master_resume_path=None)
    assert res["ok"] is False
    assert any("Invalid email" in e for e in res["errors"])
    assert any("end year" in e for e in res["errors"])
    assert any("Duplicate" in w for w in res["warnings"])


def test_clever_workbench_pii_strip_and_user_confirmed_gate(tmp_path: Path):
    db = Database(tmp_path / "t.db")
    prof = _sample_profile()
    _seed_job(db, "j1", "Acme", "SWE", "India", "Python FastAPI role")
    app = db.get_or_create_application("j1", initial_status="WAITING_FOR_CLEVER")
    orig = "Test Candidate based in Bengaluru, India with Python and FastAPI. Reach test.candidate@example.com or +91-9876543210."
    cleaned, redactions = strip_pii_for_clever(orig, prof)
    assert "test.candidate@example.com" not in cleaned
    assert "+91-9876543210" not in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_PHONE]" in cleaned
    assert "profile_email" in redactions

    db.save_humanization_record({
        "record_id": "hum_test1",
        "job_id": "j1",
        "application_id": app["application_id"],
        "content_type": "summary",
        "original_text": "Test Candidate built Python and FastAPI backends graduating in 2027 with 8.5 CGPA.",
        "integration_mode": "manual_queue",
        "status": HumanizationStatus.CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE.value,
    })

    wb = CleverWorkbench(db)
    # Reject without explicit user confirmation
    rej = wb.submit_user_confirmed_output(
        record_id="hum_test1",
        humanized_text="Test Candidate builds clean Python and FastAPI services (graduating 2027, CGPA 8.5).",
        user_confirmed_clever_processed=False,
        profile=prof,
    )
    assert rej["ok"] is False
    assert rej["status"] == "CONFIRMATION_REQUIRED"

    # Reject fabricated skill even WITH confirmation
    bad = wb.submit_user_confirmed_output(
        record_id="hum_test1",
        humanized_text="Test Candidate built Python, FastAPI, and Rust Kubernetes services (graduating 2027, CGPA 8.5).",
        user_confirmed_clever_processed=True,
        profile=prof,
    )
    assert bad["ok"] is False
    assert bad["status"] == HumanizationStatus.HUMANIZATION_FAILED.value

    # Accept truthful confirmed output
    ok = wb.submit_user_confirmed_output(
        record_id="hum_test1",
        humanized_text="Test Candidate designs reliable Python and FastAPI backend services, graduating in 2027 with 8.5 CGPA.",
        user_confirmed_clever_processed=True,
        profile=prof,
    )
    assert ok["ok"] is True
    assert ok["status"] == HumanizationStatus.CLEVER_WIDGET_OUTPUT_USER_CONFIRMED.value
    assert ok["status"] in PASSED_HUMANIZATION_STATUSES
    refreshed = db.get_application(app["application_id"])
    assert refreshed["humanization_status"] == HumanizationStatus.CLEVER_WIDGET_OUTPUT_USER_CONFIRMED.value
    assert refreshed["content_validated"] == 1


def test_submission_controller_dispatches_specialized_adapters():
    assert get_ats_adapter("greenhouse").__class__.__name__ == "GreenhouseApplicationAdapter"
    assert get_ats_adapter("lever").__class__.__name__ == "LeverApplicationAdapter"
    assert get_ats_adapter("ashby").__class__.__name__ == "AshbyApplicationAdapter"
    assert get_ats_adapter("direct_career") is None


def test_delivery_confirmed_distinct_from_email_sent(tmp_path: Path):
    assert ApplicationStatus.EMAIL_SENT.value == "EMAIL_SENT"
    assert ApplicationStatus.DELIVERY_CONFIRMED.value == "DELIVERY_CONFIRMED"
    assert ApplicationStatus.EMAIL_SENT.value != ApplicationStatus.DELIVERY_CONFIRMED.value


def test_db_refresh_repairs_legacy_fields_and_protects_submitted(tmp_path: Path):
    db = Database(tmp_path / "r.db")
    cfg = load_config(ROOT)
    prof = _sample_profile()
    db.upsert_job({
        "job_id": "yc_old",
        "source_name": "ycombinator",
        "source_job_id": "yc_old",
        "ats_platform": "ycombinator",
        "company": "OldCo",
        "title": "Software Engineer",
        "description": "Backend role",
        "location": "Remote (US)",
        "work_mode": "Remote",
        "employment_type": "Full-time",
        "posting_date": "about 2 months",
        "original_url": "https://example.com/yc",
        "application_url": "https://example.com/yc",
        "dedup_key": "dk_yc",
        "content_hash": "ch_yc",
    })
    _seed_job(db, "em_sent", "Dreamshift", "Student SWE", "Remote", "Email apply to hiring@example.org", ats="hn_hiring")
    app = db.get_or_create_application("em_sent", initial_status="EMAIL_SENT")
    orig_ts = app["updated_at"]

    stats = classify_and_refresh_database(db, cfg, prof, verify_live_urls=False)
    assert stats["legacy_fields_repaired"] == 1
    yc = db.get_job("yc_old")
    assert yc["posting_date"] is None
    assert yc["remote_scope"] == "region_restricted_remote"
    assert yc["is_worldwide_remote"] == 0
    assert db.get_application(app["application_id"])["updated_at"] == orig_ts
    assert db.get_application(app["application_id"])["status"] == "EMAIL_SENT"


def test_scheduler_supports_on_logon_trigger(tmp_path: Path):
    xml = build_task_xml(task_name="JOBHUNTER_AI", project_root=tmp_path, interval_hours=6, on_logon=True)
    assert "<LogonTrigger>" in xml
    assert "<Interval>PT6H</Interval>" in xml
    assert "<StartWhenAvailable>true</StartWhenAvailable>" in xml


def test_dashboard_review_centre_and_clever_endpoints():
    app = create_app()
    client = TestClient(app)
    r1 = client.get("/api/review-centre")
    assert r1.status_code == 200
    body1 = r1.json()
    assert "summary" in body1 and "groups" in body1
    for grp in ("newly_discovered", "strong_matches", "ready_for_application", "awaiting_clever",
                "awaiting_candidate_input", "awaiting_captcha", "ready_for_submission",
                "submitted", "failed", "rejected", "closed"):
        assert grp in body1["groups"]

    r2 = client.get("/api/clever/queue")
    assert r2.status_code == 200
    body2 = r2.json()
    assert "widget" in body2 and "groups" in body2
    assert "privacy_notice" in body2["widget"]

    r3 = client.get("/")
    assert r3.status_code == 200
    assert "Application Review Centre" in r3.text
    assert "Clever AI Humanization Workbench" in r3.text
    assert "Health &amp; History" in r3.text
    r4 = client.get("/api/overview")
    assert r4.status_code == 200
    assert "gmail" in r4.json() and "execution_history" in r4.json()


def test_unknown_work_auth_excludes_international_and_sponsorship_roles():
    prof = _sample_profile()
    prof.work_authorization = "UNKNOWN"
    cfg = load_config(ROOT)

    us_no_spons = evaluate_eligibility_detailed(
        {
            "title": "Software Engineer",
            "location": "San Francisco, CA",
            "description": "Must be authorized to work in the US. Unable to sponsor visas.",
            "work_mode": "Onsite",
            "employment_type": "Full-time",
        },
        prof,
        cfg.job_roles,
    )
    assert us_no_spons["eligible"] is False
    assert any("UNKNOWN" in r for r in us_no_spons["hard_failures"])

    us_remote = evaluate_eligibility_detailed(
        {
            "title": "Backend Engineer",
            "location": "Remote (US)",
            "description": "Python FastAPI backend",
            "work_mode": "Remote",
            "employment_type": "Full-time",
        },
        prof,
        cfg.job_roles,
    )
    assert us_remote["eligible"] is False

    india_role = evaluate_eligibility_detailed(
        {
            "title": "Software Engineer",
            "location": "Bengaluru, India",
            "description": "Python FastAPI backend",
            "work_mode": "Onsite",
            "employment_type": "Full-time",
        },
        prof,
        cfg.job_roles,
    )
    assert india_role["eligible"] is True


def test_resume_validator_narrative_evidence_still_blocks_fabricated_skills():
    from resume_engine.resume_validator import validate_tailored_resume

    prof = _sample_profile()
    prof.internships[0].bullets = ["Built Python data-analysis and machine learning assignments."]
    ok, issues = validate_tailored_resume(
        {
            "name": prof.name,
            "email": prof.email,
            "skills": ["Python", "FastAPI"],
            "summary": "Hands-on experience in Python-based data analysis and FastAPI APIs.",
            "experiences": [{"company": "CodexIntern"}],
        },
        prof,
    )
    assert ok is True, f"Unexpected issues: {issues}"

    bad_ok, bad_issues = validate_tailored_resume(
        {
            "name": prof.name,
            "email": prof.email,
            "skills": ["Python", "Kubernetes"],
            "summary": "Experienced with Rust and Kubernetes.",
            "experiences": [{"company": "CodexIntern"}],
        },
        prof,
    )
    assert bad_ok is False
    assert any("Kubernetes" in i for i in bad_issues)
    assert any("Rust" in i for i in bad_issues)


def test_paused_for_human_action_status_and_scheduled_safe_mode(tmp_path: Path):
    from core.pipeline import JobHunterPipeline

    assert ApplicationStatus.PAUSED_FOR_HUMAN_ACTION.value == "PAUSED_FOR_HUMAN_ACTION"
    xml = build_task_xml(task_name="JOBHUNTER_AI", project_root=tmp_path, interval_hours=12, on_logon=True)
    assert "run-scheduled" in xml

    cfg = load_config(ROOT)
    # Copy config rooted at tmp_path so real data is completely untouched
    from dataclasses import replace
    temp_cfg = replace(
        cfg,
        root=tmp_path,
        application_policy={**cfg.application_policy, "mode": "MODE_3_AUTONOMOUS_AUTHORIZED"},
    )
    pipe = JobHunterPipeline(temp_cfg, adapters=[])
    pipe.profile_mgr.save(_sample_profile())
    _seed_job(pipe.db, "in_1", "AcmeIndia", "Software Engineer", "Bengaluru, India", "Python FastAPI backend")
    res = pipe.run_scheduled_safe(max_prepare=1)
    assert res["mode"] == "SAFE_SCHEDULED_NO_SUBMISSION"
    assert res["recovered_tasks"] == 0  # must NOT recover its own brand-new run!
    assert res["apps_submitted"] == 0
    assert res["emails_sent"] == 0
    assert res["ats_submissions_attempted"] == 0


def test_db_refresh_without_live_probe_preserves_verified_closed_status(tmp_path: Path):
    db = Database(tmp_path / "keep.db")
    cfg = load_config(ROOT)
    prof = _sample_profile()
    _seed_job(db, "closed_j", "ClosedCo", "SWE", "Bengaluru, India", "Closed role")
    db.update_listing_status("closed_j", ListingStatus.CLOSED.value, reason="HTTP 404", http_status=404)
    classify_and_refresh_database(db, cfg, prof, verify_live_urls=False)
    assert db.get_job("closed_j")["listing_status"] == ListingStatus.CLOSED.value


def test_extract_apply_email_handles_hn_formats_and_blocks_utility():
    from application_engine.adapters.email_app import extract_apply_email

    assert extract_apply_email("Email recruiting@albert.com with your track.", ats_platform="ycombinator") == "recruiting@albert.com"
    assert extract_apply_email("To apply, email roman@altfunding.com with your resume.", ats_platform="ycombinator") == "roman@altfunding.com"
    assert extract_apply_email("Email accommodations@acme.com if you need help.", ats_platform="direct_career") is None
    assert extract_apply_email("Email recruiting@acme.com with your resume.", ats_platform="greenhouse") is None


def test_clever_workbench_excludes_and_reconciles_non_actionable_apps(tmp_path: Path):
    db = Database(tmp_path / "rec.db")
    prof = _sample_profile()
    _seed_job(db, "j_ok", "GoodCo", "SWE", "Bengaluru, India", "Python role")
    _seed_job(db, "j_ne", "BadCo", "Senior Manager", "US", "Excluded role")
    _seed_job(db, "j_rej", "LowCo", "Ops", "Bengaluru, India", "Rejected role")
    _seed_job(db, "j_sent", "SentCo", "SWE", "Remote", "Already sent role")

    a_ok = db.get_or_create_application("j_ok", initial_status="WAITING_FOR_CLEVER")
    a_ne = db.get_or_create_application("j_ne", initial_status="NOT_ELIGIBLE")
    a_rej = db.get_or_create_application("j_rej", initial_status="REJECTED")
    a_sent = db.get_or_create_application("j_sent", initial_status="EMAIL_SENT")

    for rid, jid, aid in (
        ("h_ok", "j_ok", a_ok["application_id"]),
        ("h_ne", "j_ne", a_ne["application_id"]),
        ("h_rej", "j_rej", a_rej["application_id"]),
        ("h_sent", "j_sent", a_sent["application_id"]),
    ):
        db.save_humanization_record({
            "record_id": rid,
            "job_id": jid,
            "application_id": aid,
            "content_type": "summary",
            "original_text": "Test Candidate built Python and FastAPI services graduating in 2027 with 8.5 CGPA.",
            "integration_mode": "manual_queue",
            "status": HumanizationStatus.CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE.value,
        })

    wb = CleverWorkbench(db)
    # Active queue shows ONLY a_ok
    groups = wb.list_pending_grouped(prof)
    assert [g["application_id"] for g in groups] == [a_ok["application_id"]]
    # Refuses humanizing NOT_ELIGIBLE / EMAIL_SENT
    rej_res = wb.submit_user_confirmed_output(
        record_id="h_ne",
        humanized_text="Test Candidate builds Python APIs (2027, 8.5).",
        user_confirmed_clever_processed=True,
        profile=prof,
    )
    assert rej_res["ok"] is False
    assert rej_res["status"] == "APPLICATION_NOT_ACTIONABLE"

    # Reconcile transitions excluded -> SKIPPED_NOT_ELIGIBLE and sent -> SKIPPED_ALREADY_SUBMITTED
    rec = wb.reconcile_queue()
    assert rec["marked_skipped_not_eligible"] == 2
    assert rec["marked_skipped_already_submitted"] == 1
    assert db.get_analytics()["humanization_pending"] == 1
    assert db.get_analytics()["humanization_pending_apps"] == 1
    assert db.get_analytics()["humanization_skipped"] == 3
    # Audit history rows preserved (not deleted)
    assert len(db.list_humanization_records()) == 4


def test_effective_humanization_status_and_overview_table_consistency():
    from core.statuses import effective_humanization_status

    # Excluded statuses must NEVER display WAITING_FOR_CLEVER
    assert effective_humanization_status("CLOSED", "WAITING_FOR_CLEVER") == "SKIPPED_NOT_ELIGIBLE"
    assert effective_humanization_status("EXPIRED", "WAITING_FOR_CLEVER") == "SKIPPED_NOT_ELIGIBLE"
    assert effective_humanization_status("NOT_ELIGIBLE", "WAITING_FOR_CLEVER") == "SKIPPED_NOT_ELIGIBLE"
    assert effective_humanization_status("REJECTED", "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE") == "SKIPPED_NOT_ELIGIBLE"
    # Submitted statuses must NEVER display active humanization status
    assert effective_humanization_status("EMAIL_SENT", "WAITING_FOR_CLEVER") == "SKIPPED_ALREADY_SUBMITTED"
    assert effective_humanization_status("APPLIED", "GENERATED") == "SKIPPED_ALREADY_SUBMITTED"
    # Dreamshift exception remains honestly recorded (not an active queue state)
    assert effective_humanization_status("EMAIL_SENT", "USER_AUTHORIZED_EXCEPTION") == "USER_AUTHORIZED_EXCEPTION"
    # Actionable rows retain their genuine humanization status
    assert effective_humanization_status("WAITING_FOR_CLEVER", "WAITING_FOR_CLEVER") == "WAITING_FOR_CLEVER"
    assert effective_humanization_status("AWAITING_USER_INPUT", "WAITING_FOR_CLEVER") == "WAITING_FOR_CLEVER"
    assert effective_humanization_status("CONTENT_VALIDATED", "CLEVER_WIDGET_OUTPUT_USER_CONFIRMED") == "CLEVER_WIDGET_OUTPUT_USER_CONFIRMED"

    # Verify live /api/overview applications payload obeys all rules without mutating DB
    client = TestClient(create_app())
    r = client.get("/api/overview")
    assert r.status_code == 200
    data = r.json()
    for row in data["applications"]:
        eff = row["effective_humanization_status"]
        if row["status"] in {"CLOSED", "EXPIRED", "NOT_ELIGIBLE", "REJECTED"}:
            assert eff not in {"WAITING_FOR_CLEVER", "GENERATED", "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE"}
            assert eff == "SKIPPED_NOT_ELIGIBLE"
        elif row["status"] in {"EMAIL_SENT", "APPLIED", "DELIVERY_CONFIRMED"}:
            assert eff not in {"WAITING_FOR_CLEVER", "GENERATED", "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE"}
    # Confirm KPIs obey reconciliation invariants (live pending Clever count drops as user confirms items)
    a = data["analytics"]
    assert a["total_jobs_discovered"] == a["score_eligible_total"] + a["apps_not_eligible"]
    assert a["score_eligible_total"] == (
        a["eligible_jobs"]
        + a["apps_rejected"]
        + a["by_status"].get("WAITING_FOR_CLEVER", 0)
        + a["by_status"].get("CONTENT_VALIDATED", 0)
        + a["by_status"].get("PREPARED", 0)
        + a["by_status"].get("READY_FOR_SUBMISSION", 0)
        + a["by_status"].get("PAUSED_FOR_HUMAN_ACTION", 0)
        + a["by_status"].get("APPLIED", 0)
        + a["by_status"].get("DELIVERY_CONFIRMED", 0)
        + a["by_status"].get("SUBMISSION_UNVERIFIED", 0)
        + a["by_status"].get("FAILED", 0)
        + a["apps_pending_user"]
        + a["apps_email_sent"]
        + a["apps_closed"]
    )
    assert a["humanization_pending"] >= 0
    assert a["humanization_pending_apps"] >= 0
    assert a["apps_email_sent"] >= 0
