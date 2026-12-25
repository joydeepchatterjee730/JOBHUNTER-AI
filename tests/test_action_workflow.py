from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.action_workflow import ActionWorkflowManager, _sha256
from application_engine.notifications import CandidateNotifier
from dashboard.local_server import create_app
from database.db import Database


def _seed_app(db: Database, jid: str = "j_act1", company: str = "AcmeAI", title: str = "SWE Intern", status: str = "AWAITING_USER_INPUT") -> str:
    db.upsert_job({
        "job_id": jid, "source_name": "lever", "source_job_id": jid,
        "ats_platform": "lever", "company": company, "title": title,
        "description": "Python FastAPI", "location": "Bengaluru, India",
        "work_mode": "Onsite", "employment_type": "Internship",
        "original_url": f"https://jobs.lever.co/acme/{jid}",
        "application_url": f"https://jobs.lever.co/acme/{jid}/apply",
        "dedup_key": f"dk_{jid}", "content_hash": f"ch_{jid}",
    })
    return db.get_or_create_application(jid, initial_status=status)["application_id"]


def test_action_email_format_dedup_hashed_tokens_and_retry(tmp_path: Path):
    db = Database(tmp_path / "aw.db")
    aid = _seed_app(db)
    gmail = MagicMock()
    gmail.send_mime_message.side_effect = [
        {"sent": False, "error": "Temporary 503"},
        {"sent": True, "gmail_message_id": "g_act_1"},
    ]
    awm = ActionWorkflowManager(db, gmail, "candidate@example.com")

    # Dry run must perform ZERO DB mutations
    dr = awm.create_and_send_action_email(
        application_id=aid, company="AcmeAI", job_title="SWE Intern",
        app_status="AWAITING_USER_INPUT", action_type="CAPTCHA_REQUIRED",
        reason="hCaptcha detected on Lever form",
        application_url=f"https://jobs.lever.co/acme/j_act1/apply",
        dry_run=True,
    )
    assert dr["status"] == "DRY_RUN_ACTION_READY"
    assert awm.list_interventions() == []

    # First live attempt fails -> queued for retry
    r1 = awm.create_and_send_action_email(
        application_id=aid, company="AcmeAI", job_title="SWE Intern",
        app_status="AWAITING_USER_INPUT", action_type="CAPTCHA_REQUIRED",
        reason="hCaptcha detected on Lever form",
        application_url="https://jobs.lever.co/acme/j_act1/apply",
        deadline="2027-01-10",
    )
    assert r1["sent"] is False
    assert r1["status"] == "NOTIFY_FAILED_QUEUED_FOR_RETRY"
    assert "[JOBHUNTER ACTION REQUIRED] AcmeAI – SWE Intern – Complete CAPTCHA" == r1["subject"]

    # Ensure raw tokens are NOT stored in SQLite (only SHA-256 hashes!)
    sent_mime = gmail.send_mime_message.call_args[0][0]
    body_txt = sent_mime.get_content()
    assert "https://jobs.lever.co/acme/j_act1/apply" in body_txt
    assert "Verified Deadline: 2027-01-10" in body_txt
    m = re.search(r"/action/recheck\?token=([A-Za-z0-9_\-]+)", body_txt)
    assert m is not None
    raw_tok = m.group(1)
    with db.transaction() as conn:
        hashes = [r[0] for r in conn.execute("SELECT token_hash FROM action_tokens").fetchall()]
    assert raw_tok not in hashes
    assert _sha256(raw_tok) in hashes

    # Retry succeeds via existing CandidateNotifier retry queue
    retried = CandidateNotifier(db, gmail, "candidate@example.com").retry_pending_notifications()
    assert retried[0]["sent"] is True
    assert retried[0]["gmail_message_id"] == "g_act_1"

    # Duplicate checkpoint email is skipped
    awm.set_state(r1["intervention_id"], "USER_ACTION_PENDING", gmail_message_id="g_act_1")
    dup = awm.create_and_send_action_email(
        application_id=aid, company="AcmeAI", job_title="SWE Intern",
        app_status="AWAITING_USER_INPUT", action_type="CAPTCHA_REQUIRED",
        reason="hCaptcha detected", application_url="https://jobs.lever.co/acme/j_act1/apply",
    )
    assert dup["sent"] is False
    assert dup["status"] == "DUPLICATE_INTERVENTION_SKIPPED"


def test_tokens_expiry_replay_csrf_and_honest_recheck_lifecycle(tmp_path: Path):
    db = Database(tmp_path / "lc.db")
    aid = _seed_app(db)
    awm = ActionWorkflowManager(db)
    intv = awm.upsert_intervention(
        application_id=aid, checkpoint_key=f"{aid}:CAPTCHA_REQUIRED",
        action_type="CAPTCHA_REQUIRED", reason="hCaptcha required",
        application_url="https://jobs.lever.co/acme/j_act1/apply",
    )
    iid = intv["intervention_id"]

    # 1. Expired token rejected
    raw_exp, csrf_exp, _ = awm.issue_action_token(intervention_id=iid, application_id=aid, action_type="recheck", ttl_hours=1)
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(microsecond=0).isoformat()
    with db.transaction() as conn:
        conn.execute("UPDATE action_tokens SET expires_at = ? WHERE token_hash = ?", (past, _sha256(raw_exp)))
    assert awm.inspect_token_readonly(raw_exp)["error"] == "TOKEN_EXPIRED"
    assert awm.handle_recheck(raw_exp, csrf_exp)["error"] == "TOKEN_EXPIRED"

    # 2. Invalid CSRF rejected without consuming token
    raw_ok, csrf_ok, _ = awm.issue_action_token(intervention_id=iid, application_id=aid, action_type="recheck", ttl_hours=24)
    assert awm.handle_recheck(raw_ok, "wrong-csrf")["error"] == "INVALID_CSRF"
    assert awm.inspect_token_readonly(raw_ok)["ok"] is True

    # 3. False completion claim does NOT advance application!
    res_false = awm.handle_recheck(raw_ok, csrf_ok)
    assert res_false["ok"] is True
    assert res_false["state"] == "STILL_BLOCKED"
    assert res_false["resumed"] is False

    # 4. Replay of consumed token rejected!
    assert awm.handle_recheck(raw_ok, csrf_ok)["error"] == "TOKEN_ALREADY_USED"

    # 5. Verified completion advances cleanly to AUTHORIZED_RESUMPTION (never marks APPLIED!)
    raw_v, csrf_v, _ = awm.issue_action_token(intervention_id=iid, application_id=aid, action_type="recheck", ttl_hours=24)
    res_ok = awm.handle_recheck(raw_v, csrf_v, verifier_fn=lambda app: {"verified": True, "outcome": "VERIFIED", "detail": "Playwright verified CAPTCHA cleared."})
    assert res_ok["ok"] is True
    assert res_ok["state"] == "AUTHORIZED_RESUMPTION"
    assert res_ok["resumed"] is True
    assert db.get_application(aid)["status"] != "APPLIED"

    # 6. Closed listing transitions honestly to LISTING_UNAVAILABLE
    raw_cl, csrf_cl, _ = awm.issue_action_token(intervention_id=iid, application_id=aid, action_type="recheck", ttl_hours=24)
    with db.transaction() as conn:
        conn.execute("UPDATE discovered_jobs SET listing_status = 'CLOSED' WHERE job_id = 'j_act1'")
    res_cl = awm.handle_recheck(raw_cl, csrf_cl)
    assert res_cl["state"] == "LISTING_UNAVAILABLE"
    assert res_cl["resumed"] is False


def test_content_approval_and_info_save_preserve_gates(tmp_path: Path):
    db = Database(tmp_path / "cnt.db")
    aid = _seed_app(db, company="Atlan", title="AI Native Builder")
    awm = ActionWorkflowManager(db)
    intv = awm.upsert_intervention(
        application_id=aid, checkpoint_key=f"{aid}:PERSONAL_ESSAY_REQUIRED",
        action_type="PERSONAL_ESSAY_REQUIRED", reason="Essay review required",
        application_url="https://jobs.ashbyhq.com/atlan/123",
        content_preview="I built AURA OS with FastAPI and LiteLLM.",
    )
    raw_c, csrf_c, _ = awm.issue_action_token(intervention_id=intv["intervention_id"], application_id=aid, action_type="review_content")
    app_res = awm.approve_content_only(raw_c, csrf_c, notes="Looks accurate.")
    assert app_res["ok"] is True
    assert app_res["legal_declarations_approved"] is False
    assert app_res["submitted"] is False

    # Save verified answer without submitting
    raw_i, csrf_i, _ = awm.issue_action_token(intervention_id=intv["intervention_id"], application_id=aid, action_type="complete_info")
    assert awm.save_candidate_info(raw_i, csrf_i, answers={"": "  "})["error"] == "NO_ANSWERS_SUPPLIED"
    save_res = awm.save_candidate_info(raw_i, csrf_i, answers={"notice_period": "Immediate"})
    assert save_res["ok"] is True
    assert save_res["submitted"] is False
    assert "Immediate" in db.get_application(aid)["answers_json"]


def test_dashboard_get_action_is_strictly_readonly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Point dashboard at an isolated temp database so real jobs.db is untouched
    db_path = tmp_path / "database" / "jobs.db"
    db = Database(db_path)
    aid = _seed_app(db)
    awm = ActionWorkflowManager(db)
    intv = awm.upsert_intervention(
        application_id=aid, checkpoint_key=f"{aid}:CAPTCHA_REQUIRED",
        action_type="CAPTCHA_REQUIRED", reason="hCaptcha",
        application_url="https://jobs.lever.co/acme/j_act1/apply",
    )
    raw_t, _, _ = awm.issue_action_token(intervention_id=intv["intervention_id"], application_id=aid, action_type="recheck")

    import dashboard.local_server as srv
    monkeypatch.setattr(srv, "ROOT", tmp_path)
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    client = TestClient(create_app())

    # Multiple GET requests (simulating email link scanners & previews) must NOT consume token or change state!
    r1 = client.get(f"/action/recheck?token={raw_t}")
    r2 = client.get(f"/action/recheck?token={raw_t}")
    assert r1.status_code == 200 and r2.status_code == 200
    assert "Confirm Completion &amp; Recheck" in r2.text
    assert awm.inspect_token_readonly(raw_t)["ok"] is True
    assert awm.list_interventions()[0]["state"] == "BLOCKED_ON_HUMAN_ACTION"

    # Extract rotated CSRF from HTML and POST -> consumes single-use token
    cm = re.search(r"name='csrf' value='([^']+)'", r2.text)
    assert cm is not None
    p = client.post("/action/recheck", data={"token": raw_t, "csrf": cm.group(1)})
    assert p.status_code == 200
    assert "STILL_BLOCKED" in p.text
    assert awm.inspect_token_readonly(raw_t)["error"] == "TOKEN_ALREADY_USED"

    # GET after consumption fails honestly
    r3 = client.get(f"/action/recheck?token={raw_t}")
    assert r3.status_code == 400
    assert "already used" in r3.text.lower()
