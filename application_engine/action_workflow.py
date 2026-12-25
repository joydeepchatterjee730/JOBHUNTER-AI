from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from application_engine.checkpoints import HumanCheckpointManager
from application_engine.notifications import CandidateNotifier
from core.utils import utc_now_iso
from database.db import Database

INTERVENTION_STATES = (
    "BLOCKED_ON_HUMAN_ACTION",
    "NOTIFICATION_CREATED",
    "EMAIL_SENT",
    "USER_ACTION_PENDING",
    "USER_COMPLETION_REPORTED",
    "APPLICATION_RECHECK",
    "VALIDATION",
    "AUTHORIZED_RESUMPTION",
    "STILL_BLOCKED",
    "LISTING_UNAVAILABLE",
)

ACTION_TYPE_LABELS = {
    "CAPTCHA_REQUIRED": "Complete CAPTCHA",
    "MFA_REQUIRED": "Complete MFA / Verification",
    "LOGIN_REQUIRED": "Sign In to Portal",
    "WORK_AUTHORIZATION_REQUIRED": "Confirm Work Authorization",
    "SPONSORSHIP_REQUIRED": "Confirm Sponsorship Requirement",
    "EXPERIENCE_MISMATCH": "Review Experience Requirement",
    "LEGAL_CONSENT_REQUIRED": "Review Legal Consent / Privacy",
    "NDA_ACKNOWLEDGMENT": "Review & Acknowledge NDA",
    "MANDATORY_PERSONAL_ANSWER": "Complete Candidate Information",
    "PERSONAL_ESSAY_REQUIRED": "Review & Approve Application Essay",
    "AVAILABILITY_CONFIRMATION_REQUIRED": "Confirm Joining / Shift Availability",
    "ASSESSMENT_REQUIRES_CANDIDATE": "Complete Online Assessment",
    "INTERVIEW_REQUIRES_CANDIDATE": "Complete Interview Step",
    "OTHER_HUMAN_INPUT": "Review Required Action",
}


def _sha256(raw: str) -> str:
    return hashlib.sha256((raw or "").encode("utf-8")).hexdigest()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _build_steps_text(action_type: str, has_url: bool) -> str:
    if action_type == "CAPTCHA_REQUIRED":
        return (
            "1. Open the official application page using the link above.\n"
            "2. Complete the CAPTCHA / reCAPTCHA / hCaptcha manually in your browser.\n"
            "3. Complete any remaining required candidate fields if shown.\n"
            "4. Return to this email and click the Recheck link (requires confirmation button click)."
        )
    if action_type in {"MFA_REQUIRED", "LOGIN_REQUIRED"}:
        return (
            "1. Open the official portal link above.\n"
            "2. Sign in or complete MFA manually (never send passwords or MFA codes by email).\n"
            "3. Return to this email and click the Recheck link so JOBHUNTER AI can verify access."
        )
    if action_type in {"LEGAL_CONSENT_REQUIRED", "NDA_ACKNOWLEDGMENT"}:
        return (
            "1. Open the official application page and read the legal/privacy/NDA terms yourself.\n"
            "2. Accept or sign them manually ONLY if you agree.\n"
            "3. Return to this email and click the Recheck link."
        )
    if action_type == "PERSONAL_ESSAY_REQUIRED":
        return (
            "1. Open the secure Review Application Content link below to inspect the draft.\n"
            "2. Edit or approve the content (this does NOT auto-approve legal declarations or final submission).\n"
            "3. Complete any remaining portal steps manually, then recheck."
        )
    if has_url:
        return (
            "1. Open the secure Complete Candidate Information link (or the application page directly).\n"
            "2. Supply truthful verified answers for the missing fields.\n"
            "3. Click the Recheck link to verify the checkpoint and resume the authorized next stage."
        )
    return (
        "1. Open the secure action link below to review and provide the missing information.\n"
        "2. Confirm completion so JOBHUNTER AI can recheck the checkpoint."
    )


class ActionWorkflowManager:
    """Secure Gmail-driven human-intervention lifecycle manager.

    Security invariants:
    - Raw opaque tokens are NEVER persisted in SQLite (only SHA-256 hashes).
    - Tokens are short-lived (default 72h), bound to exact application + intervention, and single-use.
    - GET requests are strictly read-only (safe against email link scanners & previews).
    - Consequential actions (recheck, approve content, save info) require POST + CSRF nonce verification.
    - Clicking "completed" NEVER bypasses verification — actual state must pass validation.
    - Preserves MODE_2_BATCH_APPROVAL (never auto-submits or overrides legal declarations).
    """

    def __init__(
        self,
        db: Database,
        gmail_client: Any | None = None,
        recipient_email: str = "",
        dashboard_base_url: str = "http://127.0.0.1:8787",
    ) -> None:
        self.db = db
        self.gmail = gmail_client
        self.recipient_email = recipient_email
        self.dashboard_base_url = dashboard_base_url.rstrip("/")

    def upsert_intervention(
        self,
        *,
        application_id: str,
        checkpoint_key: str,
        action_type: str,
        reason: str,
        application_url: str,
        deadline: str | None = None,
        content_preview: str = "",
        instructions: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        iid = f"int_{uuid.uuid4().hex[:10]}"
        instr = instructions or _build_steps_text(action_type, bool(application_url))
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM human_interventions WHERE checkpoint_key = ?",
                (checkpoint_key,),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE human_interventions
                    SET reason = ?, instructions = ?, application_url = ?, deadline = COALESCE(?, deadline),
                        content_preview = CASE WHEN ? != '' THEN ? ELSE content_preview END,
                        updated_at = ?
                    WHERE checkpoint_key = ?
                    """,
                    (reason, instr, application_url, deadline, content_preview, content_preview, now, checkpoint_key),
                )
                return dict(conn.execute("SELECT * FROM human_interventions WHERE checkpoint_key = ?", (checkpoint_key,)).fetchone())
            conn.execute(
                """
                INSERT INTO human_interventions (
                    intervention_id, application_id, checkpoint_key, action_type, state,
                    reason, instructions, application_url, deadline, content_preview,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'BLOCKED_ON_HUMAN_ACTION', ?, ?, ?, ?, ?, ?, ?)
                """,
                (iid, application_id, checkpoint_key, action_type, reason, instr, application_url, deadline, content_preview, now, now),
            )
            return dict(conn.execute("SELECT * FROM human_interventions WHERE intervention_id = ?", (iid,)).fetchone())

    def set_state(
        self,
        intervention_id: str,
        state: str,
        *,
        gmail_message_id: str | None = None,
        last_recheck_result: str | None = None,
        content_approved_at: str | None = None,
        verified_at: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE human_interventions
                SET state = ?,
                    gmail_message_id = COALESCE(?, gmail_message_id),
                    last_recheck_result = COALESCE(?, last_recheck_result),
                    content_approved_at = COALESCE(?, content_approved_at),
                    verified_at = COALESCE(?, verified_at),
                    updated_at = ?
                WHERE intervention_id = ?
                """,
                (state, gmail_message_id, last_recheck_result, content_approved_at, verified_at, now, intervention_id),
            )

    def issue_action_token(
        self,
        *,
        intervention_id: str,
        application_id: str,
        action_type: str,
        ttl_hours: int = 72,
    ) -> tuple[str, str, dict[str, Any]]:
        """Create opaque single-use token + CSRF nonce; persist ONLY SHA-256 hashes."""
        raw_token = secrets.token_urlsafe(32)
        raw_csrf = secrets.token_urlsafe(24)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()
        exp_iso = (now_dt + timedelta(hours=max(1, int(ttl_hours)))).replace(microsecond=0).isoformat()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO action_tokens (
                    token_hash, intervention_id, application_id, action_type,
                    csrf_token_hash, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (_sha256(raw_token), intervention_id, application_id, action_type, _sha256(raw_csrf), now_iso, exp_iso),
            )
        return raw_token, raw_csrf, {
            "intervention_id": intervention_id,
            "application_id": application_id,
            "action_type": action_type,
            "expires_at": exp_iso,
        }

    def inspect_token_readonly(self, raw_token: str, *, expected_action_type: str | None = None) -> dict[str, Any]:
        """STRICTLY READ-ONLY validation for GET pages (safe against link scanners & email previews)."""
        if not raw_token or len(raw_token) < 16:
            return {"ok": False, "error": "INVALID_TOKEN", "message": "Action link token is missing or malformed."}
        th = _sha256(raw_token)
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT t.*, i.checkpoint_key, i.action_type AS int_action_type, i.state AS int_state,
                       i.reason, i.instructions, i.application_url, i.deadline, i.content_preview,
                       i.last_recheck_result, i.content_approved_at,
                       a.status AS app_status, a.answers_json, j.company, j.title, j.listing_status
                FROM action_tokens t
                JOIN human_interventions i ON i.intervention_id = t.intervention_id
                JOIN applications a ON a.application_id = t.application_id
                JOIN discovered_jobs j ON j.job_id = a.job_id
                WHERE t.token_hash = ?
                """,
                (th,),
            ).fetchone()
        if not row:
            return {"ok": False, "error": "TOKEN_NOT_FOUND", "message": "Action link not recognized."}
        if expected_action_type and row["action_type"] != expected_action_type:
            return {"ok": False, "error": "ACTION_TYPE_MISMATCH", "message": "Action link does not match this endpoint."}
        if row["used_at"]:
            return {"ok": False, "error": "TOKEN_ALREADY_USED", "message": f"This single-use link was already used at {row['used_at']}."}
        exp_dt = _parse_iso(row["expires_at"])
        if exp_dt is None or exp_dt <= datetime.now(timezone.utc):
            return {"ok": False, "error": "TOKEN_EXPIRED", "message": f"This action link expired at {row['expires_at']}."}
        data = dict(row)
        data.pop("token_hash", None)
        data.pop("csrf_token_hash", None)
        return {"ok": True, "token": data}

    def _issue_csrf_for_existing_token(self, raw_token: str) -> str | None:
        """Rotate a fresh CSRF nonce bound to an unconsumed token during GET render."""
        th = _sha256(raw_token)
        new_csrf = secrets.token_urlsafe(24)
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE action_tokens SET csrf_token_hash = ? WHERE token_hash = ? AND used_at IS NULL",
                (_sha256(new_csrf), th),
            )
            return new_csrf if cur.rowcount == 1 else None

    def _consume_token_atomic(self, raw_token: str, csrf_token: str, *, result_label: str) -> dict[str, Any]:
        """Atomically verify expiry, single-use, and CSRF nonce, then mark token consumed."""
        if not raw_token or not csrf_token:
            return {"ok": False, "error": "MISSING_TOKEN_OR_CSRF"}
        th = _sha256(raw_token)
        ch = _sha256(csrf_token)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()
        with self.db.transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM action_tokens WHERE token_hash = ?", (th,)).fetchone()
            if not row:
                return {"ok": False, "error": "TOKEN_NOT_FOUND"}
            if row["used_at"]:
                return {"ok": False, "error": "TOKEN_ALREADY_USED"}
            exp_dt = _parse_iso(row["expires_at"])
            if exp_dt is None or exp_dt <= now_dt:
                return {"ok": False, "error": "TOKEN_EXPIRED"}
            if not hmac.compare_digest(str(row["csrf_token_hash"]), ch):
                return {"ok": False, "error": "INVALID_CSRF"}
            cur = conn.execute(
                "UPDATE action_tokens SET used_at = ?, consumed_result = ? WHERE token_hash = ? AND used_at IS NULL",
                (now_iso, result_label, th),
            )
            if cur.rowcount != 1:
                return {"ok": False, "error": "TOKEN_REPLAY_BLOCKED"}
            return {"ok": True, "row": dict(row)}

    def create_and_send_action_email(
        self,
        *,
        application_id: str,
        company: str,
        job_title: str,
        app_status: str,
        action_type: str,
        reason: str,
        application_url: str,
        deadline: str | None = None,
        content_preview: str = "",
        missing_fields: list[str] | None = None,
        checkpoint_key: str | None = None,
        dry_run: bool = False,
        force: bool = False,
        ttl_hours: int = 72,
    ) -> dict[str, Any]:
        """Create intervention record + hashed single-use links + send actionable Gmail notification."""
        cp_key = checkpoint_key or f"{application_id}:{action_type}"
        action_label = ACTION_TYPE_LABELS.get(action_type, action_type.replace("_", " ").title())
        subject = f"[JOBHUNTER ACTION REQUIRED] {company} – {job_title} – {action_label}"
        url_line = application_url if application_url else "Not available (do not use an invented URL)"
        deadline_line = f"Verified Deadline: {deadline}\n" if deadline else ""
        fields_block = ""
        if missing_fields:
            fields_block = "Missing / Required Fields:\n" + "\n".join(f"  - {f}" for f in missing_fields[:12]) + "\n\n"
        preview_block = ""
        if content_preview:
            preview_block = f"Content / Essay Preview:\n{content_preview[:800]}\n\n"
        steps_txt = _build_steps_text(action_type, bool(application_url))

        if dry_run:
            # Pure dry-run: zero DB mutations and zero real tokens issued
            body = (
                f"Company: {company}\n"
                f"Position: {job_title}\n"
                f"Application ID: {application_id}\n"
                f"Application Status: {app_status}\n"
                f"Action Required: {action_label}\n"
                f"Reason Waiting: {reason}\n"
                f"{deadline_line}\n"
                f"Application Page: {url_line}\n\n"
                f"{fields_block}"
                f"{preview_block}"
                f"What to do:\n"
                f"{steps_txt}\n\n"
                f"Secure Local Action Links (localhost-only, single-use, expire in {ttl_hours}h — never auto-submit on click):\n"
                f"  - Open Application: {url_line}\n"
                f"  - Complete Candidate Information: {self.dashboard_base_url}/action/complete_info?token=<ISSUED_ON_SEND>\n"
                f"  - Review Application Content: {self.dashboard_base_url}/action/review_content?token=<ISSUED_ON_SEND>\n"
                f"  - Confirm Completion & Recheck: {self.dashboard_base_url}/action/recheck?token=<ISSUED_ON_SEND>\n"
                f"  - View Application Details: {self.dashboard_base_url}/action/view_details?token=<ISSUED_ON_SEND>\n\n"
                f"What happens next:\n"
                f"JOBHUNTER AI will genuinely recheck the application when you confirm completion via the Recheck link. "
                f"Clicking the link alone does NOT mark CAPTCHA solved or submit the application. "
                f"Submission remains governed by MODE_2_BATCH_APPROVAL.\n\n"
                f"Security note: Never reply to this email with passwords, MFA codes, or authentication secrets.\n"
            )
            return {
                "sent": False,
                "status": "DRY_RUN_ACTION_READY",
                "checkpoint_key": cp_key,
                "subject": subject,
                "application_url": application_url,
                "body": body,
            }

        intervention = self.upsert_intervention(
            application_id=application_id,
            checkpoint_key=cp_key,
            action_type=action_type,
            reason=reason,
            application_url=application_url,
            deadline=deadline,
            content_preview=content_preview,
        )
        iid = str(intervention["intervention_id"])
        # Duplicate prevention: skip if already EMAIL_SENT / USER_ACTION_PENDING unless forced
        if not force and intervention["state"] in {"EMAIL_SENT", "USER_ACTION_PENDING", "AUTHORIZED_RESUMPTION"}:
            return {
                "sent": False,
                "status": "DUPLICATE_INTERVENTION_SKIPPED",
                "intervention_id": iid,
                "checkpoint_key": cp_key,
                "state": intervention["state"],
            }

        self.set_state(iid, "NOTIFICATION_CREATED")
        # Issue single-use tokens for each action link (raw tokens live ONLY inside the outbound email)
        tok_recheck, _, _ = self.issue_action_token(intervention_id=iid, application_id=application_id, action_type="recheck", ttl_hours=ttl_hours)
        tok_info, _, _ = self.issue_action_token(intervention_id=iid, application_id=application_id, action_type="complete_info", ttl_hours=ttl_hours)
        tok_review, _, _ = self.issue_action_token(intervention_id=iid, application_id=application_id, action_type="review_content", ttl_hours=ttl_hours)
        tok_details, _, _ = self.issue_action_token(intervention_id=iid, application_id=application_id, action_type="view_details", ttl_hours=ttl_hours)

        body = (
            f"Company: {company}\n"
            f"Position: {job_title}\n"
            f"Application ID: {application_id}\n"
            f"Application Status: {app_status}\n"
            f"Action Required: {action_label}\n"
            f"Reason Waiting: {reason}\n"
            f"{deadline_line}\n"
            f"Application Page: {url_line}\n\n"
            f"{fields_block}"
            f"{preview_block}"
            f"What to do:\n"
            f"{intervention['instructions']}\n\n"
            f"Secure Local Action Links (localhost-only, single-use, expire in {ttl_hours}h — never auto-submit on click):\n"
            f"  - Open Application: {url_line}\n"
            f"  - Complete Candidate Information: {self.dashboard_base_url}/action/complete_info?token={tok_info}\n"
            f"  - Review Application Content: {self.dashboard_base_url}/action/review_content?token={tok_review}\n"
            f"  - Confirm Completion & Recheck: {self.dashboard_base_url}/action/recheck?token={tok_recheck}\n"
            f"  - View Application Details: {self.dashboard_base_url}/action/view_details?token={tok_details}\n\n"
            f"What happens next:\n"
            f"JOBHUNTER AI will genuinely recheck the application when you confirm completion via the Recheck link. "
            f"Clicking the link alone does NOT mark CAPTCHA solved or submit the application. "
            f"Submission remains governed by MODE_2_BATCH_APPROVAL.\n\n"
            f"Security note: Never reply to this email with passwords, MFA codes, or authentication secrets.\n"
        )

        notifier = CandidateNotifier(self.db, self.gmail, self.recipient_email)
        nkey = f"action_required:{cp_key}" if not force else f"action_required:{cp_key}:{uuid.uuid4().hex[:6]}"
        res = notifier.send_notification(
            notification_key=nkey,
            application_id=application_id,
            notification_type=f"ACTION_REQUIRED_{action_type}",
            subject=subject,
            body=body,
            company=company,
            job_title=job_title,
            previous_status=app_status,
            new_status="USER_ACTION_PENDING",
            dry_run=False,
        )
        if res.get("sent"):
            self.set_state(iid, "USER_ACTION_PENDING", gmail_message_id=res.get("gmail_message_id"))
        return {**res, "intervention_id": iid, "checkpoint_key": cp_key, "subject": subject}

    def handle_recheck(
        self,
        raw_token: str,
        csrf_token: str,
        *,
        verifier_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Consume single-use recheck token via POST+CSRF, verify ACTUAL state, advance ONLY if verified."""
        consumed = self._consume_token_atomic(raw_token, csrf_token, result_label="RECHECK_SUBMITTED")
        if not consumed.get("ok"):
            return consumed
        trow = consumed["row"]
        iid = str(trow["intervention_id"])
        aid = str(trow["application_id"])

        with self.db.transaction() as conn:
            intervention = dict(conn.execute("SELECT * FROM human_interventions WHERE intervention_id = ?", (iid,)).fetchone())
            app = dict(conn.execute("SELECT a.*, j.company, j.title, j.listing_status, j.application_url FROM applications a JOIN discovered_jobs j ON j.job_id=a.job_id WHERE a.application_id = ?", (aid,)).fetchone())

        # Step 1: USER_COMPLETION_REPORTED -> APPLICATION_RECHECK
        self.set_state(iid, "USER_COMPLETION_REPORTED")
        self.set_state(iid, "APPLICATION_RECHECK")

        # Step 2: Run honest actual verifier (NEVER trust click alone!)
        if verifier_fn is not None:
            v_res = verifier_fn(app)
        else:
            v_res = self._default_recheck_verifier(app, intervention)

        outcome = str(v_res.get("outcome") or "STILL_BLOCKED")
        detail = str(v_res.get("detail") or "")
        if outcome == "LISTING_UNAVAILABLE":
            self.set_state(iid, "LISTING_UNAVAILABLE", last_recheck_result=detail)
            return {"ok": True, "state": "LISTING_UNAVAILABLE", "application_id": aid, "detail": detail, "resumed": False}

        if v_res.get("verified") is True:
            self.set_state(iid, "VALIDATION", last_recheck_result=detail)
            now = utc_now_iso()
            self.set_state(iid, "AUTHORIZED_RESUMPTION", verified_at=now, last_recheck_result=detail)
            # Mode 2 preserved: do NOT auto-submit or mark APPLIED here!
            return {
                "ok": True,
                "state": "AUTHORIZED_RESUMPTION",
                "application_id": aid,
                "detail": detail,
                "resumed": True,
                "submission_note": "Verified ready for next authorized MODE_2_BATCH_APPROVAL stage (not auto-submitted).",
            }

        # Verification failed -> keep paused honestly! Never advance on false completion claim.
        self.set_state(iid, "STILL_BLOCKED", last_recheck_result=detail)
        return {
            "ok": True,
            "state": "STILL_BLOCKED",
            "application_id": aid,
            "detail": detail,
            "resumed": False,
            "next_action_required": v_res.get("next_action_required"),
        }

    def _default_recheck_verifier(self, app: dict[str, Any], intervention: dict[str, Any]) -> dict[str, Any]:
        """Honest default verifier: checks listing status & known blocker evidence; never assumes CAPTCHA solved."""
        if str(app.get("listing_status") or "") in {"CLOSED", "EXPIRED"}:
            return {"verified": False, "outcome": "LISTING_UNAVAILABLE", "detail": f"Listing status is {app.get('listing_status')}."}
        atype = str(intervention.get("action_type") or "")
        if atype == "PERSONAL_ESSAY_REQUIRED":
            if intervention.get("content_approved_at"):
                return {"verified": True, "outcome": "VERIFIED", "detail": f"Essay/content approved at {intervention['content_approved_at']}."}
            return {"verified": False, "outcome": "STILL_BLOCKED", "detail": "Essay/content has not yet been explicitly approved."}
        # Without a live Playwright session verifier confirming CAPTCHA/MFA disappeared, stay honestly STILL_BLOCKED!
        return {
            "verified": False,
            "outcome": "STILL_BLOCKED",
            "detail": (
                f"User reported completion, but {atype} could not be independently verified automatically "
                "from a separate browser session. Checkpoint remains paused safely; complete in the persistent Playwright session or confirm live status."
            ),
            "next_action_required": atype,
        }

    def approve_content_only(self, raw_token: str, csrf_token: str, *, notes: str = "") -> dict[str, Any]:
        """Explicitly approve application essay/content preview ONLY (never legal consent or submission)."""
        consumed = self._consume_token_atomic(raw_token, csrf_token, result_label="CONTENT_APPROVED")
        if not consumed.get("ok"):
            return consumed
        iid = str(consumed["row"]["intervention_id"])
        aid = str(consumed["row"]["application_id"])
        now = utc_now_iso()
        self.set_state(
            iid,
            "VALIDATION",
            content_approved_at=now,
            last_recheck_result=f"Content approved by candidate ({notes[:120] if notes else 'no notes'}). Legal declarations & final submission remain separate.",
        )
        return {
            "ok": True,
            "application_id": aid,
            "intervention_id": iid,
            "content_approved_at": now,
            "legal_declarations_approved": False,
            "submitted": False,
        }

    def save_candidate_info(self, raw_token: str, csrf_token: str, *, answers: dict[str, str]) -> dict[str, Any]:
        """Save explicitly supplied non-empty truthful candidate answers (never fabricates blanks)."""
        cleaned = {str(k).strip(): str(v).strip() for k, v in (answers or {}).items() if str(k).strip() and str(v).strip()}
        if not cleaned:
            return {"ok": False, "error": "NO_ANSWERS_SUPPLIED"}
        consumed = self._consume_token_atomic(raw_token, csrf_token, result_label="INFO_SAVED")
        if not consumed.get("ok"):
            return consumed
        aid = str(consumed["row"]["application_id"])
        iid = str(consumed["row"]["intervention_id"])
        import json as _json

        with self.db.transaction() as conn:
            row = conn.execute("SELECT answers_json FROM applications WHERE application_id = ?", (aid,)).fetchone()
            existing = {}
            if row and row["answers_json"]:
                try:
                    existing = _json.loads(row["answers_json"])
                except Exception:
                    existing = {}
            existing.update(cleaned)
            conn.execute(
                "UPDATE applications SET answers_json = ?, updated_at = ? WHERE application_id = ?",
                (_json.dumps(existing, ensure_ascii=False), utc_now_iso(), aid),
            )
        self.set_state(iid, "USER_COMPLETION_REPORTED", last_recheck_result=f"Saved {len(cleaned)} candidate-supplied answer(s).")
        return {"ok": True, "application_id": aid, "saved_keys": sorted(cleaned.keys()), "submitted": False}

    def send_consolidated_action_digest(
        self,
        items: list[dict[str, Any]],
        *,
        dry_run: bool = False,
        force: bool = False,
        ttl_hours: int = 72,
    ) -> dict[str, Any]:
        """Group multiple simultaneous pending human-intervention checkpoints into ONE email.

        If exactly 1 new item is pending, uses the standard single-application format.
        If 2+ new items are pending, sends one consolidated digest:
          Subject: [JOBHUNTER ACTION REQUIRED] N Applications Awaiting Your Verification
        Each entry retains its own real official URL and single-use SHA-256 hashed action links.
        """
        if not items:
            return {"sent": False, "status": "NO_NEW_INTERVENTIONS", "count": 0}
        if len(items) == 1:
            it = items[0]
            return self.create_and_send_action_email(
                application_id=str(it["application_id"]),
                company=str(it["company"]),
                job_title=str(it["job_title"]),
                app_status=str(it["app_status"]),
                action_type=str(it["action_type"]),
                reason=str(it["reason"]),
                application_url=str(it.get("application_url") or ""),
                deadline=it.get("deadline"),
                content_preview=str(it.get("content_preview") or ""),
                missing_fields=it.get("missing_fields"),
                checkpoint_key=it.get("checkpoint_key"),
                dry_run=dry_run,
                force=force,
                ttl_hours=ttl_hours,
            )

        # Filter out already-sent pending checkpoints unless forced
        pending_entries: list[dict[str, Any]] = []
        skipped_ids: list[str] = []
        for it in items:
            cp_key = str(it.get("checkpoint_key") or f"{it['application_id']}:{it['action_type']}")
            if not dry_run and not force:
                with self.db.transaction() as conn:
                    existing = conn.execute(
                        "SELECT state FROM human_interventions WHERE checkpoint_key = ?", (cp_key,)
                    ).fetchone()
                if existing and existing["state"] in {"EMAIL_SENT", "USER_ACTION_PENDING", "AUTHORIZED_RESUMPTION"}:
                    skipped_ids.append(cp_key)
                    continue
            pending_entries.append({**it, "checkpoint_key": cp_key})

        if not pending_entries:
            return {
                "sent": False,
                "status": "DUPLICATE_INTERVENTION_SKIPPED",
                "count": 0,
                "skipped": skipped_ids,
            }
        if len(pending_entries) == 1:
            it = pending_entries[0]
            return self.create_and_send_action_email(
                application_id=str(it["application_id"]),
                company=str(it["company"]),
                job_title=str(it["job_title"]),
                app_status=str(it["app_status"]),
                action_type=str(it["action_type"]),
                reason=str(it["reason"]),
                application_url=str(it.get("application_url") or ""),
                deadline=it.get("deadline"),
                content_preview=str(it.get("content_preview") or ""),
                missing_fields=it.get("missing_fields"),
                checkpoint_key=it["checkpoint_key"],
                dry_run=dry_run,
                force=force,
                ttl_hours=ttl_hours,
            )

        subject = f"[JOBHUNTER ACTION REQUIRED] {len(pending_entries)} Applications Awaiting Your Verification"
        summary_lines = [
            "Company | Position | Application ID | Required Action",
            "---|---|---|---|",
        ]
        detail_blocks: list[str] = []
        created_iids: list[str] = []

        for idx, it in enumerate(pending_entries, 1):
            action_label = ACTION_TYPE_LABELS.get(str(it["action_type"]), str(it["action_type"]).replace("_", " ").title())
            summary_lines.append(f"{it['company']} | {it['job_title']} | {it['application_id']} | {action_label}")
            url_line = str(it.get("application_url") or "Not available")
            if dry_run:
                tok_recheck = "<ISSUED_ON_SEND>"
                tok_info = "<ISSUED_ON_SEND>"
                tok_review = "<ISSUED_ON_SEND>"
                tok_details = "<ISSUED_ON_SEND>"
            else:
                intv = self.upsert_intervention(
                    application_id=str(it["application_id"]),
                    checkpoint_key=it["checkpoint_key"],
                    action_type=str(it["action_type"]),
                    reason=str(it["reason"]),
                    application_url=url_line if url_line != "Not available" else "",
                    deadline=it.get("deadline"),
                    content_preview=str(it.get("content_preview") or ""),
                )
                iid = str(intv["intervention_id"])
                created_iids.append(iid)
                self.set_state(iid, "NOTIFICATION_CREATED")
                tok_recheck, _, _ = self.issue_action_token(intervention_id=iid, application_id=str(it["application_id"]), action_type="recheck", ttl_hours=ttl_hours)
                tok_info, _, _ = self.issue_action_token(intervention_id=iid, application_id=str(it["application_id"]), action_type="complete_info", ttl_hours=ttl_hours)
                tok_review, _, _ = self.issue_action_token(intervention_id=iid, application_id=str(it["application_id"]), action_type="review_content", ttl_hours=ttl_hours)
                tok_details, _, _ = self.issue_action_token(intervention_id=iid, application_id=str(it["application_id"]), action_type="view_details", ttl_hours=ttl_hours)

            deadline_txt = f"\nVerified Deadline: {it['deadline']}" if it.get("deadline") else ""
            detail_blocks.append(
                f"--- {idx}. {it['company']} — {it['job_title']} ({it['application_id']}) ---\n"
                f"Action Required: {action_label}\n"
                f"Reason: {it['reason']}{deadline_txt}\n"
                f"Open Application: {url_line}\n"
                f"Complete Candidate Info: {self.dashboard_base_url}/action/complete_info?token={tok_info}\n"
                f"Review Content: {self.dashboard_base_url}/action/review_content?token={tok_review}\n"
                f"Confirm Completion & Recheck: {self.dashboard_base_url}/action/recheck?token={tok_recheck}\n"
                f"View Details: {self.dashboard_base_url}/action/view_details?token={tok_details}\n"
            )

        body = (
            f"{len(pending_entries)} application(s) genuinely require your human verification or input.\n"
            "Routine job discovery, submissions, and status updates are recorded silently in your 6-hour Excel report.\n\n"
            + "\n".join(summary_lines)
            + "\n\n"
            + "\n".join(detail_blocks)
            + "\nWhat happens next:\n"
            "Complete each required action manually, then use its Recheck link (requires confirmation button click). "
            "Clicking a link alone does NOT mark CAPTCHA solved or submit an application.\n"
            "Security note: Never send passwords, MFA codes, or secrets by email.\n"
        )

        if dry_run:
            return {
                "sent": False,
                "status": "DRY_RUN_DIGEST_READY",
                "count": len(pending_entries),
                "skipped": skipped_ids,
                "subject": subject,
                "body": body,
            }

        digest_sig = _sha256("|".join(sorted(it["checkpoint_key"] for it in pending_entries)))[:16]
        nkey = f"human_digest:{digest_sig}" if not force else f"human_digest:{digest_sig}:{uuid.uuid4().hex[:6]}"
        notifier = CandidateNotifier(self.db, self.gmail, self.recipient_email)
        res = notifier.send_notification(
            notification_key=nkey,
            application_id=None,
            notification_type="HUMAN_INTERVENTION_DIGEST",
            subject=subject,
            body=body,
            company="JOBHUNTER AI",
            job_title=f"{len(pending_entries)} Pending Verifications",
            new_status="USER_ACTION_PENDING",
            dry_run=False,
        )
        if res.get("sent"):
            gid = res.get("gmail_message_id")
            for iid in created_iids:
                self.set_state(iid, "USER_ACTION_PENDING", gmail_message_id=gid)
        return {**res, "count": len(pending_entries), "skipped": skipped_ids, "subject": subject, "intervention_ids": created_iids}

    def process_checkpoint_notifications(
        self,
        confirmations_dir: Path,
        *,
        dry_run: bool = True,
        include_non_india: bool = False,
        consolidate: bool = True,
    ) -> dict[str, Any]:
        """Create/send deduplicated Gmail action notifications (consolidated digest by default)."""
        reg = HumanCheckpointManager(self.db, confirmations_dir).build_register()
        items: list[dict[str, Any]] = []
        for cp in reg.get("checkpoints") or []:
            scope = str(cp.get("remote_scope") or "")
            if not include_non_india and scope not in {"india_onsite_or_hybrid", "india_remote", "worldwide_remote"}:
                continue
            cats = list(cp.get("checkpoint_categories") or ["OTHER_HUMAN_INPUT"])
            primary_action = cats[0]
            missing = [f"{f.get('label')} ({f.get('category')})" for f in (cp.get("fields_unanswered") or [])]
            items.append({
                "application_id": str(cp["application_id"]),
                "company": str(cp["company"]),
                "job_title": str(cp["title"]),
                "app_status": str(cp["status"]),
                "action_type": primary_action,
                "reason": str(cp.get("exact_blocker") or primary_action),
                "application_url": str(cp.get("application_url") or ""),
                "missing_fields": missing,
                "checkpoint_key": f"{cp['application_id']}:{primary_action}",
            })
        if consolidate:
            digest = self.send_consolidated_action_digest(items, dry_run=dry_run)
            return {
                "dry_run": dry_run,
                "consolidated": True,
                "total_checkpoints_seen": reg.get("total_checkpoints", 0),
                "notifications_processed": len(items),
                "digest": digest,
            }
        results: list[dict[str, Any]] = []
        for it in items:
            results.append(self.create_and_send_action_email(**it, dry_run=dry_run))
        return {
            "dry_run": dry_run,
            "consolidated": False,
            "total_checkpoints_seen": reg.get("total_checkpoints", 0),
            "notifications_processed": len(results),
            "results": results,
        }

    def list_interventions(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT i.*, j.company, j.title, a.status AS app_status
                FROM human_interventions i
                JOIN applications a ON a.application_id = i.application_id
                JOIN discovered_jobs j ON j.job_id = a.job_id
                ORDER BY i.updated_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
