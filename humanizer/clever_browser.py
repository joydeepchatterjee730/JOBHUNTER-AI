from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from core.statuses import (
    ApplicationStatus,
    HumanizationStatus,
    NON_ACTIONABLE_APPLICATION_STATUSES,
    PASSED_HUMANIZATION_STATUSES,
)
from core.utils import utc_now_iso
from database.db import Database
from database.models import CandidateProfile
from humanizer.clever_workbench import strip_pii_for_clever
from humanizer.humanization_validator import validate_humanized_content

CLEVER_STANDALONE_URL = "https://cleverhumanizer.ai/"
DEFAULT_CLEVER_CHROME_PROFILE = Path("browser_data/clever_chrome_profile")
MAX_WORDS_SIGNED_IN = 3000


def find_installed_chrome() -> Path | None:
    """Locate the system-installed Google Chrome executable (never Playwright bundled Chromium)."""
    candidates = [
        shutil.which("chrome"),
        shutil.which("google-chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
    ]
    for cand in candidates:
        if cand and Path(cand).exists():
            return Path(cand)
    return None
_UI_CHROME_MARKERS = (
    "ai humanizer\n",
    "ai detector\n",
    "ai paraphraser",
    "grammar checker",
    "writing style\n",
    "sign in — it",
    "result ready!",
    "original text\nremove text",
    "signed-in users keep their texts",
)


def _is_clean_humanized_output(candidate: str, original: str) -> bool:
    """Reject wrapper/chrome/header captures or unchanged copies of the original text."""
    c = (candidate or "").strip()
    if len(c) < max(20, int(len((original or "").strip()) * 0.35)):
        return False
    low = c.lower()
    if any(marker in low for marker in _UI_CHROME_MARKERS):
        return False
    norm_c = " ".join(c.lower().split())
    norm_o = " ".join((original or "").lower().split())
    if norm_c == norm_o:
        return False
    return True


def _count_words(text: str) -> int:
    return len((text or "").split())


def _detect_clever_page_blocker(url: str, html: str, visible_text: str) -> str | None:
    low_t = (visible_text or "").lower()
    low_u = (url or "").lower()
    low_h = (html or "").lower()
    if any(k in low_t for k in ("verify you are human", "checking your browser", "captcha", "turnstile")):
        return "CAPTCHA_OR_VERIFICATION_REQUIRED"
    if any(k in low_t for k in (
        "create a free account to see your result",
        "the result is hidden. sign in to see it",
        "sign in to see it",
        "sign in to continue",
    )) or "guest-preview-rest is-held" in low_h:
        return "LOGIN_REQUIRED"
    if "/login" in low_u or "/signin" in low_u:
        return "LOGIN_REQUIRED"
    if "daily limit" in low_t or "rate limit" in low_t or "too many requests" in low_t:
        return "RATE_LIMITED"
    return None


def _is_page_signed_in(url: str, html: str, visible_text: str) -> bool:
    """Detect authenticated Clever AI state conservatively from the actual page DOM."""
    if _detect_clever_page_blocker(url, html, visible_text) == "LOGIN_REQUIRED":
        return False
    low_t = (visible_text or "").lower()
    low_h = (html or "").lower()
    # Explicit signed-in signals (exclude generic marketing word "history"!)
    has_auth_signal = any(
        k in low_t or k in low_h
        for k in ("sign out", "log out", "logout", "my account", "account settings", "data-user", "user-menu")
    )
    # Explicit guest nav button absent
    no_guest_cta = (
        "sign up for free" not in low_t
        and "create a free account" not in low_t
        and "the result is hidden" not in low_t
        and "guest-preview-rest is-held" not in low_h
    )
    return bool(has_auth_signal and no_guest_cta)


class CleverStandaloneBrowserAutomator:
    """Automates the genuine standalone https://cleverhumanizer.ai/ website via Playwright.

    Uses a dedicated persistent browser context so the user signs in ONCE interactively
    (never requests or stores plaintext passwords). Does NOT call private APIs,
    does NOT automate embedded widgets, and NEVER bypasses CAPTCHA/rate limits/auth.
    """

    def __init__(
        self,
        db: Database,
        profile_dir: Path | None = None,
        *,
        word_limit: int = MAX_WORDS_SIGNED_IN,
        channel: str = "chrome",
    ) -> None:
        self.db = db
        self.profile_dir = Path(profile_dir or DEFAULT_CLEVER_CHROME_PROFILE)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.word_limit = word_limit
        self.channel = channel

    def launch_external_chrome_for_login(
        self,
        *,
        wait_for_close: bool = True,
        timeout_seconds: int = 600,
    ) -> dict[str, Any]:
        """Launch regular installed Google Chrome (zero automation flags) with the dedicated profile.

        The user signs in normally to https://cleverhumanizer.ai/ (including Google OAuth),
        then closes the Chrome window so Playwright can safely reuse the same profile directory.
        """
        chrome_exe = find_installed_chrome()
        if chrome_exe is None:
            return {
                "ok": False,
                "status": "CHROME_NOT_FOUND",
                "error": "Installed Google Chrome executable not found on this machine.",
            }
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(chrome_exe),
            f"--user-data-dir={self.profile_dir.resolve()}",
            "--no-first-run",
            "--no-default-browser-check",
            CLEVER_STANDALONE_URL,
        ]
        print(
            f"[Clever External Login] Opening installed Google Chrome with dedicated profile:\n"
            f"  Profile: {self.profile_dir.resolve()}\n"
            f"  URL:     {CLEVER_STANDALONE_URL}\n"
            f"Sign in to Clever AI (Google OAuth works normally in regular Chrome), "
            f"then CLOSE that Chrome window before running `py -3.13 main.py clever-run --max-items 1`.",
            flush=True,
        )
        proc = subprocess.Popen(cmd)
        if not wait_for_close:
            return {
                "ok": True,
                "status": "EXTERNAL_CHROME_LAUNCHED",
                "chrome_exe": str(chrome_exe),
                "profile_dir": str(self.profile_dir.resolve()),
                "pid": proc.pid,
            }
        try:
            proc.wait(timeout=max(30, int(timeout_seconds)))
            return {
                "ok": True,
                "status": "EXTERNAL_CHROME_CLOSED_READY_FOR_PLAYWRIGHT",
                "chrome_exe": str(chrome_exe),
                "profile_dir": str(self.profile_dir.resolve()),
                "returncode": proc.returncode,
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "status": "WAITING_FOR_USER_TO_CLOSE_CHROME",
                "chrome_exe": str(chrome_exe),
                "profile_dir": str(self.profile_dir.resolve()),
                "message": "External Chrome is still open. Close it when signed in, then run clever-run.",
            }

    def get_pending_items(self, profile: CandidateProfile | None = None) -> list[dict[str, Any]]:
        """Fetch actionable pending humanization rows (excludes NOT_ELIGIBLE/REJECTED/CLOSED/sent)."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT h.*, a.status AS app_status, j.company, j.title
                FROM humanization_records h
                LEFT JOIN applications a ON h.application_id = a.application_id
                LEFT JOIN discovered_jobs j ON h.job_id = j.job_id
                WHERE h.content_type != 'application_exception_record'
                  AND h.status IN ('WAITING_FOR_CLEVER', 'CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE', 'GENERATED')
                ORDER BY j.company ASC, h.created_at ASC
                """
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if str(d.get("app_status") or "") in NON_ACTIONABLE_APPLICATION_STATUSES:
                continue
            sanitized, redactions = strip_pii_for_clever(d.get("original_text") or "", profile)
            d["pii_redacted_text"] = sanitized
            d["redactions_applied"] = redactions
            d["word_count"] = _count_words(sanitized)
            out.append(d)
        return out

    def _update_record_and_app(
        self,
        rec: dict[str, Any],
        humanized_text: str,
        profile: CandidateProfile,
    ) -> dict[str, Any]:
        orig_text = rec.get("original_text") or ""
        valid, issues = validate_humanized_content(orig_text, humanized_text, profile)
        now = utc_now_iso()
        new_status = (
            HumanizationStatus.HUMANIZED.value
            if valid
            else HumanizationStatus.HUMANIZATION_FAILED.value
        )
        self.db.save_humanization_record({
            "record_id": rec["record_id"],
            "job_id": rec["job_id"],
            "application_id": rec.get("application_id"),
            "content_type": rec["content_type"],
            "original_text": orig_text,
            "humanized_text": humanized_text,
            "integration_mode": "clever_standalone_browser",
            "integration_version": "playwright_v1",
            "status": new_status,
            "error_details": "; ".join(issues) if issues else None,
            "validation_passed": valid,
            "validation_issues": issues,
            "created_at": rec.get("created_at"),
            "humanized_at": now,
        })
        app_id = rec.get("application_id")
        all_passed = False
        if app_id:
            with self.db.transaction() as conn:
                siblings = conn.execute(
                    """
                    SELECT status, validation_passed FROM humanization_records
                    WHERE application_id = ? AND content_type != 'application_exception_record'
                    """,
                    (app_id,),
                ).fetchall()
            all_passed = bool(siblings) and all(
                s["status"] in PASSED_HUMANIZATION_STATUSES and bool(s["validation_passed"])
                for s in siblings
            )
            cur_app = self.db.get_application(app_id)
            if cur_app and cur_app["status"] not in NON_ACTIONABLE_APPLICATION_STATUSES:
                if all_passed:
                    target = (
                        ApplicationStatus.AWAITING_USER_INPUT.value
                        if cur_app["status"] == ApplicationStatus.AWAITING_USER_INPUT.value
                        else ApplicationStatus.CONTENT_VALIDATED.value
                    )
                    self.db.update_application_status(
                        app_id,
                        target,
                        details="All sections processed on standalone cleverhumanizer.ai and factually validated.",
                        extra_fields={
                            "humanization_status": HumanizationStatus.HUMANIZED.value,
                            "content_validated": 1,
                        },
                    )
                elif not valid:
                    self.db.update_application_status(
                        app_id,
                        cur_app["status"],
                        details=f"Clever standalone output failed validation: {'; '.join(issues)}",
                        extra_fields={
                            "humanization_status": HumanizationStatus.HUMANIZATION_FAILED.value,
                            "content_validated": 0,
                        },
                    )
        return {
            "record_id": rec["record_id"],
            "application_id": app_id,
            "status": new_status,
            "validation_passed": valid,
            "validation_issues": issues,
            "app_all_sections_humanized": all_passed,
        }

    def _wait_for_manual_login(
        self,
        page: Any,
        *,
        timeout_seconds: int = 300,
        poll_interval_seconds: float = 2.0,
    ) -> bool:
        """Keep the visible browser open and wait until the user completes sign-in."""
        print(
            f"[Clever Login] Authentication required. Please complete Sign in inside the open browser window "
            f"({CLEVER_STANDALONE_URL}). Waiting up to {timeout_seconds}s — do NOT close the window...",
            flush=True,
        )
        deadline = time.time() + max(5, int(timeout_seconds))
        while time.time() < deadline:
            try:
                page.wait_for_timeout(int(poll_interval_seconds * 1000))
                if page.is_closed():
                    print("[Clever Login] Browser window was closed before sign-in completed.", flush=True)
                    return False
                url = page.url or ""
                html = page.content()
                body = page.inner_text("body")
                if _is_page_signed_in(url, html, body):
                    print("[Clever Login] Sign-in detected! Resuming document processing automatically...", flush=True)
                    if CLEVER_STANDALONE_URL.rstrip("/") not in url.rstrip("/"):
                        page.goto(CLEVER_STANDALONE_URL, wait_until="domcontentloaded", timeout=30000)
                        page.wait_for_timeout(1500)
                    return True
            except Exception:
                # Navigation during OAuth redirect can briefly detach frame; keep polling safely.
                time.sleep(poll_interval_seconds)
        print("[Clever Login] Timed out waiting for manual sign-in.", flush=True)
        return False

    def run_queue(
        self,
        profile: CandidateProfile,
        *,
        headless: bool = False,
        style: str = "Standard",
        max_items: int = 20,
        wait_timeout_seconds: int = 90,
        login_timeout_seconds: int = 300,
        delay_seconds: float = 3.0,
        page_override: Any | None = None,
    ) -> dict[str, Any]:
        """Process queued documents through standalone https://cleverhumanizer.ai/."""
        pending = self.get_pending_items(profile)[:max_items]
        summary: dict[str, Any] = {
            "url": CLEVER_STANDALONE_URL,
            "profile_dir": str(self.profile_dir),
            "headless": headless,
            "pending_found": len(pending),
            "processed": 0,
            "humanized_valid": 0,
            "failed_validation": 0,
            "skipped_word_limit": 0,
            "waited_for_login": False,
            "paused_reason": None,
            "results": [],
        }
        if not pending:
            return summary

        def _submit_and_capture(page: Any, text: str) -> tuple[str, str | None]:
            """Fill Quill editor, click Humanize AI, and wait for genuine clean .quillOutput."""
            input_box = page.locator("#quillEditor .ql-editor, textarea, [contenteditable='true']").first
            if input_box.count() == 0:
                return "", "INPUT_EDITOR_NOT_FOUND_CHECK_PAGE_OR_LOGIN"
            if style:
                style_btn = page.locator(f"button:has-text('{style}'), [role='tab']:has-text('{style}')").first
                try:
                    if style_btn.count() > 0 and style_btn.is_visible():
                        style_btn.click(timeout=2000)
                except Exception:
                    pass
            input_box.click(timeout=5000)
            input_box.fill(text, timeout=10000)
            before_text = text.strip()
            btn = page.locator("button:has-text('Humanize AI'), button:has-text('Humanize')").first
            if btn.count() == 0:
                return "", "HUMANIZE_BUTTON_NOT_FOUND"
            btn.click(timeout=10000)

            deadline = time.time() + wait_timeout_seconds
            while time.time() < deadline:
                page.wait_for_timeout(1000)
                blk = _detect_clever_page_blocker(page.url, page.content(), page.inner_text("body"))
                if blk:
                    return "", blk
                candidates = page.locator(
                    ".quillOutput, textarea:nth-of-type(2), [data-testid*='output'], [data-testid*='humanized']"
                )
                for i in range(min(candidates.count(), 8)):
                    try:
                        el = candidates.nth(i)
                        val = (el.input_value() if el.evaluate("e => e.tagName === 'TEXTAREA'") else el.inner_text()).strip()
                        if _is_clean_humanized_output(val, before_text):
                            return val, None
                    except Exception:
                        continue
            return "", "OUTPUT_SELECTOR_NEEDS_DOM_INSPECTION_OR_LOGIN"

        def _process_on_page(page: Any) -> None:
            page.goto(CLEVER_STANDALONE_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            blocker = _detect_clever_page_blocker(page.url, page.content(), page.inner_text("body"))
            if blocker == "LOGIN_REQUIRED":
                if headless:
                    summary["paused_reason"] = "LOGIN_REQUIRED"
                    return
                summary["waited_for_login"] = True
                if not self._wait_for_manual_login(page, timeout_seconds=login_timeout_seconds):
                    summary["paused_reason"] = "LOGIN_REQUIRED"
                    return
            elif blocker:
                summary["paused_reason"] = blocker
                return

            for rec in pending:
                text = rec["pii_redacted_text"]
                wc = rec["word_count"]
                if not text.strip():
                    continue
                if wc > self.word_limit:
                    summary["skipped_word_limit"] += 1
                    summary["results"].append({
                        "record_id": rec["record_id"],
                        "status": "SKIPPED_WORD_LIMIT",
                        "word_count": wc,
                    })
                    continue

                captured, err = _submit_and_capture(page, text)
                # Handle post-click guest preview gate by keeping the headed browser open for ONE login handoff!
                if err == "LOGIN_REQUIRED" and not headless:
                    summary["waited_for_login"] = True
                    if self._wait_for_manual_login(page, timeout_seconds=login_timeout_seconds):
                        captured, err = _submit_and_capture(page, text)

                if err or not captured:
                    summary["paused_reason"] = err or "NO_CLEAN_OUTPUT_CAPTURED"
                    summary["results"].append({
                        "record_id": rec["record_id"],
                        "status": "NO_CLEAN_OUTPUT_CAPTURED",
                        "reason": summary["paused_reason"],
                    })
                    return

                res = self._update_record_and_app(rec, captured, profile)
                summary["processed"] += 1
                if res["validation_passed"]:
                    summary["humanized_valid"] += 1
                else:
                    summary["failed_validation"] += 1
                summary["results"].append(res)
                if delay_seconds > 0:
                    page.wait_for_timeout(int(delay_seconds * 1000))

        if page_override is not None:
            _process_on_page(page_override)
            return summary

        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            try:
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir.resolve()),
                    channel=self.channel,
                    headless=headless,
                )
            except Exception as exc:
                err_txt = str(exc)
                if "in use" in err_txt.lower() or "lock" in err_txt.lower():
                    summary["paused_reason"] = "PROFILE_LOCKED_CLOSE_EXTERNAL_CHROME"
                    summary["error"] = (
                        f"Close the external Chrome window using {self.profile_dir.resolve()} before running clever-run."
                    )
                    return summary
                raise
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                _process_on_page(page)
            finally:
                # Only close once processing/validation finishes (or login timed out)
                ctx.close()
        return summary
