from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from core.statuses import EVENT_TO_LIFECYCLE_STAGE
from database.db import Database

# All 13 requested filter buckets in My Applications
FILTER_BUCKETS: dict[str, set[str]] = {
    "applied": {"APPLIED"},
    "email_sent": {"EMAIL_SENT", "DELIVERY_CONFIRMED"},
    "application_received": {"APPLICATION_RECEIVED"},
    "under_review": {"UNDER_REVIEW"},
    "shortlisted": {"SHORTLISTED"},
    "assessment": {"ASSESSMENT_SCHEDULED"},
    "interview": {"INTERVIEW_SCHEDULED"},
    "gd": {"GD_SCHEDULED"},
    "offer": {"OFFER_RECEIVED"},
    "rejected": {"REJECTED"},
    "withdrawn": {"WITHDRAWN"},
    "awaiting_human_action": {"AWAITING_USER_INPUT", "PAUSED_FOR_HUMAN_ACTION", "ADDITIONAL_INFO_REQUESTED"},
    "closed": {"CLOSED", "EXPIRED"},
}

_ISO_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[T\s](\d{2}:\d{2}))?")


def _parse_event_sort_key(raw: str | None) -> tuple[int, str, bool]:
    """Return (has_date_rank, iso_date_str, has_time)."""
    if not raw:
        return (1, "9999-12-31", False)
    s = str(raw).strip()
    m = _ISO_DATE_RE.search(s)
    if m:
        return (0, m.group(1), bool(m.group(2)))
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%d/%m/%Y", "%m/%d/%Y", "%d %b %Y", "%d %B %Y"):
        try:
            dt = datetime.strptime(s[:24].strip(), fmt)
            return (0, dt.strftime("%Y-%m-%d"), bool(re.search(r"\d{1,2}:\d{2}", s)))
        except ValueError:
            continue
    return (1, "9999-12-31", bool(re.search(r"\d{1,2}:\d{2}", s)))


def _derive_effective_stage(app: dict[str, Any], mon: dict[str, Any] | None) -> str:
    """Display the highest verified recruitment stage without mutating EMAIL_SENT vs APPLIED distinction."""
    st = str(app.get("status") or "")
    if st == "APPLIED" and app.get("submission_verified"):
        return "Submitted — ATS-confirmed"
    if st == "EMAIL_SENT":
        upd = str((mon or {}).get("latest_employer_update") or "")
        if upd.startswith("UNDER_REVIEW"):
            return "Email Sent (Employer Reply: Under Review)"
        return "Email Sent (Awaiting Employer Confirmation)"
    mapping = {
        "APPLICATION_RECEIVED": "Application Received",
        "UNDER_REVIEW": "Under Review",
        "SHORTLISTED": "Shortlisted",
        "ASSESSMENT_SCHEDULED": "Assessment / Coding Test",
        "INTERVIEW_SCHEDULED": "Interview Scheduled",
        "GD_SCHEDULED": "Group Discussion Scheduled",
        "ADDITIONAL_INFO_REQUESTED": "Additional Information Requested",
        "OFFER_RECEIVED": "Offer Received / Selected",
        "REJECTED": "Rejected",
        "WITHDRAWN": "Withdrawn",
        "CLOSED": "Closed",
        "EXPIRED": "Closed",
        "AWAITING_USER_INPUT": "Awaiting Human Action",
        "PAUSED_FOR_HUMAN_ACTION": "Awaiting Human Action",
        "PREPARED": "Prepared",
        "CONTENT_VALIDATED": "Prepared",
        "WAITING_FOR_CLEVER": "Prepared",
        "ELIGIBLE": "Eligible",
        "NOT_ELIGIBLE": "Not Eligible",
    }
    return mapping.get(st, st)


class LifecycleManager:
    """Read models for My Applications, Chronological Activity Timeline, and Upcoming Events."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def list_my_applications(self, *, filter_stage: str = "all", include_non_eligible: bool = False) -> dict[str, Any]:
        with self.db.transaction() as conn:
            mon_map = {
                str(r["application_id"]): dict(r)
                for r in conn.execute("SELECT * FROM application_monitoring").fetchall()
            }
            ev_count_map = {
                str(r["application_id"]): int(r["c"])
                for r in conn.execute(
                    "SELECT application_id, COUNT(*) c FROM recruitment_events GROUP BY application_id"
                ).fetchall()
            }
        all_apps = self.db.list_applications()
        items: list[dict[str, Any]] = []
        bucket_counts: dict[str, int] = {k: 0 for k in FILTER_BUCKETS}

        for a in all_apps:
            st = str(a.get("status") or "")
            mon = mon_map.get(str(a["application_id"])) or {}
            # Count into all matching filter buckets (e.g., Dreamshift is EMAIL_SENT + has employer UNDER_REVIEW update!)
            for bname, bset in FILTER_BUCKETS.items():
                if st in bset:
                    bucket_counts[bname] += 1
                elif bname == "under_review" and str(mon.get("latest_employer_update") or "").startswith("UNDER_REVIEW"):
                    bucket_counts[bname] += 1

            if not include_non_eligible and st == "NOT_ELIGIBLE" and filter_stage == "all":
                continue
            if filter_stage != "all" and filter_stage in FILTER_BUCKETS:
                allowed = FILTER_BUCKETS[filter_stage]
                matches_mon_ur = (
                    filter_stage == "under_review"
                    and str(mon.get("latest_employer_update") or "").startswith("UNDER_REVIEW")
                )
                if st not in allowed and not matches_mon_ur:
                    continue

            next_action = str(mon.get("next_action") or "").strip()
            if not next_action:
                if st in {"AWAITING_USER_INPUT", "PAUSED_FOR_HUMAN_ACTION"}:
                    next_action = str(a.get("last_error") or "Complete human checkpoint")[:140]
                elif st == "EMAIL_SENT":
                    next_action = "Monitor Gmail for employer confirmation / reply"
                elif st == "APPLIED":
                    next_action = "Monitor Gmail & portal for next stage"
                elif st in {"PREPARED", "CONTENT_VALIDATED"}:
                    next_action = "Ready for batch review / submission"
                else:
                    next_action = "-"

            items.append({
                "application_id": a["application_id"],
                "company": a.get("company"),
                "title": a.get("title"),
                "location": a.get("location"),
                "application_date": a.get("application_date") or "",
                "source_name": a.get("source_name"),
                "ats_platform": a.get("ats_platform"),
                "application_channel": a.get("application_channel") or a.get("ats_platform"),
                "status": st,
                "lifecycle_stage": _derive_effective_stage(a, mon),
                "submission_verified": bool(a.get("submission_verified")),
                "confirmation_reference": a.get("confirmation_reference"),
                "latest_status_update": mon.get("last_checked_at") or mon.get("updated_at") or a.get("updated_at"),
                "resume_pdf_path": a.get("resume_pdf_path"),
                "cover_letter_path": a.get("cover_letter_path"),
                "application_url": a.get("application_url") or a.get("original_url"),
                "overall_score": a.get("overall_score"),
                "next_action": next_action,
                "assessment_status": mon.get("assessment_status") or "",
                "interview_status": mon.get("interview_status") or "",
                "interview_datetime": mon.get("interview_datetime") or "",
                "deadline": mon.get("deadline") or "",
                "meeting_url": mon.get("meeting_url") or "",
                "latest_employer_update": mon.get("latest_employer_update") or "",
                "verified_events_count": ev_count_map.get(str(a["application_id"]), 0),
            })

        return {
            "filter": filter_stage,
            "total_matching": len(items),
            "bucket_counts": bucket_counts,
            "applications": items,
        }

    def get_application_timeline(self, application_id: str) -> dict[str, Any]:
        app = self.db.get_application(application_id)
        if not app:
            return {"ok": False, "error": "APPLICATION_NOT_FOUND"}
        job = self.db.get_job(app["job_id"]) or {}
        timeline: list[dict[str, Any]] = []

        with self.db.transaction() as conn:
            # 1. Status / system events
            for r in conn.execute(
                "SELECT * FROM application_events WHERE application_id = ? ORDER BY created_at ASC",
                (application_id,),
            ).fetchall():
                timeline.append({
                    "kind": "actual_event",
                    "timestamp": r["created_at"],
                    "title": f"{r['event_type']}: {r['from_status'] or '-'} → {r['to_status'] or '-'}",
                    "details": r["details"] or "",
                    "evidence_source": "application_events",
                })
            # 2. Verified Gmail / recruitment lifecycle events
            for r in conn.execute(
                "SELECT * FROM processed_emails WHERE application_id = ? AND event_type != 'IRRELEVANT' ORDER BY processed_at ASC",
                (application_id,),
            ).fetchall():
                timeline.append({
                    "kind": "verified_employer_event",
                    "timestamp": r["received_at"] or r["processed_at"],
                    "title": f"{EVENT_TO_LIFECYCLE_STAGE.get(r['event_type'], r['event_type'])}: {r['subject']}",
                    "details": f"From: {r['sender']} | Deadline: {r['deadline'] or 'N/A'} | Link: {r['meeting_url'] or 'N/A'}",
                    "evidence_source": f"gmail:{r['gmail_message_id']}",
                })
            # 3. Submission evidence
            for r in conn.execute(
                "SELECT * FROM submission_evidence WHERE application_id = ? ORDER BY captured_at ASC",
                (application_id,),
            ).fetchall():
                timeline.append({
                    "kind": "submission_evidence",
                    "timestamp": r["captured_at"],
                    "title": f"Evidence ({r['evidence_type']})",
                    "details": r["value"] or "",
                    "evidence_source": "submission_evidence",
                })
            mon = conn.execute(
                "SELECT * FROM application_monitoring WHERE application_id = ?", (application_id,)
            ).fetchone()

        # 4. Clearly distinguished pending action (never mixed into actual events!)
        pending_actions: list[dict[str, Any]] = []
        if app.get("status") in {"AWAITING_USER_INPUT", "PAUSED_FOR_HUMAN_ACTION"}:
            pending_actions.append({
                "kind": "pending_action",
                "title": "Human Checkpoint Required",
                "details": str(app.get("last_error") or "Complete required fields/CAPTCHA"),
                "deadline": None,
            })
        if mon and mon["next_action"] and mon["next_action"] not in {"", "Monitor for next update"}:
            pending_actions.append({
                "kind": "pending_action",
                "title": str(mon["next_action"]),
                "details": f"Deadline: {mon['deadline'] or 'Unknown'} | Link: {mon['meeting_url'] or 'N/A'}",
                "deadline": mon["deadline"],
            })

        return {
            "ok": True,
            "application_id": application_id,
            "company": job.get("company"),
            "title": job.get("title"),
            "status": app.get("status"),
            "application_url": job.get("application_url") or job.get("original_url"),
            "events": sorted(timeline, key=lambda x: str(x.get("timestamp") or "")),
            "pending_actions": pending_actions,
        }

    def list_upcoming_events(self) -> dict[str, Any]:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        events: list[dict[str, Any]] = []

        with self.db.transaction() as conn:
            # Verified employer events with deadlines/interviews/assessments/info requests
            rows = conn.execute(
                """
                SELECT p.*, j.company, j.title AS role_title
                FROM processed_emails p
                LEFT JOIN applications a ON a.application_id = p.application_id
                LEFT JOIN discovered_jobs j ON j.job_id = a.job_id
                WHERE p.event_type IN (
                    'ASSESSMENT_INVITATION', 'INTERVIEW_INVITATION', 'GD_INVITATION',
                    'ADDITIONAL_INFO_REQUESTED', 'OFFER'
                )
                """
            ).fetchall()
            for r in rows:
                raw_date = r["deadline"] or r["event_datetime"] or ""
                has_rank, iso_date, has_time = _parse_event_sort_key(raw_date)
                is_overdue = has_rank == 0 and iso_date < today
                events.append({
                    "category": r["event_type"],
                    "application_id": r["application_id"],
                    "company": r["company"] or str(r["sender"] or "").split("<")[0].strip(),
                    "title": r["role_title"] or r["subject"],
                    "event_date": raw_date or "Date unknown",
                    "event_time": raw_date if has_time else "Time unknown",
                    "sort_key": iso_date,
                    "is_overdue": is_overdue,
                    "meeting_url": r["meeting_url"] or "",
                    "venue": r["venue"] or "",
                    "next_action": r["next_action"] or "Review employer message",
                    "source": f"gmail:{r['gmail_message_id']}",
                })

            # Pending human-action checkpoints (priority India/worldwide)
            cp_rows = conn.execute(
                """
                SELECT a.application_id, a.last_error, j.company, j.title, j.application_url, j.remote_scope
                FROM applications a
                JOIN discovered_jobs j ON j.job_id = a.job_id
                WHERE a.status IN ('AWAITING_USER_INPUT', 'PAUSED_FOR_HUMAN_ACTION')
                  AND j.remote_scope IN ('india_onsite_or_hybrid', 'india_remote', 'worldwide_remote')
                """
            ).fetchall()
            for r in cp_rows:
                events.append({
                    "category": "PENDING_RESPONSE_CHECKPOINT",
                    "application_id": r["application_id"],
                    "company": r["company"],
                    "title": r["title"],
                    "event_date": "No employer deadline",
                    "event_time": "Time unknown",
                    "sort_key": "9999-12-30",
                    "is_overdue": False,
                    "meeting_url": r["application_url"] or "",
                    "venue": "",
                    "next_action": str(r["last_error"] or "Complete human checkpoint")[:140],
                    "source": "human_checkpoint",
                })

        events.sort(key=lambda e: (e["sort_key"], 0 if e["is_overdue"] else 1, str(e.get("company") or "")))
        return {
            "total": len(events),
            "overdue_count": sum(1 for e in events if e["is_overdue"]),
            "events": events,
        }
