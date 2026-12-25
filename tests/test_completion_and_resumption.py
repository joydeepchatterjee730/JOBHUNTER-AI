from __future__ import annotations

import asyncio
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from application_engine.adapters.email_app import EmailApplicationAdapter, extract_apply_email
from application_engine.adapters.greenhouse_app import GreenhouseApplicationAdapter
from application_engine.adapters.lever_app import LeverApplicationAdapter
from application_engine.autocomplete import select_autocomplete_option
from application_engine.browser_session import BrowserSessionManager
from application_engine.completion_queue import CompletionQueueManager
from core.config import load_config
from core.statuses import ApplicationStatus
from database.db import Database
from database.models import CandidateProfile
from job_engine.eligibility import evaluate_eligibility_detailed
from job_engine.job_normalizer import build_normalized_job
from resume_engine.resume_exporter import export_pdf


def _profile() -> CandidateProfile:
    return CandidateProfile(
        name="SAMPLE CANDIDATE",
        email="joydeep@example.com",
        phone="+1-555-0100",
        location="Bengaluru, India",
        linkedin_url="https://linkedin.com/in/sample-candidate-profile",
        github_url="https://github.com/sample-candidate",
        graduation_year="2027",
    )


def _start_minimal_smtp_sink():
    """Minimal safe localhost SMTP test sink (RFC 5321 subset) capturing received email in memory."""
    received: list[str] = []
    srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv_sock.bind(("127.0.0.1", 0))
    srv_sock.listen(5)
    port = srv_sock.getsockname()[1]
    stop_event = threading.Event()

    def _serve() -> None:
        srv_sock.settimeout(0.5)
        while not stop_event.is_set():
            try:
                conn, _ = srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.sendall(b"220 localhost TestSMTP ready\r\n")
                in_data = False
                data_buf: list[bytes] = []
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    if in_data:
                        data_buf.append(chunk)
                        if b"\r\n.\r\n" in b"".join(data_buf):
                            received.append(b"".join(data_buf).decode("utf-8", errors="ignore"))
                            in_data = False
                            data_buf.clear()
                            conn.sendall(b"250 OK queued\r\n")
                        continue
                    cmd = chunk.decode("utf-8", errors="ignore").strip().upper()
                    if cmd.startswith(("EHLO", "HELO")):
                        conn.sendall(b"250 localhost\r\n")
                    elif cmd.startswith(("MAIL FROM", "RCPT TO")):
                        conn.sendall(b"250 OK\r\n")
                    elif cmd.startswith("DATA"):
                        in_data = True
                        conn.sendall(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                    elif cmd.startswith("QUIT"):
                        conn.sendall(b"221 Bye\r\n")
                        break
                    else:
                        conn.sendall(b"250 OK\r\n")
        srv_sock.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    return stop_event, t, port, received


def test_completion_queue_persistence_dedup_and_recovery(tmp_path: Path) -> None:
    db = Database(tmp_path / "jobs.db")
    q = CompletionQueueManager(db)

    j1 = build_normalized_job(
        source_name="greenhouse", source_job_id="q1", ats_platform="greenhouse",
        company="Alpha", title="AI Intern", description_plain="Python", location="Remote",
    ).model_dump()
    j2 = build_normalized_job(
        source_name="lever", source_job_id="q2", ats_platform="lever",
        company="Beta", title="SWE", description_plain="Python", location="Bengaluru",
    ).model_dump()
    db.upsert_job(j1)
    db.upsert_job(j2)
    a1 = db.get_or_create_application(j1["job_id"])
    a2 = db.get_or_create_application(j2["job_id"])

    e1 = q.enqueue(application_id=a1["application_id"], job_id=j1["job_id"], stage="NEEDS_ANSWERS")
    e1_dup = q.enqueue(application_id=a1["application_id"], job_id=j1["job_id"], stage="WAITING_FOR_CLEVER")
    assert e1["enqueued"] is True and e1["deduplicated"] is False
    assert e1_dup["deduplicated"] is True and e1_dup["task_id"] == e1["task_id"]

    # Simulate crash while IN_PROGRESS -> recover_interrupted resets to PENDING
    q.update_task(e1["task_id"], status="IN_PROGRESS", stage="BROWSER_OPEN")
    assert q.recover_interrupted() >= 1
    assert any(t["task_id"] == e1["task_id"] and t["status"] == "PENDING" for t in q.list_queue())

    # Verified APPLIED applications must NEVER be re-enqueued
    db.update_application_status(
        a2["application_id"], ApplicationStatus.APPLIED.value,
        extra_fields={"submission_verified": 1, "confirmation_reference": "REF-1"},
    )
    blocked = q.enqueue(application_id=a2["application_id"], job_id=j2["job_id"], stage="READY_FOR_BROWSER")
    assert blocked["enqueued"] is False and blocked["reason"] == "ALREADY_APPLIED_VERIFIED"


def test_captcha_pause_and_resume_preserves_filled_fields(tmp_path: Path) -> None:
    html = """<!doctype html><html><body>
      <label for="email">Email</label><input id="email" type="email" />
      <div id="cap" class="g-recaptcha">Solve CAPTCHA here</div>
      <script>
        function clearCaptchaForHumanTest() {
          const c = document.getElementById('cap');
          if (c) c.remove();
        }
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
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        sess = BrowserSessionManager(tmp_path / "checkpoints")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
            page.locator("#email").fill("joydeep@example.com")

            # First try: human says not solved yet -> stays paused cleanly
            still = sess.pause_and_resume_after_manual_verification(
                page=page,
                application_id="app_cap1",
                platform="greenhouse",
                filled_fields=[{"field": "email", "value": "joydeep@example.com"}],
                uploaded_documents=[],
                blockers=["captcha"],
                wait_for_human_fn=lambda info: False,
            )
            assert still["resumed"] is False and still["status"] == "AWAITING_USER_INPUT"
            assert Path(still["checkpoint_path"]).exists()

            # Second try: human manually removes CAPTCHA on the SAME open page -> resumes with field intact!
            def _human_solved(info):
                page.evaluate("clearCaptchaForHumanTest()")
                return True

            resumed = sess.pause_and_resume_after_manual_verification(
                page=page,
                application_id="app_cap1",
                platform="greenhouse",
                filled_fields=[{"field": "email", "value": "joydeep@example.com"}],
                uploaded_documents=[],
                blockers=["captcha"],
                wait_for_human_fn=_human_solved,
            )
            assert resumed["resumed"] is True and resumed["status"] == "RESUMED"
            assert page.locator("#email").input_value() == "joydeep@example.com"
            browser.close()
    finally:
        server.shutdown()


def test_email_application_adapter_safe_local_smtp_and_gate(tmp_path: Path) -> None:
    desc = "Taskdesk | Student SWE | Apply: hiring@taskdesk.dev with your CV."
    assert extract_apply_email(desc) == "hiring@taskdesk.dev"

    pdf = export_pdf({"name": "SAMPLE CANDIDATE", "email": "joydeep@example.com"}, tmp_path / "cv.pdf")
    adapter = EmailApplicationAdapter(tmp_path / "email_drafts")
    draft = adapter.prepare_draft(
        application_id="app_email_test",
        recipient_email="safe-test-recipient@localhost.test",
        profile=_profile(),
        company="SafeTestCo",
        job_title="Student Software Engineer",
        body_text="Hello, applying for the Student Software Engineer role.",
        resume_pdf_path=str(pdf),
    )
    assert Path(draft["eml_path"]).exists()
    assert draft["attached_resume"] is not None

    # Gate blocks real (non-local-sink) send when humanization unresolved or unauthorized
    blocked = adapter.send_draft(
        draft=draft, smtp_host="smtp.example.com", smtp_port=587,
        explicit_send_authorized=False, humanization_status="WAITING_FOR_CLEVER", content_validated=False,
    )
    assert blocked["sent"] is False and blocked["status"] == "AWAITING_USER_INPUT"

    # Safe local SMTP sink test verifies real SMTP protocol + attachment + Message-ID receipt
    stop_ev, thr, port, received = _start_minimal_smtp_sink()
    try:
        res = adapter.send_draft(
            draft=draft, smtp_host="127.0.0.1", smtp_port=port,
            use_tls=False, allow_local_test_sink=True,
        )
        assert res["sent"] is True
        assert res["status"] == "TEST_EMAIL_SENT_VERIFIED"
        assert res["confirmation_reference"] == draft["message_id"]
        assert len(received) == 1 and "cv.pdf" in received[0]
    finally:
        stop_ev.set()
        thr.join(timeout=2.0)


def test_react_select_single_value_chip_verification() -> None:
    """Verify React-Select option selection succeeds even when <input> clears and renders single-value chip."""
    html = """<!doctype html><html><body>
      <div class="select__control">
        <div class="select__single-value" id="sv"></div>
        <input id="rs" role="combobox" type="text" />
      </div>
      <div id="menu" style="display:none">
        <div role="option" class="select__option" onclick="document.getElementById('rs').value='';document.getElementById('sv').innerText='Bengaluru, India';document.getElementById('menu').style.display='none';">Bengaluru, India</div>
      </div>
      <script>
        document.getElementById('rs').addEventListener('input', () => {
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
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/", wait_until="domcontentloaded")
            res = select_autocomplete_option(page, page.locator("#rs"), "Bengaluru, India")
            assert res["selected"] is True and res["value"] == "Bengaluru, India"
            browser.close()
    finally:
        server.shutdown()


def test_experience_warning_for_internship_only_candidate() -> None:
    cfg = load_config()
    prof = _profile()  # internships only, no full-time employment
    job = {
        "title": "fraud analytics engineer",
        "description": "1-2 years experience in analytics",
        "experience_requirement": "1-2 years",
        "min_years_exp": 1.0,
        "location": "Bengaluru, India",
        "work_mode": "Onsite",
        "employment_type": "Full-time",
    }
    res = evaluate_eligibility_detailed(job, prof, cfg.job_roles)
    assert res["eligible"] is True
    assert res["dimensions"]["experience"] == "NEEDS_VERIFICATION"
    assert res["actionability"] == "NEEDS_VERIFICATION"
