from __future__ import annotations

import json
import re
import smtplib
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from core.utils import safe_filename, utc_now_iso
from database.models import CandidateProfile

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_WEB_FORM_ATS_PLATFORMS = {"greenhouse", "lever", "ashby", "workday", "smartrecruiters", "icims", "taleo"}
_NON_APPLY_EMAIL_PREFIXES = (
    "accommodations", "accommodation", "accessibility", "privacy", "legal",
    "security", "press", "media", "support", "compliance", "dpo", "abuse",
    "noreply", "no-reply", "donotreply", "help", "billing", "sales",
)
_EXPLICIT_APPLY_EMAIL_RE = re.compile(
    r"(?:apply(?:\s+by\s+email|\s+here)?\s*[:\-]?\s*|(?:to\s+apply[,\s]+)?(?:send|email)\s+(?:your\s+)?(?:cv|resume|application|note)\s+(?:to\s+)?|(?:to\s+apply[,\s]+)?email\s+)"
    r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})",
    re.IGNORECASE,
)


def extract_apply_email(description: str, ats_platform: str | None = None) -> str | None:
    """Extract a verified application recipient email ONLY from explicit apply instructions.

    Safety guarantees:
    - Never routes web-form ATS jobs (Greenhouse, Lever, Ashby, etc.) to email.
    - Rejects non-hiring utility addresses (e.g., accommodations@, privacy@, legal@, support@).
    """
    if ats_platform and ats_platform.lower() in _WEB_FORM_ATS_PLATFORMS:
        return None
    text = description or ""
    for m in _EXPLICIT_APPLY_EMAIL_RE.finditer(text):
        email = m.group(1).strip()
        local_part = email.split("@", 1)[0].lower()
        if any(local_part.startswith(pref) for pref in _NON_APPLY_EMAIL_PREFIXES):
            continue
        return email
    return None


class EmailApplicationAdapter:
    """Reusable email-based application adapter (e.g., HN 'Who is hiring' email applications like Taskdesk).

    Safety guarantees:
    - Generates reviewable draft (.eml + .json manifest) first.
    - Blocks live sending unless BOTH `explicit_send_authorized=True` AND hard humanization/validation gates pass
      (unless sending to a safe localhost test SMTP sink with `allow_local_test_sink=True`).
    - Only returns `sent=True` when the SMTP server actually accepts the message (250 OK) and returns confirmation.
    """

    platform = "email"

    def __init__(self, drafts_dir: Path) -> None:
        self.drafts_dir = Path(drafts_dir)
        self.drafts_dir.mkdir(parents=True, exist_ok=True)

    def prepare_draft(
        self,
        *,
        application_id: str,
        recipient_email: str,
        profile: CandidateProfile,
        company: str,
        job_title: str,
        body_text: str,
        resume_pdf_path: str | None = None,
        resume_docx_path: str | None = None,
    ) -> dict[str, Any]:
        if not _EMAIL_RE.fullmatch((recipient_email or "").strip()):
            raise ValueError(f"Invalid recipient email address: {recipient_email!r}")

        msg_id = f"<{uuid.uuid4().hex}@jobhunter.local>"
        subject = f"Application: {job_title} — {profile.name.title()}"
        msg = EmailMessage()
        msg["From"] = profile.email
        msg["To"] = recipient_email.strip()
        msg["Subject"] = subject
        msg["Message-ID"] = msg_id
        msg.set_content(body_text.strip())

        attached_files: list[str] = []
        if resume_pdf_path and Path(resume_pdf_path).exists():
            pdf_path = Path(resume_pdf_path)
            msg.add_attachment(
                pdf_path.read_bytes(),
                maintype="application",
                subtype="pdf",
                filename=pdf_path.name,
            )
            attached_files.append(str(pdf_path.resolve()))
        if resume_docx_path and Path(resume_docx_path).exists():
            docx_path = Path(resume_docx_path)
            msg.add_attachment(
                docx_path.read_bytes(),
                maintype="application",
                subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
                filename=docx_path.name,
            )
            attached_files.append(str(docx_path.resolve()))

        attached_file = attached_files[0] if attached_files else None

        prefix = f"email_{safe_filename(company, 20)}_{safe_filename(application_id, 20)}"
        eml_path = self.drafts_dir / f"{prefix}.eml"
        manifest_path = self.drafts_dir / f"{prefix}_manifest.json"
        eml_path.write_bytes(bytes(msg))

        manifest = {
            "application_id": application_id,
            "platform": self.platform,
            "company": company,
            "job_title": job_title,
            "from_email": profile.email,
            "to_email": recipient_email.strip(),
            "subject": subject,
            "message_id": msg_id,
            "attached_resume": attached_file,
            "attachments": attached_files,
            "eml_path": str(eml_path),
            "sent": False,
            "created_at": utc_now_iso(),
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        return {**manifest, "manifest_path": str(manifest_path), "_message": msg}

    def find_latest_draft(self, application_id: str) -> Path | None:
        matches = sorted(
            self.drafts_dir.glob(f"*{application_id}*.eml"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return matches[0] if matches else None

    def preview_application_email(self, db: Any, application_id: str, eml_path: Path | None = None) -> dict[str, Any]:
        from email import policy
        from email.parser import BytesParser

        app = db.get_application(application_id)
        if not app:
            return {"ok": False, "error": f"Application not found: {application_id}"}
        path = Path(eml_path) if eml_path else self.find_latest_draft(application_id)
        if not path or not path.exists():
            return {"ok": False, "error": f"No .eml draft found for {application_id} in {self.drafts_dir}"}

        msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        body_part = msg.get_body(preferencelist=("plain",))
        body_txt = body_part.get_content() if body_part else ""
        attachments = [
            {"filename": part.get_filename(), "size_bytes": len(part.get_payload(decode=True) or b""), "content_type": part.get_content_type()}
            for part in msg.iter_attachments()
        ]
        cur_status = str(app.get("status") or "")
        dup_blocked = cur_status in {"EMAIL_SENT", "APPLIED", "SUBMISSION_UNVERIFIED", "SUBMITTING"} or bool(app.get("submission_verified"))
        return {
            "ok": True,
            "application_id": application_id,
            "eml_path": str(path),
            "status": cur_status,
            "humanization_status": app.get("humanization_status"),
            "content_validated": bool(app.get("content_validated")),
            "duplicate_guard_blocked": dup_blocked,
            "to": msg["To"],
            "from": msg["From"],
            "subject": msg["Subject"],
            "message_id": msg["Message-ID"],
            "attachments": attachments,
            "body": body_txt,
        }

    def send_draft(
        self,
        *,
        draft: dict[str, Any],
        smtp_host: str,
        smtp_port: int,
        smtp_user: str = "",
        smtp_password: str = "",
        use_tls: bool = True,
        explicit_send_authorized: bool = False,
        humanization_status: str = "WAITING_FOR_CLEVER",
        content_validated: bool = False,
        require_clever_humanized: bool = True,
        allow_local_test_sink: bool = False,
    ) -> dict[str, Any]:
        is_local = smtp_host in {"127.0.0.1", "localhost"}
        if not (is_local and allow_local_test_sink):
            if not explicit_send_authorized:
                return {"sent": False, "status": "AWAITING_USER_INPUT", "reason": "explicit_send_authorized is False"}
            if require_clever_humanized and humanization_status != "HUMANIZED":
                return {"sent": False, "status": "AWAITING_USER_INPUT", "reason": f"humanization_unresolved ({humanization_status})"}
            if not content_validated:
                return {"sent": False, "status": "AWAITING_USER_INPUT", "reason": "content_validation_unresolved"}

        msg: EmailMessage = draft["_message"]
        try:
            with smtplib.SMTP(smtp_host, int(smtp_port), timeout=20) as server:
                if use_tls and not is_local:
                    server.starttls()
                if smtp_user and smtp_password:
                    server.login(smtp_user, smtp_password)
                refused = server.send_message(msg)
                if refused:
                    return {"sent": False, "status": "FAILED", "reason": f"Recipient refused: {refused}"}
            return {
                "sent": True,
                "status": "APPLIED" if not is_local else "TEST_EMAIL_SENT_VERIFIED",
                "confirmation_reference": draft["message_id"],
                "smtp_server": f"{smtp_host}:{smtp_port}",
                "to_email": draft["to_email"],
                "sent_at": utc_now_iso(),
            }
        except Exception as exc:
            return {"sent": False, "status": "FAILED", "reason": f"{type(exc).__name__}: {exc}"}

    def send_via_gmail(
        self,
        *,
        db: Any,
        gmail_client: Any,
        application_id: str,
        eml_path: Path,
        explicit_send_authorized: bool = False,
        require_clever_humanized: bool = True,
    ) -> dict[str, Any]:
        """Send an existing validated `.eml` draft via Gmail API with duplicate & uncertain-outcome protection.

        Safety guarantees:
        - Refuses to resend ANY application already in `EMAIL_SENT`, `APPLIED`, `SUBMITTING`, or `SUBMISSION_UNVERIFIED`.
        - Enforces `explicit_send_authorized=True`, `content_validated=1`, and Clever humanization gate
          (allows `USER_AUTHORIZED_EXCEPTION` only when recorded on that specific application).
        - Transitions `SUBMITTING` -> `EMAIL_SENT` (with Gmail message ID evidence) on HTTP 200 acceptance,
          or `SUBMISSION_UNVERIFIED` on timeout/HTTP 5xx (never blind-retried!).
        """
        from email import policy
        from email.parser import BytesParser

        app = db.get_application(application_id)
        if not app:
            return {"sent": False, "status": "FAILED", "error": f"Application not found: {application_id}"}

        cur_status = str(app.get("status") or "")
        if cur_status in {"EMAIL_SENT", "APPLIED", "SUBMISSION_UNVERIFIED", "SUBMITTING"} or app.get("submission_verified"):
            return {
                "sent": False,
                "status": "SKIPPED_DUPLICATE_GUARD",
                "current_status": cur_status,
                "reason": (
                    f"Duplicate-send guard blocked resend for {application_id} "
                    f"(current status={cur_status}, submission_verified={bool(app.get('submission_verified'))})."
                ),
            }

        if not explicit_send_authorized:
            return {"sent": False, "status": "AWAITING_USER_INPUT", "reason": "explicit_send_authorized is False"}

        hum_status = str(app.get("humanization_status") or "")
        allowed_hum = {"HUMANIZED", "USER_AUTHORIZED_EXCEPTION"}
        if require_clever_humanized and hum_status not in allowed_hum:
            return {
                "sent": False,
                "status": "AWAITING_USER_INPUT",
                "reason": f"humanization_unresolved ({hum_status})",
            }
        if not app.get("content_validated"):
            return {
                "sent": False,
                "status": "AWAITING_USER_INPUT",
                "reason": "content_validation_unresolved",
            }

        path = Path(eml_path)
        if not path.exists():
            return {"sent": False, "status": "FAILED", "error": f"Draft EML not found: {path}"}

        msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        db.update_application_status(
            application_id,
            "SUBMITTING",
            details=f"Dispatching email via Gmail API to {msg['To']}",
        )

        send_res = gmail_client.send_mime_message(msg, is_self_test=False)
        if send_res.get("sent"):
            gmail_id = send_res["gmail_message_id"]
            db.update_application_status(
                application_id,
                "EMAIL_SENT",
                details=f"Accepted by Gmail API (message_id={gmail_id}) to {msg['To']}.",
                extra_fields={
                    "submission_verified": 1,
                    "confirmation_reference": gmail_id,
                    "application_date": send_res["sent_at"],
                    "last_error": None,
                },
            )
            db.add_submission_evidence(
                application_id,
                "gmail_api_acceptance",
                f"HTTP 200 id={gmail_id} threadId={send_res.get('thread_id')} to={msg['To']}",
            )
            return {**send_res, "application_id": application_id, "to": str(msg["To"])}

        if send_res.get("uncertain_outcome"):
            db.update_application_status(
                application_id,
                "SUBMISSION_UNVERIFIED",
                details=send_res.get("error", "Uncertain Gmail send outcome"),
                extra_fields={"submission_verified": 0, "last_error": send_res.get("error")},
            )
            return {**send_res, "application_id": application_id}

        db.update_application_status(
            application_id,
            "FAILED",
            details=send_res.get("error", "Gmail API rejected message"),
            extra_fields={"submission_verified": 0, "last_error": send_res.get("error")},
        )
        return {**send_res, "application_id": application_id}
