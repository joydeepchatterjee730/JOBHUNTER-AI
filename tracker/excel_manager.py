from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from database.db import Database


class ExcelTrackerManager:
    """Maintains a single persistent 6-sheet Excel tracker synchronized from SQLite."""

    def __init__(self, db: Database, workbook_path: Path) -> None:
        self.db = db
        self.workbook_path = Path(workbook_path)
        self.workbook_path.parent.mkdir(parents=True, exist_ok=True)

    def _style_header(self, ws: Any, ncols: int) -> None:
        fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
        font = Font(color="FFFFFF", bold=True, size=10)
        for col in range(1, ncols + 1):
            cell = ws.cell(row=1, column=col)
            cell.fill = fill
            cell.font = font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(max(1, ncols))}{max(1, ws.max_row)}"

    def _auto_widths(self, ws: Any, max_width: int = 44) -> None:
        for col_idx in range(1, ws.max_column + 1):
            max_len = 12
            for row_idx in range(1, min(ws.max_row + 1, 200)):
                val = ws.cell(row=row_idx, column=col_idx).value
                if val is not None:
                    max_len = max(max_len, min(max_width, len(str(val)) + 2))
            ws.column_dimensions[get_column_letter(col_idx)].width = max_len

    def _reset_sheet(self, wb: Workbook, title: str, headers: list[str]) -> Any:
        if title in wb.sheetnames:
            ws = wb[title]
            ws.delete_rows(1, ws.max_row)
        else:
            ws = wb.create_sheet(title=title)
        ws.append(headers)
        return ws

    def sync(self) -> Path:
        if self.workbook_path.exists():
            wb = load_workbook(str(self.workbook_path))
        else:
            wb = Workbook()
            if "Sheet" in wb.sheetnames:
                wb.remove(wb["Sheet"])

        # Sheet 0 — Application Overview (executive snapshot required for 6-hour reports)
        from core.statuses import effective_humanization_status

        an_ov = self.db.get_analytics()
        ws_ov = self._reset_sheet(wb, "Application Overview", ["Metric", "Value"])
        ov_rows = [
            ("Total Discovered Jobs", an_ov["total_jobs_discovered"]),
            ("Score-Eligible Jobs (job_scores.eligible=1)", an_ov["score_eligible_total"]),
            ("Ineligible / Excluded Jobs (NOT_ELIGIBLE)", an_ov["apps_not_eligible"]),
            ("Eligible Unprepared Queue (ELIGIBLE)", an_ov["eligible_jobs"]),
            ("Rejected Low-Fit Applications (REJECTED)", an_ov["apps_rejected"]),
            ("Prepared / Validated Applications", an_ov["apps_prepared"]),
            ("Applications Sent by Email (EMAIL_SENT — not ATS-confirmed)", an_ov["apps_email_sent"]),
            ("ATS-Confirmed Applications (APPLIED)", an_ov["apps_verified"]),
            ("Applications Under Review", an_ov["by_status"].get("UNDER_REVIEW", 0)),
            ("Applications Shortlisted", an_ov["by_status"].get("SHORTLISTED", 0)),
            ("Assessments Scheduled", an_ov["by_status"].get("ASSESSMENT_SCHEDULED", 0)),
            ("Interviews Scheduled", an_ov["by_status"].get("INTERVIEW_SCHEDULED", 0)),
            ("Group Discussions Scheduled", an_ov["by_status"].get("GD_SCHEDULED", 0)),
            ("Offers Received", an_ov["by_status"].get("OFFER_RECEIVED", 0)),
            ("Pending Human Checkpoints", an_ov["apps_pending_user"]),
            ("Pending Clever Humanization Items", an_ov["humanization_pending"]),
            ("Closed Applications", an_ov["apps_closed"]),
            ("Failed Applications", an_ov["apps_failed"]),
        ]
        for lbl, val in ov_rows:
            ws_ov.append([lbl, val])
        self._style_header(ws_ov, 2)
        self._auto_widths(ws_ov)

        # Sheet 1 — Applications (with effective humanization status + monitoring columns)

        app_headers = [
            "Application ID", "Company", "Job Title", "Category", "Source",
            "Job URL", "Application URL", "Location", "Work Mode", "Employment Type",
            "Salary", "Experience Requirement", "Job Posting Date", "Discovery Date",
            "Match Score", "Eligibility", "Matched Skills", "Missing Skills",
            "Resume File", "Cover Letter File", "Clever Humanization Status",
            "Application Date", "Application Status", "Submission Verification",
            "Confirmation Reference", "Follow-up Date", "Notes",
            "Last Monitoring Timestamp", "Latest Employer Update",
            "Assessment Status", "Interview Status", "GD Status",
            "Interview Date/Time", "Venue", "Meeting URL", "Deadline", "Next Action",
        ]
        ws_apps = self._reset_sheet(wb, "Applications", app_headers)
        apps = self.db.list_applications()
        mon_by_app: dict[str, dict[str, Any]] = {}
        try:
            with self.db.transaction() as conn:
                for mr in conn.execute("SELECT * FROM application_monitoring").fetchall():
                    mon_by_app[str(mr["application_id"])] = dict(mr)
        except Exception:
            mon_by_app = {}
        for a in apps:
            matched = ", ".join(json.loads(a.get("matched_skills_json") or "[]"))
            missing = ", ".join(json.loads(a.get("missing_mandatory_json") or "[]"))
            elig = "Eligible" if a.get("eligible") == 1 else ("Not Eligible" if a.get("eligible") == 0 else "Pending")
            ver = "VERIFIED" if a.get("submission_verified") == 1 else "NOT_VERIFIED"
            mon = mon_by_app.get(str(a.get("application_id") or ""), {})
            eff_hum = effective_humanization_status(a.get("status"), a.get("humanization_status"))
            ws_apps.append([
                a.get("application_id"), a.get("company"), a.get("title"), a.get("category"),
                a.get("source_name"), a.get("original_url"), a.get("application_url"),
                a.get("location"), a.get("work_mode"), a.get("employment_type"),
                a.get("salary"), a.get("experience_requirement"), a.get("posting_date"),
                a.get("discovery_date"), a.get("overall_score"), elig, matched, missing,
                a.get("resume_pdf_path"), a.get("cover_letter_path"),
                eff_hum, a.get("application_date"), a.get("status"),
                ver, a.get("confirmation_reference"), a.get("follow_up_date"),
                a.get("notes") or a.get("last_error") or "",
                mon.get("last_checked_at") or mon.get("last_portal_checked_at") or "",
                mon.get("latest_employer_update") or "",
                mon.get("assessment_status") or "",
                mon.get("interview_status") or "",
                mon.get("gd_status") or "",
                mon.get("interview_datetime") or "",
                mon.get("venue") or "",
                mon.get("meeting_url") or "",
                mon.get("deadline") or "",
                mon.get("next_action") or "",
            ])
        self._style_header(ws_apps, len(app_headers))
        self._auto_widths(ws_apps)

        # Sheet 2 — Discovered Jobs
        job_headers = [
            "Job ID", "Company", "Job Title", "Category", "Source", "ATS",
            "Location", "Work Mode", "Employment Type", "Experience", "Salary",
            "Posting Date", "Posting Date Source", "Discovery Date", "JD Version",
            "Match Score", "Classification", "Eligible", "App Status", "Job URL",
        ]
        ws_jobs = self._reset_sheet(wb, "Discovered Jobs", job_headers)
        for j in self.db.list_jobs(limit=2000):
            elig = "Yes" if j.get("eligible") == 1 else ("No" if j.get("eligible") == 0 else "Pending")
            ws_jobs.append([
                j.get("job_id"), j.get("company"), j.get("title"), j.get("category"),
                j.get("source_name"), j.get("ats_platform"), j.get("location"),
                j.get("work_mode"), j.get("employment_type"), j.get("experience_requirement"),
                j.get("salary"), j.get("posting_date"), j.get("posting_date_source"),
                j.get("discovery_date"), j.get("jd_version"), j.get("overall_score"),
                j.get("classification"), elig, j.get("app_status"), j.get("original_url"),
            ])
        self._style_header(ws_jobs, len(job_headers))
        self._auto_widths(ws_jobs)

        # Sheet 3 — Application History
        hist_headers = ["Timestamp", "Application ID", "Company", "Role", "Event", "From Status", "To Status", "Details"]
        ws_hist = self._reset_sheet(wb, "Application History", hist_headers)
        for ev in self.db.list_application_events(limit=2000):
            ws_hist.append([
                ev.get("created_at"), ev.get("application_id"), ev.get("company"), ev.get("title"),
                ev.get("event_type"), ev.get("from_status"), ev.get("to_status"), ev.get("details"),
            ])
        self._style_header(ws_hist, len(hist_headers))
        self._auto_widths(ws_hist)

        # Sheet 4 — Resume Versions
        res_headers = ["Resume ID", "Job ID", "Company", "Role", "ATS Score", "Validation Passed", "Provider", "DOCX Path", "PDF Path", "Created At"]
        ws_res = self._reset_sheet(wb, "Resume Versions", res_headers)
        for r in self.db.list_resume_versions():
            ws_res.append([
                r.get("resume_id"), r.get("job_id"), r.get("company"), r.get("role"),
                r.get("ats_score"), "PASS" if r.get("validation_passed") else "FAIL",
                r.get("source_provider"), r.get("docx_path"), r.get("pdf_path"), r.get("created_at"),
            ])
        self._style_header(ws_res, len(res_headers))
        self._auto_widths(ws_res)

        # Sheet 5 — Interview Tracker
        int_headers = ["Interview ID", "Application ID", "Company", "Role", "Round", "Date", "Result", "Notes"]
        ws_int = self._reset_sheet(wb, "Interview Tracker", int_headers)
        for it in self.db.list_interviews():
            ws_int.append([
                it.get("interview_id"), it.get("application_id"), it.get("company"), it.get("role"),
                it.get("round_name"), it.get("interview_date"), it.get("result"), it.get("notes"),
            ])
        self._style_header(ws_int, len(int_headers))
        self._auto_widths(ws_int)

        # Sheet 6 — Analytics
        an = self.db.get_analytics()
        ws_an = self._reset_sheet(wb, "Analytics", ["Metric", "Value"])
        metrics = [
            ("Total Jobs Discovered", an["total_jobs_discovered"]),
            ("Unique Jobs (Deduplicated)", an["unique_jobs"]),
            ("Eligible Jobs", an["eligible_jobs"]),
            ("Rejected / Not Eligible Jobs", an["rejected_jobs"]),
            ("Applications Prepared", an["apps_prepared"]),
            ("Verified Submissions (APPLIED)", an["apps_verified"]),
            ("Failed Applications", an["apps_failed"]),
            ("Pending User Input", an["apps_pending_user"]),
            ("Pending Clever Humanization", an["humanization_pending"]),
            ("Interview Invitations", an["interviews"]),
            ("Application Conversion Rate (%)", an["conversion_rate_applied"]),
        ]
        for label, val in metrics:
            ws_an.append([label, val])
        ws_an.append(["", ""])
        ws_an.append(["Breakdown by Source", "Count"])
        for src, cnt in an["by_source"].items():
            ws_an.append([src, cnt])
        ws_an.append(["", ""])
        ws_an.append(["Breakdown by Category", "Count"])
        for cat, cnt in an["by_category"].items():
            ws_an.append([cat, cnt])
        self._style_header(ws_an, 2)
        self._auto_widths(ws_an)

        # Sheet 7 — Notification History (persistent delivery + retry audit log)
        notif_headers = [
            "Notification Key", "Application ID", "Company", "Role", "Type",
            "Previous Status", "New Status", "Subject", "Delivery Status",
            "Attempts", "Gmail Message ID", "Last Error", "Sent At", "Created At",
        ]
        ws_notif = self._reset_sheet(wb, "Notification History", notif_headers)
        try:
            from application_engine.notifications import CandidateNotifier

            for n in CandidateNotifier(self.db, None, "").list_notifications(limit=1000):
                ws_notif.append([
                    n.get("notification_key"), n.get("application_id"), n.get("company"),
                    n.get("job_title"), n.get("notification_type"), n.get("previous_status"),
                    n.get("new_status"), n.get("subject"), n.get("delivery_status"),
                    n.get("attempts"), n.get("gmail_message_id"), n.get("last_error") or "",
                    n.get("sent_at") or "", n.get("created_at") or "",
                ])
        except Exception:
            pass
        self._style_header(ws_notif, len(notif_headers))
        self._auto_widths(ws_notif)

        # Atomic save so concurrent readers never observe a half-written corrupt workbook
        import os

        tmp_path = self.workbook_path.with_suffix(".tmp.xlsx")
        wb.save(str(tmp_path))
        os.replace(str(tmp_path), str(self.workbook_path))
        return self.workbook_path
