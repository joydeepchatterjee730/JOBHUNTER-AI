from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.config import AppConfig, ensure_directories
from core.security import SecretVault, redact_secrets
from core.statuses import ApplicationStatus, AuthorizationMode, HumanizationStatus
from database.db import Database
from database.models import CandidateProfile, ExperienceItem, ProjectItem
from humanizer.clever_adapter import CleverAdapter
from humanizer.humanization_status import detect_clever_integration_status
from humanizer.humanization_validator import validate_humanized_content
from job_engine.adapters.ashby import AshbyAdapter
from job_engine.adapters.base import JobSourceAdapter
from job_engine.adapters.direct_career import DirectCareerAdapter
from job_engine.adapters.greenhouse import GreenhouseAdapter
from job_engine.adapters.lever import LeverAdapter
from job_engine.adapters.ycombinator import YCombinatorAdapter
from job_engine.deduplication import deduplicate_batch
from job_engine.discovery import DiscoveryEngine
from job_engine.freshness_filter import is_within_overlap_window
from job_engine.job_normalizer import build_normalized_job
from job_engine.job_scoring import score_job
from profile_engine.github_importer import extract_github_username
from profile_engine.profile_manager import ProfileManager
from quality_engine.application_validation import validate_application_package
from resume_engine.resume_exporter import export_docx, export_pdf
from resume_engine.resume_parser import parse_resume
from resume_engine.resume_tailor import ResumeTailor
from resume_engine.resume_validator import validate_tailored_resume
from ai_engine.orchestrator import AIOrchestrator
from ai_engine.providers.siwc_provider import generate_pkce_pair
from ai_engine.structured_output import parse_json_payload
from scheduler.scheduler import SchedulerManager
from tracker.excel_manager import ExcelTrackerManager


def _make_profile() -> CandidateProfile:
    return CandidateProfile(
        name="Aarav Sharma",
        email="aarav.sharma@example.com",
        phone="+91-9876543210",
        location="Bengaluru, India",
        linkedin_url="https://linkedin.com/in/aarav-sharma",
        github_url="https://github.com/aarav-sharma",
        university="VIT Vellore",
        branch="Computer Science",
        graduation_year="2026",
        cgpa="8.9/10",
        technical_skills=["Python", "PyTorch", "SQL", "FastAPI", "Docker", "Machine Learning", "LLM"],
        internships=[
            ExperienceItem(
                company="Acme Labs",
                role="AI Intern",
                start_date="May 2025",
                end_date="Aug 2025",
                is_internship=True,
                bullets=["Built FastAPI inference service in Python with SQL logging."],
                skills=["Python", "FastAPI", "SQL"],
            )
        ],
        projects=[
            ProjectItem(
                name="RagBot",
                description="Built a Python LLM question-answering service with Docker.",
                github_url="https://github.com/aarav-sharma/ragbot",
                technologies=["Python", "LLM", "Docker"],
            )
        ],
    )


def _make_config(tmp_path: Path) -> AppConfig:
    ensure_directories(tmp_path)
    return AppConfig(
        root=tmp_path,
        job_roles={
            "categories": {
                "artificial_intelligence": {"titles": ["AI Engineer", "LLM Engineer"]},
                "software_engineering": {"titles": ["Software Engineer", "Backend Developer"]},
            },
            "experience_preferences": {
                "min_years": 0,
                "max_years": 2,
                "accept_internships": True,
                "accept_full_time": True,
                "exclude_senior_keywords": ["senior", "staff", "principal", "lead"],
            },
            "locations": {"preferred": ["India", "Bengaluru", "Remote"], "allow_international_if_authorized": True},
        },
        preferences={
            "scoring_weights": {
                "technical_skills": 0.30,
                "experience_alignment": 0.20,
                "role_relevance": 0.15,
                "education_eligibility": 0.15,
                "location_work_mode": 0.10,
                "industry_preferences": 0.10,
            },
            "thresholds": {"minimum_fit_score": 50.0, "excellent_match": 85.0, "strong_match": 70.0, "moderate_match": 55.0},
            "discovery": {"overlap_window_hours": 24, "max_new_jobs_per_run": 50, "max_jobs_to_evaluate_per_run": 50},
            "preferred_industries": ["ai", "saas"],
            "humanizer": {"hard_block_unhumanized": True},
            "scheduler": {"task_name": "JOBHUNTER_AI_TEST"},
        },
        sources={"sources": {"greenhouse": {"enabled": True, "type": "ats_api", "classification": "FULLY_SUPPORTED", "apply_classification": "LIMITED_BROWSER_AUTOMATION"}}},
        model_config={"provider_priority": ["deterministic_fallback"]},
        application_policy={
            "mode": AuthorizationMode.MODE_1_PREPARE_ONLY.value,
            "autonomous_criteria": {
                "min_match_score": 70.0,
                "require_eligible": True,
                "require_content_validated": True,
                "require_clever_humanized": True,
                "allowed_ats_platforms": ["greenhouse", "local_test_form"],
                "headless": True,
                "capture_screenshots": False,
            },
        },
    )


class _StubAdapter(JobSourceAdapter):
    def __init__(self, name: str, jobs: list[dict[str, Any]], should_fail: bool = False) -> None:
        self.source_name = name
        self.ats_platform = name
        self._jobs = jobs
        self.should_fail = should_fail

    def search_jobs(self, since_iso: str | None = None, max_results: int = 100) -> list[dict[str, Any]]:
        if self.should_fail:
            raise RuntimeError("Simulated source timeout")
        return list(self._jobs[:max_results])

    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        return raw_or_id if isinstance(raw_or_id, dict) else {}

    def normalize_job(self, raw: dict[str, Any]):
        return build_normalized_job(
            source_name=self.source_name,
            source_job_id=raw["id"],
            ats_platform=self.ats_platform,
            company=raw["company"],
            title=raw["title"],
            description_plain=raw["description"],
            location=raw["location"],
            posting_date=raw.get("posting_date"),
            original_url=raw["url"],
            application_url=raw["url"],
        )


def test_security_redaction_and_vault(tmp_path: Path) -> None:
    msg = "Error sk-proj_1234567890abcdefghijklmnop Bearer abcdefghijklmnop api_key=mysecret123"
    red = redact_secrets(msg)
    assert "1234567890" not in red
    assert "mysecret123" not in red
    assert "REDACTED" in red

    vault = SecretVault(tmp_path / "vault.enc")
    vault.save({"access_token": "tok_xyz"})
    assert vault.load() == {"access_token": "tok_xyz"}
    vault.clear()
    assert vault.load() is None


def test_pkce_and_structured_output() -> None:
    verifier, challenge = generate_pkce_pair()
    assert verifier and challenge and verifier != challenge
    parsed = parse_json_payload('```json\n{"score": 88, "eligible": true}\n```')
    assert parsed["score"] == 88 and parsed["eligible"] is True


def test_github_username_extraction() -> None:
    assert extract_github_username("https://github.com/octocat/") == "octocat"
    assert extract_github_username("octocat") == "octocat"


def test_resume_export_and_parse_roundtrip(tmp_path: Path) -> None:
    prof = _make_profile()
    data = {
        "name": prof.name,
        "email": prof.email,
        "phone": prof.phone,
        "location": prof.location,
        "summary": "Python and Machine Learning engineer.",
        "skills": prof.all_skills(),
        "experiences": [e.model_dump() for e in prof.internships],
        "projects": [p.model_dump() for p in prof.projects],
        "education": [{"degree": "B.Tech", "branch": "CSE", "institution": prof.university, "graduation_year": "2026", "cgpa": "8.9/10"}],
    }
    docx_p = export_docx(data, tmp_path / "resume.docx")
    pdf_p = export_pdf(data, tmp_path / "resume.pdf")
    assert docx_p.exists() and docx_p.stat().st_size > 1000
    assert pdf_p.exists() and pdf_p.stat().st_size > 1000

    parsed_docx = parse_resume(docx_p)
    parsed_pdf = parse_resume(pdf_p)
    assert parsed_docx["email"] == prof.email
    assert "Python" in parsed_docx["technical_skills"]
    assert parsed_pdf["email"] == prof.email
    assert "PyTorch" in parsed_pdf["technical_skills"]


def test_profile_manager_preserves_verified_fields(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path)
    pm = ProfileManager(cfg.profile_path, db)
    prof = _make_profile()
    pm.save(prof)
    loaded = pm.load()
    assert loaded.name == "Aarav Sharma"
    assert loaded.verified_facts_hash
    assert pm.missing_required_fields(loaded) == []


def test_adapter_normalizers_and_parsers() -> None:
    gh = GreenhouseAdapter()
    nj_gh = gh.normalize_job({
        "_board_token": "acme", "id": 101, "title": "AI Engineer Intern",
        "location": {"name": "Bengaluru, India"}, "content": "<p>Python PyTorch SQL</p>",
        "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
    })
    assert nj_gh.ats_platform == "greenhouse" and "Python" in nj_gh.skills

    lv = LeverAdapter()
    nj_lv = lv.normalize_job({
        "_board_slug": "beta", "id": "abc", "text": "Junior Backend Developer",
        "categories": {"location": "Remote", "commitment": "Full-time"},
        "descriptionPlain": "Python FastAPI Docker 0-2 years",
        "hostedUrl": "https://jobs.lever.co/beta/abc",
        "createdAt": 1730000000000,
    })
    assert nj_lv.work_mode == "Remote" and nj_lv.posting_date is not None

    ab = AshbyAdapter()
    nj_ab = ab.normalize_job({
        "_board_name": "gamma", "id": "xyz", "title": "ML Engineer",
        "location": "Remote", "isRemote": True, "employmentType": "FullTime",
        "descriptionPlain": "PyTorch Python LLM", "jobUrl": "https://jobs.ashbyhq.com/gamma/xyz",
        "compensation": {"compensationTierSummary": "$120K - $150K"},
    })
    assert nj_ab.salary == "$120K - $150K"

    dc = DirectCareerAdapter()
    html = '<script type="application/ld+json">{"@type":"JobPosting","title":"Data Engineer","hiringOrganization":{"name":"DataCo"},"description":"SQL Python","url":"https://dataco.example/jobs/1"}</script>'
    postings = dc.extract_jsonld_job_postings(html)
    assert len(postings) == 1 and postings[0]["title"] == "Data Engineer"

    import html as html_lib, json as json_lib
    yc_payload = html_lib.escape(json_lib.dumps({"props": {"jobs": [{"id": 9, "title": "AI Engineer", "companyName": "YCStartup"}]}}))
    yc = YCombinatorAdapter()
    assert len(yc.parse_inertia_jobs(f'<div data-page="{yc_payload}"></div>')) == 1


def test_employment_type_word_boundary_and_hn_url_trim() -> None:
    from job_engine.job_normalizer import infer_employment_type
    from job_engine.adapters.hn_hiring import HNHiringAdapter

    # "Internal" must NOT match "intern"
    assert infer_employment_type("Staff Software Engineer, Internal Products") == "Full-time"
    assert infer_employment_type("Software Engineer Intern (Summer 2027)") == "Internship"

    hn = HNHiringAdapter()
    nj = hn.normalize_job({
        "objectID": "999999",
        "comment_text": "Taskdesk | Student SWE | REMOTE<p>https://github.com/taskdeskdev/taskdesk<p>Stack: TypeScript, React",
        "created_at": "2026-12-01T12:00:00Z",
    })
    assert nj.application_url == "https://github.com/taskdeskdev/taskdesk"


def test_greenhouse_field_mapping_and_short_skill_case_sensitivity() -> None:
    from application_engine.adapters.greenhouse_app import _classify_greenhouse_field
    from resume_engine.resume_parser import extract_skills_from_text

    # Graduation date question mentioning "university" must NOT map to university!
    grad = _classify_greenhouse_field(
        "If you are currently enrolled in university or a program, what is your expected graduation date?*",
        "q_grad",
        "q_grad",
        "text",
    )
    assert grad["canonical"] == "graduation_year"

    pref = _classify_greenhouse_field("Preferred First Name", "pref", "pref", "text")
    assert pref["canonical"] == "preferred_first_name"

    auth = _classify_greenhouse_field("Are you authorized to work in the country for which you applied? *", "wa", "wa", "text")
    assert auth["sensitive"] == "work_authorization_question"

    # Lowercase English "go" must NOT falsely match Golang skill "Go"
    skills = extract_skills_from_text("We want engineers who can go fast and build Python APIs.")
    assert "Python" in skills and "Go" not in skills


def test_strengthened_eligibility_catches_phd_and_sde3(tmp_path: Path) -> None:
    from job_engine.eligibility import evaluate_eligibility_detailed

    cfg = _make_config(tmp_path)
    prof = _make_profile()
    phd_job = {
        "title": "PhD Intern, AI Applied Scientist (2027)",
        "description": "Must be a 4th- or 5th-year Ph.D. student with publications.",
        "location": "San Francisco, CA",
        "work_mode": "Onsite",
        "employment_type": "Internship",
    }
    res_phd = evaluate_eligibility_detailed(phd_job, prof, cfg.job_roles)
    assert res_phd["eligible"] is False
    assert res_phd["dimensions"]["education_batch"] == "FAIL"

    sde3_job = {
        "title": "SDE3 Backend",
        "description": "Python FastAPI backend.",
        "location": "Bengaluru, India",
        "work_mode": "Onsite",
        "employment_type": "Full-time",
    }
    res_sde3 = evaluate_eligibility_detailed(sde3_job, prof, cfg.job_roles)
    assert res_sde3["eligible"] is False
    assert res_sde3["dimensions"]["seniority"] == "FAIL"


def test_scoring_eligibility_gate_overrides_high_skill_score(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    prof = _make_profile()
    senior_job = build_normalized_job(
        source_name="greenhouse", source_job_id="s1", ats_platform="greenhouse",
        company="BigCo", title="Senior AI Engineer",
        description_plain="Required: Python, PyTorch, SQL, FastAPI, Docker, Machine Learning, LLM. 6+ years experience.",
        location="Bengaluru, India", job_roles_cfg=cfg.job_roles,
    ).model_dump()
    res = score_job(senior_job, prof, cfg.job_roles, cfg.preferences)
    assert res["eligible"] is False
    assert res["classification"] == "Not Eligible"

    junior_job = build_normalized_job(
        source_name="greenhouse", source_job_id="j1", ats_platform="greenhouse",
        company="StartupAI", title="AI Engineer",
        description_plain="Required: Python, PyTorch, SQL, FastAPI, LLM. 0-2 years experience. AI SaaS startup.",
        location="Remote", job_roles_cfg=cfg.job_roles,
    ).model_dump()
    res_j = score_job(junior_job, prof, cfg.job_roles, cfg.preferences)
    assert res_j["eligible"] is True
    assert res_j["overall_score"] >= 70.0


def test_incremental_discovery_dedup_jd_versioning_and_source_failure(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path)
    prof = _make_profile()

    job_v1 = {
        "id": "1", "company": "StartupAI", "title": "AI Engineer",
        "description": "Python PyTorch SQL 0-1 years", "location": "Remote",
        "url": "https://boards.greenhouse.io/startupai/1",
    }
    dup_job = {
        "id": "99", "company": "StartupAI Inc.", "title": "AI Engineer",
        "description": "Python PyTorch SQL 0-1 years", "location": "Remote",
        "url": "https://jobs.lever.co/startupai/99",
    }
    engine = DiscoveryEngine(db, cfg, adapters=[
        _StubAdapter("greenhouse", [job_v1]),
        _StubAdapter("lever", [dup_job]),
        _StubAdapter("ashby", [], should_fail=True),
    ])
    s1 = engine.discover()
    assert s1["jobs_new"] == 1
    assert s1["duplicates_in_batch"] == 1
    assert s1["sources"]["ashby"]["status"] == "FAILED"
    assert db.get_source_sync_state("ashby")["last_success_at"] is None
    assert db.get_source_sync_state("greenhouse")["last_success_at"] is not None

    # Second run with identical job -> 0 new, 0 updated
    s2 = engine.discover()
    assert s2["jobs_new"] == 0 and s2["jobs_updated"] == 0

    # Third run with changed JD -> version incremented
    job_v2 = dict(job_v1, description="Python PyTorch SQL Docker FastAPI LLM 0-2 years updated")
    engine_v2 = DiscoveryEngine(db, cfg, adapters=[_StubAdapter("greenhouse", [job_v2])])
    s3 = engine_v2.discover()
    assert s3["jobs_updated"] == 1

    # Overlap window check
    assert is_within_overlap_window("2026-12-24T00:00:00+00:00", "2026-12-24T12:00:00+00:00", overlap_hours=24) is True
    assert is_within_overlap_window("2026-12-20T00:00:00+00:00", "2026-12-24T12:00:00+00:00", overlap_hours=24) is False

    # Scoring + unique dedup batch sanity
    _, dups = deduplicate_batch([
        {"dedup_key": "k1", "source_name": "manual_import", "source_job_id": "1"},
        {"dedup_key": "k1", "source_name": "greenhouse", "source_job_id": "2"},
    ])
    assert dups == 1

    ev = engine.evaluate_pending(prof)
    assert ev["eligible"] == 1


def test_clever_humanizer_honest_status_export_import_and_validation(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path)
    prof = _make_profile()
    status = detect_clever_integration_status()
    assert status["status"] == HumanizationStatus.CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE.value

    job = build_normalized_job(
        source_name="greenhouse", source_job_id="h1", ats_platform="greenhouse",
        company="Acme", title="AI Engineer", description_plain="Python LLM", location="Remote",
    ).model_dump()
    db.upsert_job(job)
    app = db.get_or_create_application(job["job_id"])

    adapter = CleverAdapter(db, cfg.clever_queue_dir)
    rec = adapter.submit_text(
        job_id=job["job_id"], application_id=app["application_id"],
        content_type="summary",
        original_text="Aarav Sharma graduated in 2026 with CGPA 8.9/10 and skills in Python and LLM.",
        profile=prof,
    )
    assert rec["status"] == HumanizationStatus.CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE.value

    exp_path, count = adapter.export_pending_bundle()
    assert count == 1 and exp_path.exists()

    # Reject hallucinated skill (Kubernetes not in profile)
    bad_ok, bad_issues = validate_humanized_content(
        rec["original_text"],
        "Aarav Sharma graduated in 2026 with CGPA 8.9/10 and skills in Python, LLM, and Kubernetes.",
        prof,
    )
    assert bad_ok is False and any("Kubernetes" in i for i in bad_issues)

    # Import valid returned text
    payload = json.loads(exp_path.read_text(encoding="utf-8"))
    payload["items"][0]["humanized_text"] = (
        "Aarav Sharma, class of 2026 (CGPA 8.9/10), brings practical experience in Python and LLM systems."
    )
    ret_file = tmp_path / "returned.json"
    ret_file.write_text(json.dumps(payload), encoding="utf-8")
    imp = adapter.import_returned_bundle(ret_file, prof)
    assert imp["imported"] == 1 and imp["validated"] == 1
    assert db.get_application(app["application_id"])["humanization_status"] == "HUMANIZED"


def test_tailor_validate_and_application_gate(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path)
    prof = _make_profile()
    job = build_normalized_job(
        source_name="greenhouse", source_job_id="t1", ats_platform="greenhouse",
        company="StartupAI", title="AI Engineer",
        description_plain="Python PyTorch LLM Docker FastAPI", location="Remote",
    ).model_dump()
    db.upsert_job(job)

    ai = AIOrchestrator(db, cfg)
    tailor = ResumeTailor(db, ai, cfg.tailored_resumes_dir)
    out = tailor.build_tailored_resume(prof, job, matched_skills=["Python", "PyTorch"])
    assert Path(out["pdf_path"]).exists()
    assert Path(out["docx_path"]).exists()
    assert out["validation_passed"] is True

    bad_ok, bad_issues = validate_tailored_resume(
        {"name": "Someone Else", "email": prof.email, "skills": ["Rust"], "summary": "", "experiences": []},
        prof,
    )
    assert bad_ok is False and len(bad_issues) >= 2

    gate_blocked, _ = validate_application_package(
        profile=prof, job=job, resume_pdf_path=out["pdf_path"],
        cover_letter_text="Dear StartupAI team...", summary_text=out["summary"],
        humanization_status="WAITING_FOR_CLEVER", require_clever_humanized=True,
    )
    assert gate_blocked is False


def test_restart_recovery_backup_excel_and_scheduler(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    db = Database(cfg.db_path)
    job = build_normalized_job(
        source_name="greenhouse", source_job_id="r1", ats_platform="greenhouse",
        company="RecoverCo", title="AI Engineer", description_plain="Python", location="Remote",
    ).model_dump()
    db.upsert_job(job)
    app = db.get_or_create_application(job["job_id"])
    db.update_application_status(app["application_id"], ApplicationStatus.SUBMITTING.value, details="mid-flight")

    # Simulate restart recovery
    recovered = db.recover_interrupted_tasks()
    assert recovered >= 1
    assert db.get_application(app["application_id"])["status"] == ApplicationStatus.SUBMISSION_UNVERIFIED.value

    # Guard against reverting verified APPLIED
    db.update_application_status(
        app["application_id"], ApplicationStatus.APPLIED.value,
        details="verified", extra_fields={"submission_verified": 1, "confirmation_reference": "CONF-123"},
    )
    try:
        db.update_application_status(app["application_id"], ApplicationStatus.FAILED.value)
        assert False, "Should have refused to revert verified APPLIED"
    except RuntimeError:
        pass

    backup_path = db.backup()
    assert backup_path.exists() and backup_path.stat().st_size > 0

    # Sync Excel twice -> same single workbook with 6 sheets
    xl = ExcelTrackerManager(db, cfg.tracker_path)
    p1 = xl.sync()
    p2 = xl.sync()
    assert p1 == p2 and p1.exists()
    from openpyxl import load_workbook

    wb = load_workbook(str(p1))
    assert set(wb.sheetnames) == {
        "Application Overview", "Applications", "Discovered Jobs", "Application History",
        "Resume Versions", "Interview Tracker", "Analytics", "Notification History",
    }

    # Scheduler XML generation
    sched = SchedulerManager(cfg).configure_schedule(interval_hours=6, generate_only=True)
    assert Path(sched["xml_path"]).exists()
    assert "PT6H" in Path(sched["xml_path"]).read_text(encoding="utf-16")


def test_dashboard_api_endpoint(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from dashboard.local_server import create_app

    client = TestClient(create_app())
    r = client.get("/api/overview")
    assert r.status_code == 200
    body = r.json()
    assert "analytics" in body
    assert "clever_humanizer" in body
    assert body["clever_humanizer"]["status"] == "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE"


def test_full_pipeline_two_incremental_runs(tmp_path: Path) -> None:
    from core.pipeline import JobHunterPipeline

    cfg = _make_config(tmp_path)
    pipe = JobHunterPipeline(
        cfg,
        adapters=[
            _StubAdapter(
                "greenhouse",
                [
                    {
                        "id": "e2e-1",
                        "company": "NeuralWorks",
                        "title": "AI Engineer",
                        "description": "Python PyTorch SQL FastAPI LLM 0-2 years AI SaaS startup",
                        "location": "Remote",
                        "url": "https://boards.greenhouse.io/neuralworks/jobs/e2e-1",
                    }
                ],
            )
        ],
    )
    pipe.profile_mgr.save(_make_profile())

    run1 = pipe.run_full_workflow(skip_browser=True)
    assert run1["jobs_new"] == 1
    assert run1["jobs_eligible"] == 1
    assert run1["resumes_generated"] == 1
    assert run1["apps_prepared"] == 1
    assert run1["clever_status"] == "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE"
    assert Path(run1["tracker_path"]).exists()

    # Second run must be incremental and NOT duplicate or regenerate
    run2 = pipe.run_full_workflow(skip_browser=True)
    assert run2["jobs_new"] == 0
    assert run2["jobs_eligible"] == 0
    assert run2["resumes_generated"] == 0
    assert run2["apps_prepared"] == 0
