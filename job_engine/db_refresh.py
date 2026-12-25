from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from application_engine.adapters.email_app import extract_apply_email
from core.config import AppConfig
from core.statuses import ApplicationStatus, ListingStatus
from core.utils import parse_iso_datetime
from database.db import Database
from database.models import CandidateProfile
from job_engine.eligibility import evaluate_eligibility_detailed
from job_engine.freshness_filter import classify_remote_scope, is_expired_deadline, is_stale
from job_engine.job_parser import extract_job_requirements
from job_engine.job_scoring import score_job

_ALLOWED_REPAIR_COLS = {"posting_date", "posting_date_source", "eligibility_notes", "location"}
_PROTECTED_APP_STATUSES = {
    ApplicationStatus.APPLIED.value,
    ApplicationStatus.EMAIL_SENT.value,
    ApplicationStatus.DELIVERY_CONFIRMED.value,
    ApplicationStatus.AWAITING_USER_INPUT.value,
    ApplicationStatus.WAITING_FOR_CLEVER.value,
}


def _clean_legacy_fields(job: dict[str, Any]) -> dict[str, Any]:
    """Repair legacy unparseable YC relative dates & glued HN location blobs without losing data."""
    updates: dict[str, Any] = {}
    pd = job.get("posting_date")
    if pd and parse_iso_datetime(str(pd)) is None:
        notes = str(job.get("eligibility_notes") or "").strip()
        note_add = f"raw_relative_posting_date={pd}"
        updates["posting_date"] = None
        updates["posting_date_source"] = "relative_text_unknown"
        updates["eligibility_notes"] = f"{notes}; {note_add}".strip("; ")

    loc = str(job.get("location") or "")
    if job.get("source_name") == "hn_hiring" and len(loc) > 65:
        m = re.match(r"^(REMOTE\s*(?:\([^)]+\))?|[\w\s,/\-]{3,45}?)(?=[a-z]{2,}\s+[a-z]{2,}|we\s+build|http|\|)", loc, re.IGNORECASE)
        if m and m.group(1).strip():
            updates["location"] = m.group(1).strip()
        else:
            updates["location"] = loc[:60].strip()
    return updates


def classify_and_refresh_database(
    db: Database,
    config: AppConfig,
    profile: CandidateProfile,
    *,
    verify_live_urls: bool = False,
    max_live_checks: int = 80,
) -> dict[str, Any]:
    """Non-destructive database refresh: updates lifecycle statuses & re-evaluates eligibility.

    Never deletes historical rows and NEVER modifies submitted/paused application records.
    """
    with db.transaction() as conn:
        jobs = [dict(r) for r in conn.execute("SELECT * FROM discovered_jobs").fetchall()]

    stats: dict[str, Any] = {
        "total_jobs_scanned": len(jobs),
        "legacy_fields_repaired": 0,
        "by_listing_status": {},
        "by_remote_scope": {},
        "by_channel": {},
        "worldwide_remote_count": 0,
        "india_compatible_count": 0,
        "live_checks_performed": 0,
        "eligibility_reclassified_to_not_eligible": 0,
        "protected_applications_untouched": 0,
    }

    # Build canonical duplicate map
    canon_set: dict[str, str] = {}
    for j in jobs:
        cid = j.get("canonical_job_id")
        if cid and cid != j["job_id"]:
            canon_set[j["job_id"]] = cid

    client: httpx.Client | None = None
    if verify_live_urls:
        client = httpx.Client(
            timeout=10.0,
            follow_redirects=True,
            headers={"User-Agent": "JOBHUNTER-AI/1.0 (+job-refresh-check)"},
        )

    try:
        live_checked = 0
        for j in jobs:
            job_id = j["job_id"]
            # 1. Clean legacy unparseable dates / glued HN locations
            repairs = {k: v for k, v in _clean_legacy_fields(j).items() if k in _ALLOWED_REPAIR_COLS}
            if repairs:
                with db.transaction() as conn:
                    sets = [f"{k} = ?" for k in repairs]
                    params = list(repairs.values()) + [job_id]
                    conn.execute(f"UPDATE discovered_jobs SET {', '.join(sets)} WHERE job_id = ?", params)
                j.update(repairs)
                stats["legacy_fields_repaired"] += 1

            # 2. Remote scope & application channel
            scope_info = classify_remote_scope(
                j.get("location") or "",
                j.get("description") or "",
                j.get("work_mode") or "",
            )
            remote_scope = str(scope_info["remote_scope"])
            is_ww = bool(scope_info["is_worldwide_remote"])
            if scope_info["is_india_compatible"]:
                stats["india_compatible_count"] += 1
            if is_ww:
                stats["worldwide_remote_count"] += 1

            apply_email = extract_apply_email(j.get("description") or "", ats_platform=j.get("ats_platform"))
            if apply_email:
                channel = "email"
            elif j.get("ats_platform") in {"greenhouse", "lever", "ashby", "direct_career"}:
                channel = str(j["ats_platform"])
            else:
                channel = "unknown"

            # 3. Listing status classification (preserve prior live-verified CLOSED / OPEN_AND_ACTIONABLE when not re-probing!)
            http_status: int | None = None
            reason = ""
            prev_listing_status = str(j.get("listing_status") or ListingStatus.OPEN_NEEDS_VERIFICATION.value)
            if job_id in canon_set:
                listing_status = ListingStatus.DUPLICATE.value
                reason = f"Duplicate of canonical job {canon_set[job_id]}"
            elif is_expired_deadline(j.get("application_deadline")):
                listing_status = ListingStatus.EXPIRED.value
                reason = f"Deadline passed: {j.get('application_deadline')}"
            elif is_stale(j.get("posting_date"), max_age_days=60):
                listing_status = ListingStatus.STALE.value
                reason = f"Posting date older than 60 days: {j.get('posting_date')}"
            elif not verify_live_urls and prev_listing_status in {
                ListingStatus.CLOSED.value,
                ListingStatus.OPEN_AND_ACTIONABLE.value,
            }:
                listing_status = prev_listing_status
                reason = ""  # Do not append noisy history entries when unchanged
            else:
                listing_status = ListingStatus.OPEN_NEEDS_VERIFICATION.value
                reason = "Awaiting live URL verification"

            app = db.get_application_by_job(job_id)
            app_protected = bool(app and app["status"] in _PROTECTED_APP_STATUSES)
            if app_protected:
                stats["protected_applications_untouched"] += 1

            # 4. Optional live HTTP check (prioritize India-compatible, worldwide-remote, email, or tracked apps!)
            should_probe = (
                client is not None
                and live_checked < max_live_checks
                and listing_status == ListingStatus.OPEN_NEEDS_VERIFICATION.value
                and bool(j.get("application_url") or j.get("original_url"))
                and (app_protected or scope_info["is_india_compatible"] or channel == "email")
            )
            if should_probe and client is not None:
                url = str(j.get("application_url") or j.get("original_url"))
                live_checked += 1
                stats["live_checks_performed"] += 1
                try:
                    resp = client.get(url)
                    http_status = resp.status_code
                    body_low = (resp.text or "")[:8000].lower()
                    if resp.status_code in (404, 410):
                        listing_status = ListingStatus.CLOSED.value
                        reason = f"HTTP {resp.status_code} (posting removed)"
                    elif resp.status_code == 200:
                        if any(p in body_low for p in (
                            "this job is no longer available",
                            "position has been filled",
                            "job not found",
                            "no longer accepting applications",
                            "this role has been closed",
                        )):
                            listing_status = ListingStatus.CLOSED.value
                            reason = "Live page indicates role is closed"
                        else:
                            # Mark actionable only when India-compatible/verified channel, else OPEN_NEEDS_VERIFICATION
                            if scope_info["is_india_compatible"] or app_protected:
                                listing_status = ListingStatus.OPEN_AND_ACTIONABLE.value
                                reason = f"HTTP 200 live check passed ({remote_scope})"
                            else:
                                listing_status = ListingStatus.OPEN_NEEDS_VERIFICATION.value
                                reason = f"HTTP 200 live, geographic/work-auth unconfirmed ({remote_scope})"
                    elif resp.status_code in (403, 429, 500, 502, 503, 504):
                        listing_status = ListingStatus.SOURCE_UNAVAILABLE.value
                        reason = f"HTTP {resp.status_code} during live check"
                except Exception as exc:
                    listing_status = ListingStatus.SOURCE_UNAVAILABLE.value
                    reason = f"Network error: {type(exc).__name__}"

            db.update_listing_status(
                job_id,
                listing_status,
                reason=reason,
                http_status=http_status,
                application_channel=channel,
                is_worldwide_remote=is_ww,
                remote_scope=remote_scope,
            )

            stats["by_listing_status"][listing_status] = stats["by_listing_status"].get(listing_status, 0) + 1
            stats["by_remote_scope"][remote_scope] = stats["by_remote_scope"].get(remote_scope, 0) + 1
            stats["by_channel"][channel] = stats["by_channel"].get(channel, 0) + 1

            # 5. Re-evaluate deterministic eligibility ONLY on non-protected rows (never touch Dreamshift/Figma/CRED/Notion!)
            if app and not app_protected and app["status"] == ApplicationStatus.ELIGIBLE.value:
                if listing_status == ListingStatus.CLOSED.value:
                    db.update_application_status(
                        app["application_id"],
                        ApplicationStatus.CLOSED.value,
                        details=f"Listing verified closed: {reason or 'CLOSED'}",
                    )
                    continue
                reqs = extract_job_requirements(j)
                elig = evaluate_eligibility_detailed(j, profile, config.job_roles, reqs)
                if not elig["eligible"]:
                    new_score = score_job(j, profile, config.job_roles, config.preferences, reqs)
                    db.save_job_score(job_id, new_score)
                    db.update_application_status(
                        app["application_id"],
                        ApplicationStatus.NOT_ELIGIBLE.value,
                        details=f"Phase 2 tightened eligibility: {'; '.join(elig['hard_failures'])}",
                    )
                    stats["eligibility_reclassified_to_not_eligible"] += 1
    finally:
        if client is not None:
            client.close()

    return stats
