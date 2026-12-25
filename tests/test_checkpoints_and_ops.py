from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.adapters.ashby_app import _classify_ashby_field
from application_engine.adapters.greenhouse_app import _classify_greenhouse_field
from application_engine.adapters.lever_app import _classify_lever_field
from application_engine.checkpoints import (
    CHECKPOINT_CATEGORIES,
    HumanCheckpointManager,
    classify_blocker_categories,
    classify_field_checkpoint,
)
from core.process_lock import ProcessLockError, acquire_process_lock
from core.statuses import ApplicationStatus, HumanizationStatus
from database.db import Database
from database.models import CandidateProfile
from job_engine.eligibility import evaluate_eligibility_detailed


def _prof(work_auth: str = "UNKNOWN") -> CandidateProfile:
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


def test_checkpoint_categories_and_register_persistence_and_resume(tmp_path: Path):
    db = Database(tmp_path / "cp.db")
    conf_dir = tmp_path / "confirmations"
    conf_dir.mkdir()

    # Seed open India checkpoint app
    db.upsert_job({
        "job_id": "j_india", "source_name": "greenhouse", "source_job_id": "1",
        "ats_platform": "greenhouse", "company": "AcmeIndia", "title": "Junior AI Engineer",
        "description": "Python FastAPI", "location": "Bengaluru, India",
        "work_mode": "Onsite", "employment_type": "Full-time",
        "original_url": "https://boards.greenhouse.io/acme/jobs/1",
        "application_url": "https://boards.greenhouse.io/acme/jobs/1",
        "dedup_key": "dk1", "content_hash": "ch1",
        "listing_status": "OPEN_AND_ACTIONABLE", "remote_scope": "india_onsite_or_hybrid",
    })
    with db.transaction() as conn:
        conn.execute(
            "UPDATE discovered_jobs SET listing_status = 'OPEN_AND_ACTIONABLE', remote_scope = 'india_onsite_or_hybrid' WHERE job_id = 'j_india'"
        )
    app1 = db.get_or_create_application("j_india", initial_status=ApplicationStatus.AWAITING_USER_INPUT.value)["application_id"]
    db.update_application_status(
        app1,
        ApplicationStatus.AWAITING_USER_INPUT.value,
        details="Paused on captcha",
        extra_fields={
            "humanization_status": HumanizationStatus.HUMANIZED.value,
            "content_validated": 1,
            "last_error": "Paused on greenhouse adapter (blockers: recaptcha; 2 field(s) need candidate input)",
        },
    )
    (conf_dir / f"greenhouse_AcmeIndia_{app1}_review.json").write_text(json.dumps({
        "platform": "greenhouse",
        "page_url": "https://boards.greenhouse.io/acme/jobs/1",
        "blockers_detected": ["recaptcha"],
        "filled_fields": [{"field": "first_name", "label": "First Name*"}],
        "uploaded_documents": [{"field": "resume_file", "file": "r.pdf"}],
        "paused_fields": [
            {"label": "Are you authorized to work in India?*", "reason": "work_authorization_question"},
            {"label": "Why do you want to join Acme?*", "reason": "unfamiliar_mandatory_question"},
        ],
        "screenshot_path": str(conf_dir / "ss.png"),
    }), encoding="utf-8")

    # Seed already-sent app (must NOT appear in checkpoint register or be resumable)
    db.upsert_job({
        "job_id": "j_sent", "source_name": "hn_hiring", "source_job_id": "2",
        "ats_platform": "ycombinator", "company": "SentCo", "title": "SWE",
        "description": "Remote worldwide", "location": "Remote",
        "work_mode": "Remote", "employment_type": "Full-time",
        "original_url": "https://news.ycombinator.com/item?id=2",
        "application_url": "https://news.ycombinator.com/item?id=2",
        "dedup_key": "dk2", "content_hash": "ch2",
        "listing_status": "OPEN_AND_ACTIONABLE", "remote_scope": "worldwide_remote",
    })
    app_sent = db.get_or_create_application("j_sent", initial_status=ApplicationStatus.EMAIL_SENT.value)["application_id"]

    mgr = HumanCheckpointManager(db, conf_dir)
    out_p, reg = mgr.export_register()
    assert out_p.exists()
    assert reg["total_checkpoints"] == 1
    assert reg["india_or_worldwide_count"] == 1
    cp = reg["checkpoints"][0]
    assert cp["application_id"] == app1
    assert "CAPTCHA_REQUIRED" in cp["checkpoint_categories"]
    assert "WORK_AUTHORIZATION_REQUIRED" in cp["checkpoint_categories"]
    assert "PERSONAL_ESSAY_REQUIRED" in cp["checkpoint_categories"]
    assert all(c in CHECKPOINT_CATEGORIES for c in cp["checkpoint_categories"])
    assert cp["can_resume_automatically_after_checkpoint"] is True

    # Idempotent resume plan preserves docs and blocks already-sent app
    plan = mgr.plan_resume(app1)
    assert plan["can_resume"] is True
    assert plan["skip_resume_regeneration"] is True
    assert plan["skip_humanization"] is True
    assert mgr.plan_resume(app_sent)["can_resume"] is False
    assert "ALREADY_TERMINAL" in mgr.plan_resume(app_sent)["reason"]

    # Closed listing cannot resume
    with db.transaction() as conn:
        conn.execute("UPDATE discovered_jobs SET listing_status = 'CLOSED' WHERE job_id = 'j_india'")
    assert mgr.plan_resume(app1)["can_resume"] is False
    assert "CLOSED" in mgr.plan_resume(app1)["reason"]


def test_ambiguous_prose_fields_never_misclassified_as_contact_fields():
    ambiguous = [
        ("In this role you will be interacting with clients via email. Share an example of a technical problem you solved*", "textarea"),
        ("Please describe a project where you automated phone support workflows for customers and explain the outcome*", "textarea"),
        ("Tell us about your experience working with distributed teams at a previous company and your preferred location*", "textarea"),
        ("Paste a short summary of the website or LinkedIn profile improvements you would recommend for our product*", "textarea"),
        ("List the top skills and university coursework that prepare you for this role in detail*", "textarea"),
    ]
    for label, ftype in ambiguous:
        assert _classify_greenhouse_field(label, "question_99", "", ftype)["canonical"] is None
        assert _classify_lever_field(label, "cards[0][field0]", ftype)["canonical"] is None
        assert _classify_ashby_field(label, "q99", ftype)["canonical"] is None

    # Legitimate short contact inputs still classify properly
    assert _classify_greenhouse_field("Email*", "email", "email", "text")["canonical"] == "email"
    assert _classify_greenhouse_field("Phone*", "phone", "phone", "tel")["canonical"] == "phone"
    assert _classify_greenhouse_field("LinkedIn Profile", "q_li", "", "text")["canonical"] == "linkedin_url"
    assert _classify_lever_field("Current company", "org", "text")["canonical"] == "current_company"
    assert _classify_ashby_field("GitHub URL", "github", "url")["canonical"] == "github_url"


def test_work_authorization_and_worldwide_remote_filtering():
    prof = _prof("UNKNOWN")
    cfg = {"experience_preferences": {"max_years": 2, "accept_internships": True, "accept_full_time": True}}

    us_remote = {
        "title": "Junior Software Engineer",
        "location": "Remote (US Only)",
        "work_mode": "Remote",
        "employment_type": "Full-time",
        "description": "Must be authorized to work in the United States. Unable to sponsor visas.",
    }
    res_us = evaluate_eligibility_detailed(us_remote, prof, cfg)
    assert res_us["eligible"] is False
    assert res_us["dimensions"]["work_authorization"] == "FAIL"

    worldwide = {
        "title": "Software Engineer (New Grad)",
        "location": "REMOTE (anywhere in the world)",
        "work_mode": "Remote",
        "employment_type": "Full-time",
        "description": "We hire globally including India. Python, FastAPI, TypeScript.",
    }
    res_ww = evaluate_eligibility_detailed(worldwide, prof, cfg)
    assert res_ww["eligible"] is True
    assert res_ww["dimensions"]["location_relocation"] == "PASS"

    india = {
        "title": "AI Engineer Intern",
        "location": "Bengaluru, India",
        "work_mode": "Onsite",
        "employment_type": "Internship",
        "description": "Build LLM evaluation tools in Python.",
    }
    res_in = evaluate_eligibility_detailed(india, prof, cfg)
    assert res_in["eligible"] is True
    assert res_in["actionability"] == "DIRECTLY_ACTIONABLE"


def test_process_lock_prevents_overlap_and_reclaims_stale(tmp_path: Path):
    lock_file = tmp_path / "monitor.lock"
    with acquire_process_lock(lock_file, owner="t1"):
        assert lock_file.exists()
        with pytest.raises(ProcessLockError):
            with acquire_process_lock(lock_file, owner="t2"):
                pass
    assert not lock_file.exists()

    # Stale lock with dead PID is automatically reclaimed
    lock_file.write_text(json.dumps({"owner": "crashed", "pid": 99999999, "ts": time.time() - 10}), encoding="utf-8")
    with acquire_process_lock(lock_file, owner="t3"):
        data = json.loads(lock_file.read_text(encoding="utf-8"))
        assert data["pid"] == os.getpid()
    assert not lock_file.exists()


def test_checkpoint_field_classification_helpers():
    assert classify_field_checkpoint("Do you require visa sponsorship?", "") == "SPONSORSHIP_REQUIRED"
    assert classify_field_checkpoint("I agree to the Privacy Policy", "legal_declaration") == "LEGAL_CONSENT_REQUIRED"
    assert classify_field_checkpoint("Indicate your weekend shift preference", "") == "AVAILABILITY_CONFIRMATION_REQUIRED"
    assert classify_field_checkpoint("Multi-step flow includes 'Take Interview'", "") == "INTERVIEW_REQUIRES_CANDIDATE"
    cats = classify_blocker_categories(["hcaptcha", "experience_mismatch_needs_review"], [])
    assert cats == ["CAPTCHA_REQUIRED", "EXPERIENCE_MISMATCH"]
