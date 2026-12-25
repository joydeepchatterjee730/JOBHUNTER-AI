from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from core.statuses import (
    ApplicationStatus,
    HumanizationStatus,
    NON_ACTIONABLE_APPLICATION_STATUSES,
    PASSED_HUMANIZATION_STATUSES,
    TERMINAL_HUMANIZATION_STATUSES,
)
from core.utils import utc_now_iso
from database.db import Database
from database.models import CandidateProfile
from humanizer.humanization_status import detect_clever_integration_status
from humanizer.humanization_validator import validate_humanized_content

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{3,5}\)?[\s\-]?)\d{3,4}[\s\-]?\d{3,4}\b")
_POSTAL_RE = re.compile(r"\b(?:PIN|ZIP|Postal)?\s*\d{6}\b", re.IGNORECASE)

PRIVACY_NOTICE = (
    "Privacy Notice: Do NOT send personal contact information (phone number, email address, "
    "street/home address, or confidential IDs) to Clever AI Humanizer. "
    "JOBHUNTER AI automatically redacts detected contact identifiers from the copy-ready text below. "
    "By checking the confirmation box, you confirm that the pasted result was genuinely processed "
    "through your official Clever AI Humanizer widget/account."
)


def strip_pii_for_clever(text: str, profile: CandidateProfile | None = None) -> tuple[str, list[str]]:
    """Redact personal identifiers before preparing text for external Clever AI widget submission."""
    cleaned = text or ""
    redactions: list[str] = []

    if profile:
        if profile.email and profile.email in cleaned:
            cleaned = cleaned.replace(profile.email, "[REDACTED_EMAIL]")
            redactions.append("profile_email")
        if profile.phone and profile.phone in cleaned:
            cleaned = cleaned.replace(profile.phone, "[REDACTED_PHONE]")
            redactions.append("profile_phone")
        if profile.location and len(profile.location.strip()) >= 6 and profile.location in cleaned:
            cleaned = cleaned.replace(profile.location, "[REDACTED_ADDRESS]")
            redactions.append("profile_location")

    if _EMAIL_RE.search(cleaned):
        cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
        if "email_regex" not in redactions:
            redactions.append("email_regex")
    if _PHONE_RE.search(cleaned):
        cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
        if "phone_regex" not in redactions:
            redactions.append("phone_regex")
    if _POSTAL_RE.search(cleaned):
        cleaned = _POSTAL_RE.sub("[REDACTED_POSTAL_CODE]", cleaned)
        if "postal_code" not in redactions:
            redactions.append("postal_code")

    return cleaned, redactions


def _extract_widget_config() -> dict[str, Any]:
    """Load optional user-supplied official Clever widget snippet (NEVER scrapes or bypasses origin rules)."""
    snippet_path_raw = os.environ.get("CLEVER_WIDGET_SNIPPET_PATH", "").strip()
    base_status = detect_clever_integration_status()
    widget_html = ""
    widget_loaded = False
    widget_error: str | None = None
    if snippet_path_raw:
        sp = Path(snippet_path_raw)
        if sp.exists() and sp.is_file():
            try:
                content = sp.read_text(encoding="utf-8").strip()
                # Allow only official iframe/script widget markup referencing cleverhumanizer.ai
                if "cleverhumanizer.ai" in content.lower():
                    widget_html = content
                    widget_loaded = True
                else:
                    widget_error = (
                        "Widget snippet file rejected: does not reference cleverhumanizer.ai. "
                        "Supply only the official embed snippet from your Clever account."
                    )
            except OSError as exc:
                widget_error = f"Could not read widget snippet: {exc}"
        else:
            widget_error = f"Configured CLEVER_WIDGET_SNIPPET_PATH not found: {snippet_path_raw}"

    return {
        "integration": base_status,
        "widget_loaded": widget_loaded,
        "widget_html": widget_html,
        "widget_error": widget_error,
        "official_url": "https://cleverhumanizer.ai/",
        "official_api_docs": "https://cleverhumanizer.ai/api",
        "privacy_notice": PRIVACY_NOTICE,
        "branding_note": "Powered by Clever AI Humanizer (official widget/account workflow — preserve branding & fair-use limits).",
        "api_ready_slot": "CleverOfficialAPIClient (activates automatically once official REST API docs + credentials are published).",
    }


class CleverWorkbench:
    """Human-in-the-loop Clever AI Humanization Workbench (no fake rewrites, no private scraping)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def get_widget_config(self) -> dict[str, Any]:
        return _extract_widget_config()

    def reconcile_queue(self) -> dict[str, int]:
        """Move excluded or already-submitted app records out of the active Clever queue cleanly.

        Preserves all original text, documents, and audit history (never deletes records).
        Never modifies Dreamshift's USER_AUTHORIZED_EXCEPTION record or updated_at.
        """
        stats = {"marked_skipped_not_eligible": 0, "marked_skipped_already_submitted": 0}
        excluded_statuses = {
            ApplicationStatus.NOT_ELIGIBLE.value,
            ApplicationStatus.REJECTED.value,
            ApplicationStatus.CLOSED.value,
            ApplicationStatus.EXPIRED.value,
        }
        submitted_statuses = {
            ApplicationStatus.APPLIED.value,
            ApplicationStatus.EMAIL_SENT.value,
            ApplicationStatus.DELIVERY_CONFIRMED.value,
        }
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT h.record_id, h.status AS hum_status, h.content_type, h.application_id,
                       a.status AS app_status
                FROM humanization_records h
                LEFT JOIN applications a ON h.application_id = a.application_id
                WHERE h.content_type != 'application_exception_record'
                  AND h.status IN ('WAITING_FOR_CLEVER', 'CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE', 'GENERATED')
                """
            ).fetchall()
            for r in rows:
                app_st = str(r["app_status"] or "")
                if app_st in excluded_statuses:
                    conn.execute(
                        """
                        UPDATE humanization_records
                        SET status = ?, error_details = ?
                        WHERE record_id = ?
                        """,
                        (
                            HumanizationStatus.SKIPPED_NOT_ELIGIBLE.value,
                            f"Excluded from active Clever queue (application status={app_st}). Original text preserved for audit.",
                            r["record_id"],
                        ),
                    )
                    stats["marked_skipped_not_eligible"] += 1
                elif app_st in submitted_statuses:
                    conn.execute(
                        """
                        UPDATE humanization_records
                        SET status = ?, error_details = ?
                        WHERE record_id = ?
                        """,
                        (
                            HumanizationStatus.SKIPPED_ALREADY_SUBMITTED.value,
                            f"Removed from active Clever queue (application already {app_st}). Audit record preserved.",
                            r["record_id"],
                        ),
                    )
                    stats["marked_skipped_already_submitted"] += 1
        return stats

    def list_pending_grouped(
        self,
        profile: CandidateProfile | None = None,
        *,
        include_excluded: bool = False,
    ) -> list[dict[str, Any]]:
        """Group active pending humanization items by application (company & role).

        By default excludes NOT_ELIGIBLE, REJECTED, CLOSED, EXPIRED, APPLIED, EMAIL_SENT,
        DELIVERY_CONFIRMED applications and terminal/skipped humanization records.
        """
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT h.*, j.company, j.title, j.source_name, j.ats_platform, j.listing_status,
                       a.status AS application_status, a.humanization_status AS app_humanization_status
                FROM humanization_records h
                LEFT JOIN discovered_jobs j ON h.job_id = j.job_id
                LEFT JOIN applications a ON h.application_id = a.application_id
                WHERE h.content_type != 'application_exception_record'
                ORDER BY j.company ASC, h.created_at DESC
                """
            ).fetchall()

        grouped: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            app_st = str(d.get("application_status") or "")
            hum_st = str(d.get("status") or "")
            if not include_excluded:
                if app_st in NON_ACTIONABLE_APPLICATION_STATUSES:
                    continue
                if hum_st in {
                    HumanizationStatus.SKIPPED_NOT_ELIGIBLE.value,
                    HumanizationStatus.SKIPPED_ALREADY_SUBMITTED.value,
                    HumanizationStatus.USER_AUTHORIZED_EXCEPTION.value,
                }:
                    continue
            key = d.get("application_id") or d["job_id"]
            if key not in grouped:
                grouped[key] = {
                    "application_id": d.get("application_id"),
                    "job_id": d["job_id"],
                    "company": d.get("company") or "Unknown",
                    "title": d.get("title") or "Untitled Role",
                    "listing_status": d.get("listing_status") or "",
                    "application_status": app_st,
                    "app_humanization_status": d.get("app_humanization_status") or "",
                    "items": [],
                }
            sanitized, redactions = strip_pii_for_clever(d.get("original_text") or "", profile)
            grouped[key]["items"].append({
                "record_id": d["record_id"],
                "content_type": d["content_type"],
                "status": hum_st,
                "integration_mode": d["integration_mode"],
                "original_text": d.get("original_text") or "",
                "pii_redacted_text": sanitized,
                "redactions_applied": redactions,
                "humanized_text": d.get("humanized_text") or "",
                "validation_passed": None if d.get("validation_passed") is None else bool(d["validation_passed"]),
                "error_details": d.get("error_details"),
                "humanized_at": d.get("humanized_at"),
                "created_at": d.get("created_at"),
            })
        return list(grouped.values())

    def submit_user_confirmed_output(
        self,
        *,
        record_id: str,
        humanized_text: str,
        user_confirmed_clever_processed: bool,
        profile: CandidateProfile,
    ) -> dict[str, Any]:
        """Accept actual Clever widget output ONLY with explicit user confirmation + factual validation."""
        if not user_confirmed_clever_processed:
            return {
                "ok": False,
                "status": "CONFIRMATION_REQUIRED",
                "error": (
                    "Explicit user confirmation is required that this output was genuinely processed "
                    "by Clever AI Humanizer. Arbitrary unconfirmed rewrites are rejected."
                ),
            }

        hum_clean = (humanized_text or "").strip()
        if not hum_clean:
            return {"ok": False, "status": "EMPTY_OUTPUT", "error": "Pasted Clever output is empty."}

        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM humanization_records WHERE record_id = ?", (record_id,)
            ).fetchone()
        if not row:
            return {"ok": False, "status": "RECORD_NOT_FOUND", "error": f"Unknown record_id: {record_id}"}

        rec = dict(row)
        # Never mutate Dreamshift's scoped exception record or skipped records
        if rec.get("status") in {
            HumanizationStatus.USER_AUTHORIZED_EXCEPTION.value,
            HumanizationStatus.SKIPPED_NOT_ELIGIBLE.value,
            HumanizationStatus.SKIPPED_ALREADY_SUBMITTED.value,
        }:
            return {
                "ok": False,
                "status": "RECORD_TERMINAL_LOCKED",
                "error": f"Cannot humanize locked/terminal record (status={rec.get('status')}).",
            }
        # Refuse to humanize any excluded or already-submitted application
        if rec.get("application_id"):
            cur_check = self.db.get_application(rec["application_id"])
            if cur_check and cur_check["status"] in NON_ACTIONABLE_APPLICATION_STATUSES:
                return {
                    "ok": False,
                    "status": "APPLICATION_NOT_ACTIONABLE",
                    "error": (
                        f"Refusing to humanize record for non-actionable application "
                        f"{rec['application_id']} (status={cur_check['status']})."
                    ),
                }

        orig_text = rec.get("original_text") or ""
        valid, issues = validate_humanized_content(orig_text, hum_clean, profile)
        now = utc_now_iso()
        new_status = (
            HumanizationStatus.CLEVER_WIDGET_OUTPUT_USER_CONFIRMED.value
            if valid
            else HumanizationStatus.HUMANIZATION_FAILED.value
        )

        self.db.save_humanization_record({
            "record_id": rec["record_id"],
            "job_id": rec["job_id"],
            "application_id": rec.get("application_id"),
            "content_type": rec["content_type"],
            "original_text": orig_text,
            "humanized_text": hum_clean,
            "integration_mode": "clever_widget_user_confirmed",
            "integration_version": "widget_v1",
            "status": new_status,
            "error_details": "; ".join(issues) if issues else None,
            "validation_passed": valid,
            "validation_issues": issues,
            "created_at": rec.get("created_at"),
            "humanized_at": now,
        })

        app_updated = False
        app_all_passed = False
        app_id = rec.get("application_id")
        if app_id:
            with self.db.transaction() as conn:
                siblings = conn.execute(
                    """
                    SELECT status, validation_passed FROM humanization_records
                    WHERE application_id = ? AND content_type != 'application_exception_record'
                    """,
                    (app_id,),
                ).fetchall()
            app_all_passed = bool(siblings) and all(
                s["status"] in PASSED_HUMANIZATION_STATUSES and bool(s["validation_passed"])
                for s in siblings
            )
            cur_app = self.db.get_application(app_id)
            if cur_app and cur_app["status"] not in {
                ApplicationStatus.APPLIED.value,
                ApplicationStatus.EMAIL_SENT.value,
                ApplicationStatus.DELIVERY_CONFIRMED.value,
            }:
                if app_all_passed:
                    target_status = (
                        ApplicationStatus.AWAITING_USER_INPUT.value
                        if cur_app["status"] == ApplicationStatus.AWAITING_USER_INPUT.value
                        else ApplicationStatus.CONTENT_VALIDATED.value
                    )
                    self.db.update_application_status(
                        app_id,
                        target_status,
                        details="All sections confirmed via Clever widget and passed factual validation.",
                        extra_fields={
                            "humanization_status": HumanizationStatus.CLEVER_WIDGET_OUTPUT_USER_CONFIRMED.value,
                            "content_validated": 1,
                        },
                    )
                    self.db.set_setting(f"clever_privacy_ack_{app_id}", now)
                    app_updated = True
                elif not valid:
                    self.db.update_application_status(
                        app_id,
                        cur_app["status"],
                        details=f"Clever widget output failed factual validation: {'; '.join(issues)}",
                        extra_fields={
                            "humanization_status": HumanizationStatus.HUMANIZATION_FAILED.value,
                            "content_validated": 0,
                        },
                    )
                    app_updated = True

        return {
            "ok": valid,
            "record_id": record_id,
            "application_id": app_id,
            "status": new_status,
            "validation_passed": valid,
            "validation_issues": issues,
            "app_all_sections_confirmed": app_all_passed,
            "application_updated": app_updated,
            "humanized_at": now,
        }
