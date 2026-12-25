from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path
from typing import Any

import yaml

from core.statuses import EVENT_TO_LIFECYCLE_STAGE
from core.utils import utc_now_iso
from database.db import Database

DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent / "config" / "notification_policy.yaml"

_ALWAYS_ALLOWED_TYPES = {
    "HUMAN_INTERVENTION_DIGEST",
    "SCHEDULED_SIX_HOUR_REPORT",
    "CRITICAL_SYSTEM_FAILURE",
}


def load_notification_policy(policy_path: Path | None = None) -> dict[str, Any]:
    path = Path(policy_path) if policy_path else DEFAULT_POLICY_PATH
    if not path.exists():
        return {"policy_mode": "LOW_NOISE_TWO_CATEGORY", "allow_individual_lifecycle_emails": False, "allow_individual_submission_emails": False}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"policy_mode": "LOW_NOISE_TWO_CATEGORY"}
    except Exception:
        return {"policy_mode": "LOW_NOISE_TWO_CATEGORY"}


class CandidateNotifier:
    """Sends deduplicated, retryable Gmail notifications for verified recruitment lifecycle events.

    Guarantees:
    - Exact subject format: `JOBHUNTER AI — [Company] | [Job Title] | [New Status]`
    - Persistent idempotency (`notification_queue` + legacy `notification_log`)
    - Failed sends stay `PENDING_RETRY` and can be retried safely via `retry_pending_notifications()`
    - NEVER sends success emails for prepared/unverified applications or claims EMAIL_SENT == APPLIED
    - NEVER sends notifications for IRRELEVANT or ambiguous events
    """

    def __init__(
        self,
        db: Database,
        gmail_client: Any,
        recipient_email: str,
        *,
        policy_path: Path | None = None,
        allow_individual_override: bool = False,
    ) -> None:
        self.db = db
        self.gmail = gmail_client
        self.recipient_email = recipient_email
        self.policy = load_notification_policy(policy_path)
        self.allow_individual_override = allow_individual_override

    def is_email_type_allowed(self, notification_type: str) -> tuple[bool, str]:
        """Centralized low-noise gate: allow ONLY human intervention, 6h report, and critical failures."""
        ntype = str(notification_type or "").strip().upper()
        if ntype in _ALWAYS_ALLOWED_TYPES or ntype.startswith("ACTION_REQUIRED_"):
            return True, "ALLOWED_REQUIRED_CATEGORY"
        hi_types = {str(t).upper() for t in ((self.policy.get("human_intervention") or {}).get("allowed_types") or [])}
        if ntype in hi_types:
            return True, "ALLOWED_HUMAN_INTERVENTION"
        if self.allow_individual_override:
            return True, "ALLOWED_OVERRIDE"
        mode = str(self.policy.get("policy_mode") or "LOW_NOISE_TWO_CATEGORY").upper()
        if mode == "LOW_NOISE_TWO_CATEGORY":
            if ntype == "VERIFIED_SUBMISSION" and bool(self.policy.get("allow_individual_submission_emails", False)):
                return True, "ALLOWED_SUBMISSION_POLICY"
            if bool(self.policy.get("allow_individual_lifecycle_emails", False)):
                return True, "ALLOWED_LIFECYCLE_POLICY"
            return False, "SUPPRESSED_BY_LOW_NOISE_POLICY (included in next 6-hour Excel report)"
        return True, "ALLOWED_LEGACY_MODE"

    def record_suppressed_event(
        self,
        *,
        notification_key: str,
        application_id: str | None,
        notification_type: str,
        company: str = "",
        job_title: str = "",
        previous_status: str = "",
        new_status: str = "",
        subject: str = "",
        reason: str = "SUPPRESSED_BY_LOW_NOISE_POLICY (included in next 6-hour Excel report)",
    ) -> dict[str, Any]:
        """Record an internal suppressed notification for Excel Notification History audit."""
        self._record_queue(
            key=notification_key,
            application_id=application_id,
            notification_type=notification_type,
            company=company,
            job_title=job_title,
            previous_status=previous_status,
            new_status=new_status,
            subject=subject or f"[SUPPRESSED] {notification_type}",
            body="",
            delivery_status="SUPPRESSED_BY_POLICY",
            error=reason,
        )
        return {"sent": False, "status": "SUPPRESSED_BY_POLICY", "key": notification_key, "reason": reason}

    def notify_critical_failure(
        self,
        *,
        issue_key: str,
        title: str,
        details: str,
        application_id: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Send a deduplicated alert ONLY for genuine critical failures requiring intervention."""
        subj = f"[JOBHUNTER ACTION REQUIRED] System Failure – {title}"
        body = (
            f"Critical Failure: {title}\n"
            f"Issue Key: {issue_key}\n"
            f"Detected At: {utc_now_iso()}\n\n"
            f"Details:\n{details}\n\n"
            f"Note: Repeated occurrences of the same unresolved issue are suppressed automatically.\n"
        )
        return self.send_notification(
            notification_key=f"critical_failure:{issue_key}",
            application_id=application_id,
            notification_type="CRITICAL_SYSTEM_FAILURE",
            subject=subj,
            body=body,
            company="JOBHUNTER AI",
            job_title=title,
            new_status="CRITICAL_FAILURE",
            dry_run=dry_run,
        )

    def _already_sent(self, key: str) -> bool:
        with self.db.transaction() as conn:
            in_log = conn.execute(
                "SELECT 1 FROM notification_log WHERE notification_key = ?", (key,)
            ).fetchone()
            if in_log:
                return True
            in_q = conn.execute(
                "SELECT 1 FROM notification_queue WHERE notification_key = ? AND delivery_status = 'SENT'",
                (key,),
            ).fetchone()
            return in_q is not None

    def _record_queue(
        self,
        *,
        key: str,
        application_id: str | None,
        notification_type: str,
        company: str,
        job_title: str,
        previous_status: str,
        new_status: str,
        subject: str,
        body: str,
        delivery_status: str,
        gmail_message_id: str | None = None,
        error: str | None = None,
    ) -> None:
        now = utc_now_iso()
        sent_at = now if delivery_status == "SENT" else None
        with self.db.transaction() as conn:
            existing = conn.execute(
                "SELECT attempts FROM notification_queue WHERE notification_key = ?", (key,)
            ).fetchone()
            attempts = (int(existing["attempts"]) + 1) if existing else 1
            conn.execute(
                """
                INSERT INTO notification_queue (
                    notification_key, application_id, notification_type, company, job_title,
                    previous_status, new_status, subject, body, delivery_status,
                    attempts, gmail_message_id, last_error, created_at, sent_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(notification_key) DO UPDATE SET
                    delivery_status = excluded.delivery_status,
                    attempts = excluded.attempts,
                    gmail_message_id = COALESCE(excluded.gmail_message_id, notification_queue.gmail_message_id),
                    last_error = excluded.last_error,
                    sent_at = COALESCE(excluded.sent_at, notification_queue.sent_at),
                    updated_at = excluded.updated_at
                """,
                (
                    key, application_id, notification_type, company, job_title,
                    previous_status, new_status, subject, body, delivery_status,
                    attempts, gmail_message_id, error, now, sent_at, now,
                ),
            )
            if delivery_status == "SENT":
                conn.execute(
                    """
                    INSERT OR IGNORE INTO notification_log (
                        notification_key, application_id, notification_type, subject, gmail_message_id, sent_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (key, application_id, notification_type, subject, gmail_message_id, now),
                )

    def send_notification(
        self,
        *,
        notification_key: str,
        application_id: str | None,
        notification_type: str,
        subject: str,
        body: str,
        company: str = "",
        job_title: str = "",
        previous_status: str = "",
        new_status: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if self._already_sent(notification_key):
            return {"sent": False, "status": "DUPLICATE_SKIPPED", "key": notification_key}
        allowed, policy_reason = self.is_email_type_allowed(notification_type)
        if not allowed:
            return self.record_suppressed_event(
                notification_key=notification_key,
                application_id=application_id,
                notification_type=notification_type,
                company=company,
                job_title=job_title,
                previous_status=previous_status,
                new_status=new_status,
                subject=subject,
                reason=policy_reason,
            )
        if dry_run:
            return {
                "sent": False,
                "status": "DRY_RUN_WOULD_NOTIFY",
                "key": notification_key,
                "subject": subject,
                "body": body,
            }
        msg = EmailMessage()
        msg["To"] = self.recipient_email
        msg["From"] = self.recipient_email
        msg["Subject"] = subject
        msg.set_content(body)
        try:
            res = self.gmail.send_mime_message(msg, is_self_test=False)
        except Exception as exc:
            res = {"sent": False, "error": f"{type(exc).__name__}: {exc}"}

        if res.get("sent"):
            gid = res.get("gmail_message_id")
            self._record_queue(
                key=notification_key,
                application_id=application_id,
                notification_type=notification_type,
                company=company,
                job_title=job_title,
                previous_status=previous_status,
                new_status=new_status,
                subject=subject,
                body=body,
                delivery_status="SENT",
                gmail_message_id=gid,
            )
            return {"sent": True, "status": "NOTIFIED", "gmail_message_id": gid, "subject": subject}

        err_msg = str(res.get("error") or "Unknown Gmail send error")
        self._record_queue(
            key=notification_key,
            application_id=application_id,
            notification_type=notification_type,
            company=company,
            job_title=job_title,
            previous_status=previous_status,
            new_status=new_status,
            subject=subject,
            body=body,
            delivery_status="PENDING_RETRY",
            error=err_msg,
        )
        return {"sent": False, "status": "NOTIFY_FAILED_QUEUED_FOR_RETRY", "error": err_msg, "key": notification_key}

    def retry_pending_notifications(self, *, max_attempts: int = 5, dry_run: bool = False) -> list[dict[str, Any]]:
        """Safely retry any previously failed notifications without duplicating sent items."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT * FROM notification_queue
                WHERE delivery_status = 'PENDING_RETRY' AND attempts < ?
                ORDER BY created_at ASC
                """,
                (max_attempts,),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            results.append(
                self.send_notification(
                    notification_key=str(r["notification_key"]),
                    application_id=r["application_id"],
                    notification_type=str(r["notification_type"]),
                    subject=str(r["subject"]),
                    body=str(r["body"]),
                    company=str(r["company"] or ""),
                    job_title=str(r["job_title"] or ""),
                    previous_status=str(r["previous_status"] or ""),
                    new_status=str(r["new_status"] or ""),
                    dry_run=dry_run,
                )
            )
        return results

    def notify_verified_submission(self, app_row: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
        if app_row.get("status") != "APPLIED" or not app_row.get("submission_verified"):
            return {"sent": False, "status": "BLOCKED_NOT_VERIFIED_APPLIED"}
        aid = str(app_row["application_id"])
        company = str(app_row.get("company") or "Unknown Company")
        title = str(app_row.get("title") or "Unknown Role")
        subject = f"JOBHUNTER AI — {company} | {title} | Submitted (ATS-Confirmed)"
        body = (
            f"Company: {company}\n"
            f"Job Title: {title}\n"
            f"Previous Status: PREPARED\n"
            f"New Status: Submitted — ATS-confirmed\n"
            f"Date/Time Detected: {app_row.get('application_date') or utc_now_iso()}\n"
            f"Source of Update: ATS Confirmation Page\n"
            f"Application Reference: {app_row.get('confirmation_reference') or 'N/A'}\n"
            f"Application URL: {app_row.get('confirmation_url') or app_row.get('application_url') or 'N/A'}\n"
            f"Required Next Action: Monitor Gmail and portal for employer response.\n"
            f"Human Intervention Required: No\n"
        )
        return self.send_notification(
            notification_key=f"verified_submit:{aid}",
            application_id=aid,
            notification_type="VERIFIED_SUBMISSION",
            subject=subject,
            body=body,
            company=company,
            job_title=title,
            previous_status="PREPARED",
            new_status="APPLIED",
            dry_run=dry_run,
        )

    def notify_employer_event(self, event: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
        from application_engine.inbox_monitor import NOTIFIABLE_EVENT_TYPES

        etype = str(event.get("event_type") or "IRRELEVANT")
        if etype not in NOTIFIABLE_EVENT_TYPES:
            return {"sent": False, "status": "SKIPPED_IRRELEVANT_EVENT", "event_type": etype}

        gid = str(event.get("gmail_message_id") or "")
        company = str(event.get("company") or "").strip()
        job_title = str(event.get("job_title") or "").strip()
        if not company:
            # Honest fallback from sender display name without fabricating employer info
            company = str(event.get("sender") or "Employer").split("<")[0].strip() or "Employer"
        if not job_title:
            job_title = str(event.get("subject") or "Application Update").strip()[:80]

        stage_label = EVENT_TO_LIFECYCLE_STAGE.get(etype, etype.replace("_", " ").title())
        prev_status = str(event.get("previous_status") or "UNKNOWN")
        new_status = str(event.get("new_status") or etype)
        detected_at = str(event.get("detected_at") or utc_now_iso())
        source = str(event.get("source") or "gmail_inbox")
        human_req = etype in {
            "ASSESSMENT_INVITATION", "INTERVIEW_INVITATION", "GD_INVITATION",
            "ADDITIONAL_INFO_REQUESTED", "OFFER",
        }
        deadline = event.get("deadline") or None
        meeting_url = event.get("meeting_url") or None
        event_dt = event.get("event_datetime") or None
        venue = event.get("venue") or None

        subject = f"JOBHUNTER AI — {company} | {job_title} | {stage_label}"
        lines: list[str] = []
        if deadline or meeting_url:
            lines.append("=== IMPORTANT ACTION DETAILS ===")
            if deadline:
                lines.append(f"DEADLINE: {deadline}")
            if meeting_url:
                lines.append(f"MEETING / ASSESSMENT LINK: {meeting_url}")
            lines.append("")
        lines.extend([
            f"Company: {company}",
            f"Job Title: {job_title}",
            f"Previous Status: {prev_status}",
            f"New Status: {stage_label} ({new_status})",
            f"Date/Time Detected: {detected_at}",
            f"Source of Update: {source}",
            f"Employer Sender: {event.get('sender', 'N/A')}",
            f"Email Subject / Message: {event.get('subject', 'N/A')}",
            f"Application URL: {event.get('application_url') or 'N/A'}",
            f"Assessment/Interview Date & Time: {event_dt or 'Unknown'}",
            f"Venue / Location: {venue or 'N/A'}",
            f"Deadline: {deadline or 'Not specified'}",
            f"Required Next Action: {event.get('next_action') or 'Review employer message'}",
            f"Human Intervention Required: {'YES' if human_req else 'No'}",
        ])
        body = "\n".join(lines) + "\n"
        return self.send_notification(
            notification_key=f"employer_event:{gid}",
            application_id=event.get("application_id"),
            notification_type=etype,
            subject=subject,
            body=body,
            company=company,
            job_title=job_title,
            previous_status=prev_status,
            new_status=new_status,
            dry_run=dry_run,
        )

    def list_notifications(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM notification_queue ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            out = [dict(r) for r in rows]
            seen = {r["notification_key"] for r in out}
            # Include legacy notification_log rows if not mirrored yet
            for r in conn.execute("SELECT * FROM notification_log ORDER BY sent_at DESC LIMIT ?", (limit,)).fetchall():
                if r["notification_key"] not in seen:
                    out.append({
                        "notification_key": r["notification_key"],
                        "application_id": r["application_id"],
                        "notification_type": r["notification_type"],
                        "company": "",
                        "job_title": "",
                        "previous_status": "",
                        "new_status": r["notification_type"],
                        "subject": r["subject"],
                        "delivery_status": "SENT",
                        "attempts": 1,
                        "gmail_message_id": r["gmail_message_id"],
                        "last_error": None,
                        "sent_at": r["sent_at"],
                        "created_at": r["sent_at"],
                    })
        return out
