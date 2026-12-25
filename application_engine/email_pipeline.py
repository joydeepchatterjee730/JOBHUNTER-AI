from __future__ import annotations

import json
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from application_engine.adapters.email_app import EmailApplicationAdapter, extract_apply_email
from application_engine.completion_queue import CompletionQueueManager
from application_engine.gmail_client import GmailClient
from core.config import AppConfig
from core.logging_utils import get_logger
from core.statuses import ApplicationStatus, AuthorizationMode, PASSED_HUMANIZATION_STATUSES
from core.utils import utc_now_iso
from database.db import Database
from database.models import CandidateProfile


_DUPLICATE_BLOCKED_STATUSES = {
    ApplicationStatus.EMAIL_SENT.value,
    ApplicationStatus.DELIVERY_CONFIRMED.value,
    ApplicationStatus.APPLIED.value,
    ApplicationStatus.SUBMITTING.value,
    ApplicationStatus.SUBMISSION_UNVERIFIED.value,
}


def validate_pdf_attachment(path: str | Path | None, *, master_resume_path: str | None = None, allow_master_fallback: bool = False) -> tuple[bool, str]:
    """Validate attachment exists, is non-empty, has PDF magic bytes, and is job-specific."""
    if not path:
        return False, "missing_resume_attachment_path"
    p = Path(path)
    if not p.exists():
        return False, f"resume_file_not_found: {p}"
    size = p.stat().st_size
    if size < 100:
        return False, f"resume_file_too_small ({size} bytes)"
    with p.open("rb") as fh:
        header = fh.read(5)
    if header != b"%PDF-":
        return False, "resume_file_invalid_pdf_magic_bytes"
    if not allow_master_fallback and master_resume_path:
        try:
            if p.resolve() == Path(master_resume_path).resolve():
                return False, "master_resume_blocked_require_tailored_resume"
        except OSError:
            pass
    return True, "ok"


class EmailApplicationPipeline:
    """End-to-end Gmail API (primary transport) pipeline for email-based job applications.

    Connects:
    - verified recipient extraction
    - job-specific tailored PDF attachment integrity check
    - optional cover letter attachment
    - content & Clever humanization gate (allowing USER_AUTHORIZED_EXCEPTION strictly per-app)
    - duplicate-send protection & Mode 1/2/3 authorization
    - persistent CompletionQueueManager & SQLite evidence (`gmail_message_id`, `thread_id`, `sent_at`)
    - honest delivery reporting: Gmail HTTP 200 acceptance sets `EMAIL_SENT`
      (delivery NOT claimed verified, and NOT falsely set to `APPLIED`!)
    - uncertain-outcome recovery (`SUBMISSION_UNVERIFIED` on timeout/5xx; never blind-retried!)
    """

    def __init__(
        self,
        db: Database,
        config: AppConfig,
        *,
        gmail_client: GmailClient | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.logger = get_logger("application_engine.email_pipeline", config.logs_dir)
        self.drafts_dir = config.root / "output" / "email_drafts"
        self.adapter = EmailApplicationAdapter(self.drafts_dir)
        self.queue = CompletionQueueManager(db)
        self.gmail = gmail_client or GmailClient(
            client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
            vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
            logs_dir=config.logs_dir,
        )
        self.email_cfg = (config.application_policy or {}).get("email_automation") or {}

    def _has_scoped_exception(self, application_id: str) -> bool:
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM humanization_records
                WHERE application_id = ? AND status = 'USER_AUTHORIZED_EXCEPTION'
                LIMIT 1
                """,
                (application_id,),
            ).fetchone()
        return row is not None

    def _resolve_resume_pdf(self, app: dict[str, Any]) -> str | None:
        resume_id = app.get("resume_id")
        if resume_id:
            with self.db.transaction() as conn:
                r = conn.execute("SELECT pdf_path FROM resume_versions WHERE resume_id = ?", (resume_id,)).fetchone()
            if r and r["pdf_path"]:
                return str(r["pdf_path"])
        return None

    def _build_draft_if_needed(
        self,
        *,
        app: dict[str, Any],
        job: dict[str, Any],
        profile: CandidateProfile,
        recipient: str,
        resume_pdf: str,
        include_cover_letter: bool,
    ) -> Path:
        existing = self.adapter.find_latest_draft(app["application_id"])
        if existing and existing.exists():
            # Verify existing EML matches intended recipient
            msg = BytesParser(policy=policy.default).parsebytes(existing.read_bytes())
            if str(msg["To"] or "").strip().lower() == recipient.strip().lower():
                return existing

        cl_text = ""
        cl_path = app.get("cover_letter_path")
        if cl_path and Path(cl_path).exists():
            cl_text = Path(cl_path).read_text(encoding="utf-8")
        body = cl_text.strip() or (
            f"Hi {job.get('company')} Team,\n\n"
            f"I am applying for the {job.get('title')} role. "
            f"Please find my tailored resume attached.\n\n"
            f"Best regards,\n{profile.name.title()}\n{profile.email} | {profile.phone}\n"
            + (f"GitHub: {profile.github_url}\n" if profile.github_url else "")
            + (f"LinkedIn: {profile.linkedin_url}\n" if profile.linkedin_url else "")
        )
        draft = self.adapter.prepare_draft(
            application_id=app["application_id"],
            recipient_email=recipient,
            profile=profile,
            company=job.get("company", "Company"),
            job_title=job.get("title", "Role"),
            body_text=body,
            resume_pdf_path=resume_pdf,
        )
        eml_path = Path(draft["eml_path"])
        if include_cover_letter and cl_path and Path(cl_path).exists():
            # Attach cover letter file ONLY when explicitly requested
            msg = BytesParser(policy=policy.default).parsebytes(eml_path.read_bytes())
            cp = Path(cl_path)
            msg.add_attachment(
                cp.read_bytes(),
                maintype="text" if cp.suffix.lower() == ".txt" else "application",
                subtype="plain" if cp.suffix.lower() == ".txt" else "pdf",
                filename=cp.name,
            )
            eml_path.write_bytes(bytes(msg))
        return eml_path

    def evaluate_and_execute_single(
        self,
        *,
        application_id: str,
        profile: CandidateProfile,
        dry_run: bool = True,
        batch_approved: bool = False,
        include_cover_letter: bool | None = None,
    ) -> dict[str, Any]:
        """Validate all gates, prepare draft, and optionally dispatch via Gmail API."""
        app = self.db.get_application(application_id)
        if not app:
            return {"ok": False, "status": "FAILED", "application_id": application_id, "reason": "application_not_found"}

        job = self.db.get_job(app["job_id"])
        if not job:
            return {"ok": False, "status": "FAILED", "application_id": application_id, "reason": "job_not_found"}

        cur_status = str(app.get("status") or "")
        # 1. Duplicate-send protection (FIRST check — never resend Dreamshift or any sent/uncertain app!)
        if cur_status in _DUPLICATE_BLOCKED_STATUSES or app.get("submission_verified"):
            return {
                "ok": False,
                "sent": False,
                "status": "SKIPPED_DUPLICATE_GUARD",
                "application_id": application_id,
                "company": job.get("company"),
                "current_status": cur_status,
                "reason": f"Blocked by duplicate-send guard (status={cur_status}).",
            }

        # 2. Extract verified recipient email from explicit apply instructions (never Greenhouse/Lever/Ashby or footer emails!)
        recipient = extract_apply_email(job.get("description") or "", ats_platform=job.get("ats_platform"))
        if not recipient:
            return {
                "ok": False,
                "sent": False,
                "status": "NOT_AN_EMAIL_APPLICATION",
                "application_id": application_id,
                "company": job.get("company"),
                "reason": "No verified application email address found in job description.",
            }

        # 3. Validate job-specific tailored resume PDF integrity
        allow_master = bool(self.email_cfg.get("allow_master_resume_fallback", False))
        resume_pdf = self._resolve_resume_pdf(app)
        pdf_ok, pdf_reason = validate_pdf_attachment(
            resume_pdf,
            master_resume_path=profile.master_resume_path,
            allow_master_fallback=allow_master,
        )

        # 4. Content & Clever humanization gates
        hum_status = str(app.get("humanization_status") or "")
        require_clever = bool((self.config.application_policy.get("autonomous_criteria") or {}).get("require_clever_humanized", True))
        has_valid_hum = (
            hum_status in PASSED_HUMANIZATION_STATUSES
            or (hum_status == "USER_AUTHORIZED_EXCEPTION" and self._has_scoped_exception(application_id))
        )
        gates_blocked: list[str] = []
        if not pdf_ok:
            gates_blocked.append(f"attachment:{pdf_reason}")
        if require_clever and not has_valid_hum:
            gates_blocked.append(f"humanization_unresolved:{hum_status}")
        if not bool(app.get("content_validated")):
            gates_blocked.append("content_validation_unresolved")

        # 5. Authorization mode check
        mode = str(self.config.application_policy.get("mode", AuthorizationMode.MODE_1_PREPARE_ONLY.value))
        send_authorized = False
        if mode in (
            AuthorizationMode.MODE_3_AUTONOMOUS_AUTHORIZED.value,
            AuthorizationMode.AUTO_SUBMIT_WITH_HUMAN_VERIFICATION.value,
        ):
            with self.db.transaction() as conn:
                srow = conn.execute("SELECT overall_score, eligible FROM job_scores WHERE job_id = ?", (job["job_id"],)).fetchone()
            criteria = self.config.application_policy.get("autonomous_criteria") or {}
            min_score = float(criteria.get("min_match_score", 70.0))
            hold_intl = bool(criteria.get("hold_unknown_international_work_auth", True))
            scope = str(job.get("remote_scope") or "").strip().lower()
            auth_unknown = (profile.work_authorization or "").strip().upper() in ("", "UNKNOWN")
            if (
                mode == AuthorizationMode.AUTO_SUBMIT_WITH_HUMAN_VERIFICATION.value
                and hold_intl
                and auth_unknown
                and scope not in ("", "india_onsite_or_hybrid", "india_remote", "worldwide_remote")
            ):
                gates_blocked.append("non_india_work_authorization_unknown")
            elif srow and bool(srow["eligible"]) and float(srow["overall_score"]) >= min_score:
                send_authorized = True
            else:
                gates_blocked.append(f"autonomous_threshold_not_met (min={min_score})")
        elif mode == AuthorizationMode.MODE_2_BATCH_APPROVAL.value:
            with self.db.transaction() as conn:
                srow = conn.execute("SELECT eligible FROM job_scores WHERE job_id = ?", (job["job_id"],)).fetchone()
            if not srow or not bool(srow["eligible"]):
                gates_blocked.append("application_not_eligible")
            elif batch_approved:
                send_authorized = True
            else:
                gates_blocked.append("awaiting_batch_approval")
        else:
            gates_blocked.append("mode_1_prepare_only")

        # Build/reuse draft ONLY if PDF passed integrity check
        eml_path: Path | None = None
        attach_cl = bool(self.email_cfg.get("attach_cover_letter_by_default", False)) if include_cover_letter is None else include_cover_letter
        if pdf_ok and resume_pdf:
            eml_path = self._build_draft_if_needed(
                app=app,
                job=job,
                profile=profile,
                recipient=recipient,
                resume_pdf=resume_pdf,
                include_cover_letter=attach_cl,
            )

        if dry_run or gates_blocked or not send_authorized or eml_path is None:
            return {
                "ok": len(gates_blocked) == 0,
                "sent": False,
                "dry_run": dry_run,
                "transport": "gmail_api",
                "application_id": application_id,
                "company": job.get("company"),
                "title": job.get("title"),
                "recipient": recipient,
                "resume_pdf": resume_pdf,
                "cover_letter_attached": bool(attach_cl and app.get("cover_letter_path")),
                "eml_path": str(eml_path) if eml_path else None,
                "mode": mode,
                "humanization_status": hum_status,
                "gates_blocked": gates_blocked,
                "status": "DRY_RUN_WOULD_SEND" if (dry_run and not gates_blocked and send_authorized) else (
                    "DRY_RUN_BLOCKED" if dry_run else "AWAITING_USER_INPUT"
                ),
            }

        # 6. Execute live Gmail API send (HTTP 200 acceptance -> EMAIL_SENT, delivery NOT claimed verified!)
        msg = BytesParser(policy=policy.default).parsebytes(eml_path.read_bytes())
        self.db.update_application_status(
            application_id,
            ApplicationStatus.SUBMITTING.value,
            details=f"Dispatching email application via Gmail API to {recipient}",
        )
        send_res = self.gmail.send_mime_message(msg, is_self_test=False)

        if send_res.get("sent"):
            gid = send_res["gmail_message_id"]
            tid = send_res.get("thread_id")
            sent_at = send_res["sent_at"]
            # Honest semantics: Gmail ACCEPTED the message -> EMAIL_SENT (delivery NOT verified, NOT APPLIED!)
            self.db.update_application_status(
                application_id,
                ApplicationStatus.EMAIL_SENT.value,
                details=(
                    f"Accepted by Gmail API (message_id={gid}, thread_id={tid}) to {recipient}. "
                    "Delivery to recipient mailbox NOT independently verified."
                ),
                extra_fields={
                    "submission_verified": 0,
                    "confirmation_reference": gid,
                    "application_date": sent_at,
                    "last_error": None,
                    "notes": (
                        f"transport=gmail_api | recipient={recipient} | gmail_message_id={gid} | "
                        f"thread_id={tid} | delivery_status=ACCEPTED_BY_GMAIL_DELIVERY_UNVERIFIED | "
                        f"attachment={Path(resume_pdf).name if resume_pdf else ''}"
                    ),
                },
            )
            self.db.add_submission_evidence(
                application_id,
                "gmail_api_acceptance",
                json.dumps({
                    "gmail_message_id": gid,
                    "thread_id": tid,
                    "recipient": recipient,
                    "sent_at": sent_at,
                    "delivery_status": "ACCEPTED_BY_GMAIL_DELIVERY_UNVERIFIED",
                }),
            )
            return {
                "ok": True,
                "sent": True,
                "transport": "gmail_api",
                "application_id": application_id,
                "company": job.get("company"),
                "recipient": recipient,
                "status": ApplicationStatus.EMAIL_SENT.value,
                "delivery_status": "ACCEPTED_BY_GMAIL_DELIVERY_UNVERIFIED",
                "gmail_message_id": gid,
                "thread_id": tid,
                "sent_at": sent_at,
            }

        if send_res.get("uncertain_outcome"):
            self.db.update_application_status(
                application_id,
                ApplicationStatus.SUBMISSION_UNVERIFIED.value,
                details=send_res.get("error", "Uncertain Gmail send outcome"),
                extra_fields={"submission_verified": 0, "last_error": send_res.get("error")},
            )
            return {
                "ok": False,
                "sent": False,
                "transport": "gmail_api",
                "application_id": application_id,
                "status": ApplicationStatus.SUBMISSION_UNVERIFIED.value,
                "uncertain_outcome": True,
                "retry_safe": False,
                "error": send_res.get("error"),
            }

        self.db.update_application_status(
            application_id,
            ApplicationStatus.FAILED.value,
            details=send_res.get("error", "Gmail API rejected request"),
            extra_fields={"submission_verified": 0, "last_error": send_res.get("error")},
        )
        return {
            "ok": False,
            "sent": False,
            "transport": "gmail_api",
            "application_id": application_id,
            "status": ApplicationStatus.FAILED.value,
            "uncertain_outcome": False,
            "retry_safe": True,
            "error": send_res.get("error"),
        }

    def process_email_queue(
        self,
        *,
        profile: CandidateProfile,
        dry_run: bool = True,
        batch_approved: bool = False,
        max_emails: int | None = None,
    ) -> dict[str, Any]:
        """Process queued email-based applications safely respecting caps and duplicate guards."""
        cap = max_emails if max_emails is not None else int(self.email_cfg.get("max_emails_per_run", 5))
        queued = self.queue.list_queue(statuses=("PENDING", "PAUSED"))
        results: list[dict[str, Any]] = []
        sent_count = 0

        for task in queued:
            app_id = task.get("application_id")
            if not app_id:
                continue
            job = self.db.get_job(task["job_id"])
            if not job or not extract_apply_email(job.get("description") or "", ats_platform=job.get("ats_platform")):
                continue
            if not dry_run and sent_count >= cap:
                break
            res = self.evaluate_and_execute_single(
                application_id=app_id,
                profile=profile,
                dry_run=dry_run,
                batch_approved=batch_approved,
            )
            results.append(res)
            if res.get("sent"):
                sent_count += 1
                if not dry_run:
                    self.queue.update_task(task["task_id"], status="COMPLETED", stage="EMAIL_SENT_GMAIL_API")
            elif res.get("status") == "SUBMISSION_UNVERIFIED" and not dry_run:
                self.queue.update_task(
                    task["task_id"], status="PAUSED", stage="UNCERTAIN_SEND_CHECK_SENT_FOLDER", error=res.get("error")
                )
            elif res.get("status") == "FAILED" and not dry_run:
                self.queue.update_task(
                    task["task_id"], status="FAILED", stage="SEND_FAILED", error=res.get("error"), increment_attempt=True
                )

        # Also report any already-sent email apps encountered in dry-run for full visibility
        all_apps = self.db.list_applications()
        protected_emails = [
            {
                "application_id": a["application_id"],
                "company": a["company"],
                "status": a["status"],
                "duplicate_guard": "ACTIVE_NEVER_RESEND",
            }
            for a in all_apps
            if a["status"] in _DUPLICATE_BLOCKED_STATUSES
        ]

        return {
            "dry_run": dry_run,
            "default_transport": "gmail_api",
            "max_emails_per_run": cap,
            "sent_count": sent_count,
            "gmail_authenticated": bool(self.gmail.status().get("authenticated")),
            "processed": results,
            "duplicate_protected_applications": protected_emails,
        }
