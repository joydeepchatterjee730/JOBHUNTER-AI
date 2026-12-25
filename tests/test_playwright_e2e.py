from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from application_engine.submission_controller import SubmissionController
from core.config import AppConfig, ensure_directories
from core.statuses import ApplicationStatus, AuthorizationMode
from database.db import Database
from database.models import CandidateProfile
from job_engine.job_normalizer import build_normalized_job
from resume_engine.resume_exporter import export_pdf


def _start_test_form_server(include_captcha: bool = False):
    captcha_block = '<div class="g-recaptcha">reCAPTCHA challenge</div>' if include_captcha else ""
    form_html = f"""<!doctype html>
<html><body>
  <h1>Apply — Safe Local Test Form</h1>
  {captcha_block}
  <form method="POST" action="/submit">
    <label for="full_name">Full Name *</label>
    <input id="full_name" name="full_name" type="text" required /><br/>
    <label for="email">Email *</label>
    <input id="email" name="email" type="email" required /><br/>
    <label for="phone">Phone *</label>
    <input id="phone" name="phone" type="text" required /><br/>
    <label for="linkedin">LinkedIn</label>
    <input id="linkedin" name="linkedin" type="text" /><br/>
    <label for="resume">Resume *</label>
    <input id="resume" name="resume" type="file" required /><br/>
    <button type="submit">Submit Application</button>
  </form>
</body></html>"""

    confirm_html = """<!doctype html>
<html><body>
  <h1>Thank you for applying!</h1>
  <p>Your application has been submitted. Confirmation Number: CONF-SAFE-98765</p>
</body></html>"""

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(form_html.encode("utf-8"))

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(confirm_html.encode("utf-8"))

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/apply"


def _setup_case(tmp_path: Path, url: str, mode: str, hum_status: str = "HUMANIZED"):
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
                "allowed_ats_platforms": ["local_test_form"],
                "headless": True,
                "capture_screenshots": True,
            },
        },
    )
    db = Database(cfg.db_path)
    prof = CandidateProfile(
        name="Aarav Sharma",
        email="aarav@example.com",
        phone="+91-9876543210",
        linkedin_url="https://linkedin.com/in/aarav",
    )
    pdf = export_pdf({"name": prof.name, "email": prof.email, "skills": ["Python"]}, tmp_path / "resume.pdf")
    job = build_normalized_job(
        source_name="manual_import", source_job_id="local1", ats_platform="local_test_form",
        company="SafeTestCo", title="AI Engineer", description_plain="Python",
        location="Remote", original_url=url, application_url=url,
    ).model_dump()
    db.upsert_job(job)
    app = db.get_or_create_application(job["job_id"], authorization_mode=mode)
    db.update_application_status(
        app["application_id"], ApplicationStatus.CONTENT_VALIDATED.value,
        extra_fields={"humanization_status": hum_status, "content_validated": 1},
    )
    row = dict(db.get_application(app["application_id"]))
    row.update({
        "company": "SafeTestCo", "application_url": url, "original_url": url,
        "overall_score": 88.0, "eligible": 1, "resume_pdf_path": str(pdf), "cover_letter_path": None,
    })
    return cfg, db, prof, row


def test_playwright_mode1_mode3_and_captcha_pause(tmp_path: Path) -> None:
    server, url = _start_test_form_server(include_captcha=False)
    try:
        # Mode 1: fills & uploads, stops before submit
        cfg1, db1, prof1, row1 = _setup_case(tmp_path / "m1", url, AuthorizationMode.MODE_1_PREPARE_ONLY.value)
        res1 = SubmissionController(db1, cfg1).process_application(app_row=row1, profile=prof1)
        assert res1["status"] == "PREPARED"
        assert "email" in res1["filled"] and "name" in res1["filled"]
        assert any("resume_file" in u for u in res1["uploaded"])

        # Mode 3: auto-submits local safe test form and verifies confirmation reference
        cfg3, db3, prof3, row3 = _setup_case(tmp_path / "m3", url, AuthorizationMode.MODE_3_AUTONOMOUS_AUTHORIZED.value)
        res3 = SubmissionController(db3, cfg3).process_application(app_row=row3, profile=prof3)
        assert res3["status"] == "APPLIED"
        assert res3["verified"] is True
        assert res3["confirmation_reference"] == "CONF-SAFE-98765"
        assert db3.get_application(row3["application_id"])["submission_verified"] == 1
        assert Path(res3["screenshot"]).exists()

        # Mode 3 duplicate guard: never re-submits APPLIED
        row3_refreshed = dict(row3)
        row3_refreshed.update(db3.get_application(row3["application_id"]))
        res3_dup = SubmissionController(db3, cfg3).process_application(app_row=row3_refreshed, profile=prof3)
        assert res3_dup["status"] == "SKIPPED_ALREADY_APPLIED"
    finally:
        server.shutdown()

    # CAPTCHA pause guard
    cap_server, cap_url = _start_test_form_server(include_captcha=True)
    try:
        cfgc, dbc, profc, rowc = _setup_case(tmp_path / "cap", cap_url, AuthorizationMode.MODE_3_AUTONOMOUS_AUTHORIZED.value)
        resc = SubmissionController(dbc, cfgc).process_application(app_row=rowc, profile=profc)
        assert resc["status"] == "AWAITING_USER_INPUT"
        assert "captcha" in resc["blockers"]
    finally:
        cap_server.shutdown()
