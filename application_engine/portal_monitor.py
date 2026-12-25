from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core.utils import utc_now_iso
from database.db import Database

PORTAL_ACCESS_STATES = (
    "MONITORED_SUCCESSFULLY",
    "MONITORED_VIA_EMAIL",
    "AUTH_REQUIRED",
    "CAPTCHA_REQUIRED",
    "MFA_REQUIRED",
    "PORTAL_UNAVAILABLE",
    "NOT_SUPPORTED",
    "MONITORING_FAILED",
)


def classify_portal_page(body_text: str, http_status: int | None = None, url: str = "") -> dict[str, str]:
    """Classify an employer portal response honestly without bypassing login, MFA, or CAPTCHA."""
    parsed = urlparse(url) if url else None
    if url and (not parsed or parsed.scheme not in {"http", "https"}):
        return {
            "monitor_status": "NOT_SUPPORTED",
            "auth_state": "UNSUPPORTED_URL",
            "note": f"Portal URL scheme not supported for automated HTTP checks: {parsed.scheme if parsed else 'invalid'}.",
        }
    if http_status is not None and (http_status == 404 or http_status == 410 or http_status >= 500):
        return {
            "monitor_status": "PORTAL_UNAVAILABLE",
            "auth_state": "HTTP_ERROR",
            "note": f"Portal returned HTTP {http_status}.",
        }
    body = (body_text or "").lower()
    if any(k in body for k in ("captcha", "hcaptcha", "recaptcha", "verify you are human", "turnstile")):
        return {
            "monitor_status": "CAPTCHA_REQUIRED",
            "auth_state": "CHALLENGE_REQUIRED",
            "note": "Employer portal presented a CAPTCHA/anti-bot challenge. Manual completion required.",
        }
    if any(k in body for k in ("two-factor", "2fa", "mfa", "authenticator app", "one-time passcode", "enter the code")):
        return {
            "monitor_status": "MFA_REQUIRED",
            "auth_state": "MFA_REQUIRED",
            "note": "Employer portal requires MFA/OTP verification. Manual sign-in required.",
        }
    if any(k in body for k in ("sign in", "log in", "enter your password", "create an account to view")):
        return {
            "monitor_status": "AUTH_REQUIRED",
            "auth_state": "AUTH_REQUIRED",
            "note": "Employer portal requires authenticated login to view application status.",
        }
    if any(k in body for k in ("no longer available", "position has been closed", "job closed", "role has been filled")):
        return {
            "monitor_status": "PORTAL_UNAVAILABLE",
            "auth_state": "LISTING_CLOSED",
            "note": "Portal indicates the listing is closed or no longer available.",
        }
    return {
        "monitor_status": "MONITORED_SUCCESSFULLY",
        "auth_state": "PUBLIC_OR_AUTHENTICATED_OK",
        "note": "Portal reachable; no login wall, MFA, or CAPTCHA challenge detected.",
    }


class EmployerPortalMonitor:
    """Safely revisits employer status pages for submitted applications (never bypasses MFA/CAPTCHA)."""

    def __init__(self, db: Database, profile_dir: Path | None = None) -> None:
        self.db = db
        self.profile_dir = Path(profile_dir) if profile_dir else Path("browser_data/portals")

    def get_submitted_applications(self) -> list[dict[str, Any]]:
        apps = self.db.list_applications()
        return [
            a for a in apps
            if a.get("status") in {
                "APPLIED", "EMAIL_SENT", "DELIVERY_CONFIRMED", "SUBMISSION_UNVERIFIED",
                "APPLICATION_RECEIVED", "UNDER_REVIEW", "SHORTLISTED",
                "ASSESSMENT_SCHEDULED", "INTERVIEW_SCHEDULED", "GD_SCHEDULED",
                "ADDITIONAL_INFO_REQUESTED",
            }
        ]

    def _upsert_monitoring(
        self,
        *,
        application_id: str,
        now: str,
        monitor_status: str,
        note: str,
        error: str | None = None,
        success: bool = False,
    ) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO application_monitoring (
                    application_id, last_checked_at, last_portal_checked_at, latest_employer_update,
                    monitor_status, last_error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(application_id) DO UPDATE SET
                    last_checked_at = CASE WHEN ? THEN excluded.last_checked_at ELSE COALESCE(application_monitoring.last_checked_at, excluded.last_checked_at) END,
                    last_portal_checked_at = excluded.last_portal_checked_at,
                    latest_employer_update = excluded.latest_employer_update,
                    monitor_status = excluded.monitor_status,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (application_id, now if success else None, now, note, monitor_status, error, now, 1 if success else 0),
            )

    def run_monitor(self, *, dry_run: bool = True, delay_seconds: float = 2.0) -> dict[str, Any]:
        targets = self.get_submitted_applications()
        results: list[dict[str, Any]] = []
        now = utc_now_iso()

        for a in targets:
            aid = a["application_id"]
            url = a.get("confirmation_url") or a.get("application_url") or a.get("original_url") or ""
            status = str(a.get("status") or "")
            is_email = (
                status == "EMAIL_SENT"
                or str(a.get("application_channel") or "") == "email"
                or (
                    not a.get("submission_verified")
                    and status in {
                        "APPLICATION_RECEIVED", "UNDER_REVIEW", "SHORTLISTED",
                        "ASSESSMENT_SCHEDULED", "INTERVIEW_SCHEDULED", "GD_SCHEDULED",
                        "ADDITIONAL_INFO_REQUESTED",
                    }
                )
            )
            if is_email:
                update_msg = "Email-based application — monitored via Gmail inbox (no interactive employer portal)."
                self._upsert_monitoring(
                    application_id=aid, now=now, monitor_status="MONITORED_VIA_EMAIL",
                    note=update_msg, error=None, success=True,
                )
                results.append({
                    "application_id": aid,
                    "company": a.get("company"),
                    "portal_url": url,
                    "status": "MONITORED_VIA_EMAIL",
                    "auth_state": "EMAIL_CHANNEL",
                    "last_attempted_at": now,
                    "last_successful_at": now,
                    "evidence": update_msg,
                })
                continue

            if dry_run or not url:
                results.append({
                    "application_id": aid,
                    "company": a.get("company"),
                    "portal_url": url,
                    "status": "DRY_RUN_SKIPPED" if dry_run else "NOT_SUPPORTED",
                    "auth_state": "SKIPPED" if dry_run else "NO_URL",
                    "last_attempted_at": now,
                    "last_successful_at": None,
                })
                continue

            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"}:
                cls = classify_portal_page("", url=url)
                self._upsert_monitoring(
                    application_id=aid, now=now, monitor_status=cls["monitor_status"],
                    note=cls["note"], error=None, success=False,
                )
                results.append({
                    "application_id": aid, "company": a.get("company"), "portal_url": url,
                    "status": cls["monitor_status"], "auth_state": cls["auth_state"],
                    "last_attempted_at": now, "last_successful_at": None, "evidence": cls["note"],
                })
                continue

            # Live check using persistent Playwright context (never bypasses login/MFA/CAPTCHA)
            try:
                from playwright.sync_api import sync_playwright

                self.profile_dir.mkdir(parents=True, exist_ok=True)
                with sync_playwright() as p:
                    ctx = p.chromium.launch_persistent_context(user_data_dir=str(self.profile_dir), headless=True)
                    try:
                        page = ctx.pages[0] if ctx.pages else ctx.new_page()
                        resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
                        http_status = resp.status if resp is not None else None
                        body = (page.inner_text("body") or "")[:4000]
                        cls = classify_portal_page(body, http_status=http_status, url=url)
                        mon_st = cls["monitor_status"]
                        note = cls["note"]
                        is_ok = mon_st == "MONITORED_SUCCESSFULLY"
                        self._upsert_monitoring(
                            application_id=aid, now=now, monitor_status=mon_st,
                            note=note, error=None if is_ok else mon_st, success=is_ok,
                        )
                        results.append({
                            "application_id": aid,
                            "company": a.get("company"),
                            "portal_url": url,
                            "status": mon_st,
                            "auth_state": cls["auth_state"],
                            "http_status": http_status,
                            "last_attempted_at": now,
                            "last_successful_at": now if is_ok else None,
                            "evidence": note,
                        })
                        if delay_seconds > 0:
                            page.wait_for_timeout(int(delay_seconds * 1000))
                    finally:
                        ctx.close()
            except Exception as exc:
                err_txt = f"{type(exc).__name__}: {exc}"
                self._upsert_monitoring(
                    application_id=aid, now=now, monitor_status="MONITORING_FAILED",
                    note=f"Portal check error: {err_txt[:240]}", error=err_txt[:400], success=False,
                )
                results.append({
                    "application_id": aid,
                    "company": a.get("company"),
                    "portal_url": url,
                    "status": "MONITORING_FAILED",
                    "auth_state": "ERROR",
                    "last_attempted_at": now,
                    "last_successful_at": None,
                    "error": err_txt,
                })

        return {"dry_run": dry_run, "targets_checked": len(targets), "results": results}
