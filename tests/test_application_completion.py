from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from application_engine.adapters.ashby_app import _classify_ashby_field
from application_engine.adapters.greenhouse_app import select_autocomplete_option
from application_engine.adapters.lever_app import LeverApplicationAdapter, _classify_lever_field
from application_engine.answer_bank import AnswerBank
from application_engine.batch_review import BatchReviewManager
from application_engine.submission_controller import SubmissionController
from core.config import AppConfig, ensure_directories
from core.statuses import ApplicationStatus, AuthorizationMode
from database.db import Database
from database.models import CandidateProfile, ExperienceItem, ProjectItem
from job_engine.job_normalizer import build_normalized_job
from resume_engine.resume_exporter import export_pdf


def _profile() -> CandidateProfile:
    return CandidateProfile(
        name="SAMPLE CANDIDATE",
        email="joydeep@example.com",
        phone="+1-555-0100",
        location="Bengaluru, India",
        university="SRM IST",
        branch="CSE AI/ML",
        graduation_year="2027",
        cgpa="8.1",
        internships=[
            ExperienceItem(
                company="CodexIntern",
                role="Python & AI/ML Intern",
                start_date="Aug 2025",
                end_date="Sept 2025",
                is_internship=True,
            )
        ],
        projects=[
            ProjectItem(name="AURA OS", description="Autonomous backend", technologies=["Python", "FastAPI"])
        ],
    )


def test_answer_bank_never_invents_sensitive_or_referral_answers(tmp_path: Path) -> None:
    tpl_path = tmp_path / "answer_templates.yaml"
    bank = AnswerBank(tpl_path)
    prof = _profile()

    # Verified profile facts resolve
    g = bank.classify_and_answer("Expected graduation year?", prof)
    assert g["status"] == "ANSWERED_FROM_PROFILE" and g["answer"] == "2027"
    p = bank.classify_and_answer("Describe a past project you built", prof)
    assert p["status"] == "ANSWERED_FROM_PROFILE" and "AURA OS" in p["answer"]

    # Sensitive/personal/referral NEVER auto-invented
    for q in (
        "How did you hear about us?",
        "Are you authorized to work in the United States?",
        "Are you willing to relocate to San Francisco?",
        "Have you ever worked for Figma before?",
        "What is your expected CTC?",
        "Do you identify as Hispanic/Latino?",
    ):
        res = bank.classify_and_answer(q, prof)
        assert res["status"] == "NEEDS_CANDIDATE_INPUT", f"Should not auto-answer: {q}"

    # Candidate-approved template works explicitly
    bank.approve_template("referral_source", r"how did you hear", "Company career page")
    r_ok = bank.classify_and_answer("How did you hear about us?", prof)
    assert r_ok["status"] == "ANSWERED_FROM_APPROVED_TEMPLATE"
    assert r_ok["answer"] == "Company career page"


def test_batch_review_export_import_preserves_gates(tmp_path: Path) -> None:
    ensure_directories(tmp_path)
    db = Database(tmp_path / "database" / "jobs.db")
    job = build_normalized_job(
        source_name="greenhouse", source_job_id="br1", ats_platform="greenhouse",
        company="Figma", title="SWE Intern", description_plain="Python", location="SF",
    ).model_dump()
    db.upsert_job(job)
    app = db.get_or_create_application(job["job_id"])
    db.update_application_status(
        app["application_id"], ApplicationStatus.AWAITING_USER_INPUT.value,
        extra_fields={"humanization_status": "WAITING_FOR_CLEVER"},
    )
    mf = tmp_path / "output" / "confirmations" / f"greenhouse_Figma_{app['application_id']}_review.json"
    mf.write_text(json.dumps({
        "platform": "greenhouse",
        "blockers_detected": ["recaptcha"],
        "paused_fields": [{"label": "How did you connect with us?*", "reason": "referral_source"}],
    }), encoding="utf-8")

    mgr = BatchReviewManager(db, tmp_path / "output" / "confirmations", tmp_path / "answer_templates.yaml")
    exp_p, count = mgr.export_review_bundle(tmp_path / "review.json")
    assert count == 1

    data = json.loads(exp_p.read_text(encoding="utf-8"))
    data["applications"][0]["unresolved_questions"][0]["candidate_answer"] = "Company career page"
    data["applications"][0]["unresolved_questions"][0]["save_as_template_key"] = "figma_ref"
    exp_p.write_text(json.dumps(data), encoding="utf-8")

    stats = mgr.import_review_bundle(exp_p)
    assert stats["answers_saved"] == 1 and stats["templates_approved"] == 1
    # Must remain AWAITING_USER_INPUT (never bypass Clever/CAPTCHA gates!)
    assert db.get_application(app["application_id"])["status"] == ApplicationStatus.AWAITING_USER_INPUT.value


def test_greenhouse_react_select_autocomplete_clicks_visible_option() -> None:
    html = """<!doctype html>
    <html><body>
      <label for="loc">Location (City)*</label>
      <input id="loc" role="combobox" type="text" autocomplete="off" />
      <ul id="menu" style="display:none">
        <li role="option" class="select__option" onclick="document.getElementById('loc').value='Bengaluru, India';document.getElementById('menu').style.display='none';">Bengaluru, India</li>
        <li role="option" class="select__option" onclick="document.getElementById('loc').value='Kolkata, West Bengal, India';">Kolkata, West Bengal, India</li>
      </ul>
      <script>
        document.getElementById('loc').addEventListener('input', () => {
          document.getElementById('menu').style.display = 'block';
        });
      </script>
    </body></html>"""

    class _H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _H)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
            selected = select_autocomplete_option(page, page.locator("#loc"), "Bengaluru, India")
            assert selected == "Bengaluru, India"
            assert page.locator("#loc").input_value() == "Bengaluru, India"
            browser.close()
    finally:
        server.shutdown()


def test_lever_skips_completed_past_internship_for_current_company(tmp_path: Path) -> None:
    html = """<!doctype html>
    <html><head><title>TestCo - SWE</title></head><body>
      <div class="posting-headline"><h2>Software Engineer</h2></div>
      <form>
        <div class="application-question"><label>Full name *</label><input name="name" type="text" required /></div>
        <div class="application-question"><label>Current company</label><input name="org" type="text" /></div>
      </form>
    </body></html>"""

    class _H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _H)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        adapter = LeverApplicationAdapter()
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
            res = adapter.fill_application(
                page=page,
                profile=_profile(),  # CodexIntern ended Sept 2025!
                resume_pdf_path=None,
                cover_letter_path=None,
                cover_letter_text="",
                job_title_expected="Software Engineer",
                company_expected="TestCo",
                out_dir=tmp_path,
                app_tag="t1",
                fill_only=True,
            )
            assert any(f["field"] == "name" for f in res["filled_fields"])
            assert not any(f["field"] == "current_company" for f in res["filled_fields"])
            assert res["submitted"] is False
            browser.close()
    finally:
        server.shutdown()


def test_ashby_and_lever_classifiers() -> None:
    assert _classify_lever_field("Expected CTC", "cards[1]", "text")["sensitive"] == "salary_commitment"
    assert _classify_ashby_field("Are you authorized to work in the US?", "q1", "text")["sensitive"] == "work_authorization_question"
    assert _classify_ashby_field("LinkedIn URL", "linkedin", "url")["canonical"] == "linkedin_url"
    assert _classify_ashby_field("School", "school", "text")["canonical"] == "university"
    assert _classify_ashby_field("Graduation Date", "grad", "text")["canonical"] == "graduation_year"


def test_submission_controller_blocks_mode2_when_humanization_unresolved(tmp_path: Path) -> None:
    html = """<!doctype html><html><body><form>
      <label for="email">Email *</label><input id="email" type="email" required />
      <button type="submit">Submit</button>
    </form></body></html>"""

    class _H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _H)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/apply"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        ensure_directories(tmp_path)
        cfg = AppConfig(
            root=tmp_path,
            application_policy={
                "mode": AuthorizationMode.MODE_2_BATCH_APPROVAL.value,
                "autonomous_criteria": {
                    "require_content_validated": True,
                    "require_clever_humanized": True,
                    "headless": True,
                    "capture_screenshots": False,
                },
            },
        )
        db = Database(cfg.db_path)
        pdf = export_pdf({"name": "Joydeep", "email": "j@e.com"}, tmp_path / "r.pdf")
        job = build_normalized_job(
            source_name="manual_import", source_job_id="g1", ats_platform="local_test_form",
            company="GateCo", title="SWE", description_plain="Python", location="Remote",
            original_url=url, application_url=url,
        ).model_dump()
        db.upsert_job(job)
        app = db.get_or_create_application(job["job_id"], authorization_mode=AuthorizationMode.MODE_2_BATCH_APPROVAL.value)
        db.update_application_status(
            app["application_id"], ApplicationStatus.READY_FOR_SUBMISSION.value,
            extra_fields={"humanization_status": "WAITING_FOR_CLEVER", "content_validated": 0},
        )
        row = dict(db.get_application(app["application_id"]))
        row.update({"company": "GateCo", "application_url": url, "original_url": url, "resume_pdf_path": str(pdf)})

        res = SubmissionController(db, cfg).process_application(app_row=row, profile=_profile(), batch_approved=True)
        assert res["status"] == "AWAITING_USER_INPUT"
        assert "blocked_by_gates" in res
        assert any("humanization_unresolved" in r for r in res["blocked_by_gates"])
    finally:
        server.shutdown()
