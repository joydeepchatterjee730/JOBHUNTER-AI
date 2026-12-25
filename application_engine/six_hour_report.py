from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from core.utils import utc_now_iso
from database.db import Database
from tracker.excel_manager import ExcelTrackerManager

try:
    from zoneinfo import ZoneInfo

    IST_TZ = ZoneInfo("Asia/Kolkata")
except Exception:  # pragma: no cover - Windows minimal tz fallback
    IST_TZ = timezone(timedelta(hours=5, minutes=30), name="IST")

REQUIRED_SHEETS = {
    "Application Overview",
    "Applications",
    "Discovered Jobs",
    "Application History",
    "Resume Versions",
    "Interview Tracker",
    "Analytics",
    "Notification History",
}

XLSX_MIME = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def current_six_hour_window_ist(now_utc: datetime | None = None) -> tuple[str, datetime, datetime]:
    """Return (window_key, period_start_ist, period_end_ist) aligned to 00:00/06:00/12:00/18:00 IST."""
    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(IST_TZ)
    bucket_hour = (now_ist.hour // 6) * 6
    end_ist = now_ist.replace(hour=bucket_hour, minute=0, second=0, microsecond=0)
    # Report covers the 6 hours ending at the current boundary (or up to now if forced mid-window)
    start_ist = end_ist - timedelta(hours=6)
    window_key = end_ist.strftime("%Y-%m-%d_%H_IST")
    return window_key, start_ist, now_ist


def validate_workbook(path: Path) -> tuple[bool, list[str], dict[str, int]]:
    """Independently reopen the Excel workbook via OpenPyXL and verify all 8 required sheets."""
    if not path.exists():
        return False, [f"Workbook missing: {path}"], {}
    if path.stat().st_size < 1024:
        return False, [f"Workbook too small ({path.stat().st_size} bytes)"], {}
    issues: list[str] = []
    sheet_counts: dict[str, int] = {}
    try:
        wb = load_workbook(str(path), read_only=True)
        try:
            names = set(wb.sheetnames)
            for req in sorted(REQUIRED_SHEETS):
                if req not in names:
                    issues.append(f"Missing required sheet: {req}")
            for n in wb.sheetnames:
                sheet_counts[n] = int(wb[n].max_row or 0)
        finally:
            wb.close()
    except Exception as exc:
        return False, [f"OpenPyXL reopen failed: {type(exc).__name__}: {exc}"], {}
    return len(issues) == 0, issues, sheet_counts


class SixHourReportGenerator:
    """Generates, validates, attaches, and emails the six-hour Job_Application_Tracker.xlsx report."""

    def __init__(
        self,
        db: Database,
        tracker_path: Path,
        gmail_client: Any,
        recipient_email: str,
    ) -> None:
        self.db = db
        self.tracker_path = Path(tracker_path)
        self.gmail = gmail_client
        self.recipient_email = recipient_email

    def _window_already_sent(self, window_key: str) -> bool:
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT delivery_status FROM report_runs WHERE window_key = ?", (window_key,)
            ).fetchone()
            return bool(row and row["delivery_status"] == "ACCEPTED_BY_GMAIL")

    def _build_summary_body(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
        an: dict[str, Any],
        sheet_counts: dict[str, int],
        is_test: bool,
    ) -> str:
        p_start_utc = period_start.astimezone(timezone.utc).isoformat(timespec="seconds")
        with self.db.transaction() as conn:
            jobs_in_window = int(
                conn.execute(
                    "SELECT COUNT(*) FROM discovered_jobs WHERE discovery_date >= ?",
                    (p_start_utc,),
                ).fetchone()[0]
            )
            submitted_in_window = int(
                conn.execute(
                    "SELECT COUNT(*) FROM applications WHERE status IN ('APPLIED','EMAIL_SENT','DELIVERY_CONFIRMED') AND application_date >= ?",
                    (p_start_utc,),
                ).fetchone()[0]
            )
            recent_events = int(
                conn.execute(
                    "SELECT COUNT(*) FROM processed_emails WHERE event_type NOT IN ('IRRELEVANT', 'OUTGOING_MESSAGE') AND processed_at >= ?",
                    (p_start_utc,),
                ).fetchone()[0]
            )
            suppressed_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM notification_queue WHERE delivery_status = 'SUPPRESSED_BY_POLICY' AND created_at >= ?",
                    (p_start_utc,),
                ).fetchone()[0]
            )
            failed_sources = [
                f"{r['source_name']}: {r['error_message'] or 'FAILED'}"
                for r in conn.execute(
                    "SELECT source_name, error_message FROM source_sync_states WHERE last_status = 'FAILED'"
                ).fetchall()
            ]
            upcoming = conn.execute(
                """
                SELECT event_type, subject, deadline, event_datetime, meeting_url
                FROM processed_emails
                WHERE event_type IN ('ASSESSMENT_INVITATION', 'INTERVIEW_INVITATION', 'GD_INVITATION', 'ADDITIONAL_INFO_REQUESTED')
                ORDER BY processed_at DESC LIMIT 8
                """
            ).fetchall()

        up_lines = [
            f"  - [{u['event_type']}] {u['subject']} | Deadline: {u['deadline'] or 'Unknown'} | Date/Time: {u['event_datetime'] or 'Time unknown'} | Link: {u['meeting_url'] or 'N/A'}"
            for u in upcoming
        ] or ["  - None currently recorded."]
        fail_lines = [f"  - {x}" for x in failed_sources] or ["  - None."]
        header_note = "[TEST REPORT — CONTROLLED VERIFICATION]\n\n" if is_test else ""
        no_change_note = (
            "\nNote: No material new job discoveries, submissions, or employer events occurred during this reporting period.\n"
            if (jobs_in_window == 0 and submitted_in_window == 0 and recent_events == 0)
            else ""
        )

        return (
            f"{header_note}"
            f"JOBHUNTER AI — Six-Hour Recruitment & Application Report (Asia/Kolkata)\n"
            f"Reporting Period: {period_start.strftime('%Y-%m-%d %H:%M %Z')} → {period_end.strftime('%Y-%m-%d %H:%M %Z')}\n"
            f"{no_change_note}\n"
            f"=== WINDOW ACTIVITY SUMMARY ===\n"
            f"Jobs Discovered (Window): {jobs_in_window}\n"
            f"Applications Submitted (Window): {submitted_in_window}\n"
            f"New Recruitment Events (Window): {recent_events}\n"
            f"Routine Emails Suppressed into Tracker (Window): {suppressed_count}\n"
            f"\n=== OVERALL PIPELINE SUMMARY ===\n"
            f"Total Discovered Jobs: {an['total_jobs_discovered']}\n"
            f"Score-Eligible Jobs: {an['score_eligible_total']}\n"
            f"Ineligible (Excluded): {an['apps_not_eligible']}\n"
            f"Rejected (Low Fit Score): {an['apps_rejected']}\n"
            f"Prepared / Validated: {an['apps_prepared']}\n"
            f"Email Sent (EMAIL_SENT — not ATS-confirmed): {an['apps_email_sent']}\n"
            f"ATS-Confirmed (APPLIED): {an['apps_verified']}\n"
            f"Pending Human Checkpoints: {an['apps_pending_user']}\n"
            f"Pending Clever Humanization: {an['humanization_pending']}\n"
            f"Interviews / Assessments Recorded: {an['interviews']}\n"
            f"\n=== UPCOMING INTERVIEWS / ASSESSMENTS / DEADLINES ===\n"
            + "\n".join(up_lines)
            + "\n\n=== MONITORING / SOURCE FAILURES ===\n"
            + "\n".join(fail_lines)
            + "\n\n=== ATTACHED WORKBOOK VERIFICATION ===\n"
            f"File: {self.tracker_path.name} ({self.tracker_path.stat().st_size} bytes)\n"
            f"Sheets Verified: {', '.join(f'{k} ({v} rows)' for k, v in sheet_counts.items())}\n"
            f"\nNote: Gmail API HTTP 200 acceptance confirms Gmail accepted this message, not downstream mailbox delivery.\n"
        )

    def generate_and_send(
        self,
        *,
        dry_run: bool = False,
        force: bool = False,
        is_test: bool = False,
        window_key_override: str | None = None,
    ) -> dict[str, Any]:
        window_key, start_ist, end_ist = current_six_hour_window_ist()
        if window_key_override:
            window_key = window_key_override
        if not force and not dry_run and not is_test and self._window_already_sent(window_key):
            return {"sent": False, "status": "DUPLICATE_WINDOW_SKIPPED", "window_key": window_key}

        # 1. Atomically sync SQLite -> Excel tracker
        ExcelTrackerManager(self.db, self.tracker_path).sync()

        # 2. Independently reopen and validate all 8 required sheets
        valid, issues, sheet_counts = validate_workbook(self.tracker_path)
        if not valid:
            return {
                "sent": False,
                "status": "WORKBOOK_INVALID",
                "window_key": window_key,
                "issues": issues,
            }

        an = self.db.get_analytics()
        ts_label = end_ist.strftime("%Y-%m-%d %H:%M IST")
        prefix = "[TEST] " if is_test else ""
        subject = f"{prefix}[JOBHUNTER AI REPORT] Job Search & Application Progress — {ts_label}"
        body = self._build_summary_body(
            period_start=start_ist,
            period_end=end_ist,
            an=an,
            sheet_counts=sheet_counts,
            is_test=is_test,
        )
        size_bytes = self.tracker_path.stat().st_size

        if dry_run:
            return {
                "sent": False,
                "status": "DRY_RUN_READY",
                "window_key": window_key,
                "subject": subject,
                "workbook_path": str(self.tracker_path),
                "workbook_valid": True,
                "workbook_size_bytes": size_bytes,
                "sheet_counts": sheet_counts,
                "body_preview": body[:600],
            }

        msg = EmailMessage()
        msg["To"] = self.recipient_email
        msg["From"] = self.recipient_email
        msg["Subject"] = subject
        msg.set_content(body)
        msg.add_attachment(
            self.tracker_path.read_bytes(),
            maintype=XLSX_MIME[0],
            subtype=XLSX_MIME[1],
            filename=self.tracker_path.name,
        )

        try:
            res = self.gmail.send_mime_message(msg, is_self_test=False)
        except Exception as exc:
            res = {"sent": False, "error": f"{type(exc).__name__}: {exc}"}

        now = utc_now_iso()
        report_id = f"rpt_{uuid.uuid4().hex[:10]}"
        if res.get("sent"):
            gid = res.get("gmail_message_id")
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO report_runs (
                        report_id, window_key, period_start_ist, period_end_ist, recipient,
                        subject, workbook_path, workbook_valid, workbook_size_bytes,
                        gmail_message_id, delivery_status, attempts, last_error, created_at, sent_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, 'ACCEPTED_BY_GMAIL', 1, NULL, ?, ?, ?)
                    ON CONFLICT(window_key) DO UPDATE SET
                        subject=excluded.subject,
                        workbook_size_bytes=excluded.workbook_size_bytes,
                        gmail_message_id=excluded.gmail_message_id,
                        delivery_status='ACCEPTED_BY_GMAIL',
                        attempts=report_runs.attempts + 1,
                        last_error=NULL,
                        sent_at=excluded.sent_at,
                        updated_at=excluded.updated_at
                    """,
                    (
                        report_id, window_key, start_ist.isoformat(), end_ist.isoformat(),
                        self.recipient_email, subject, str(self.tracker_path), size_bytes,
                        gid, now, now, now,
                    ),
                )
            return {
                "sent": True,
                "status": "ACCEPTED_BY_GMAIL",
                "window_key": window_key,
                "gmail_message_id": gid,
                "subject": subject,
                "workbook_path": str(self.tracker_path),
                "workbook_size_bytes": size_bytes,
                "sheet_counts": sheet_counts,
            }

        err_msg = str(res.get("error") or "Unknown Gmail send error")
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO report_runs (
                    report_id, window_key, period_start_ist, period_end_ist, recipient,
                    subject, workbook_path, workbook_valid, workbook_size_bytes,
                    gmail_message_id, delivery_status, attempts, last_error, created_at, sent_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, NULL, 'PENDING_RETRY', 1, ?, ?, NULL, ?)
                ON CONFLICT(window_key) DO UPDATE SET
                    delivery_status='PENDING_RETRY',
                    attempts=report_runs.attempts + 1,
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at
                """,
                (
                    report_id, window_key, start_ist.isoformat(), end_ist.isoformat(),
                    self.recipient_email, subject, str(self.tracker_path), size_bytes,
                    err_msg, now, now,
                ),
            )
        return {
            "sent": False,
            "status": "PENDING_RETRY",
            "window_key": window_key,
            "error": err_msg,
        }
