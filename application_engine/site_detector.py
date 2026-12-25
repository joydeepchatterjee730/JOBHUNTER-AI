from __future__ import annotations

import re
from typing import Any

from job_engine.company_lookup import detect_ats_platform

_CHALLENGE_PATTERNS = {
    "captcha": re.compile(r"(recaptcha|hcaptcha|g-recaptcha|captcha|turnstile|cf-challenge)", re.IGNORECASE),
    "otp": re.compile(r"(verification code|enter the code|one-time password|\botp\b|email pin)", re.IGNORECASE),
    "login_wall": re.compile(r"(sign in to apply|log in to continue|create an account to apply)", re.IGNORECASE),
    "duplicate_warning": re.compile(r"(already applied|duplicate application|application already exists)", re.IGNORECASE),
}


def detect_site_and_blockers(url: str, page_html: str, visible_text: str) -> dict[str, Any]:
    ats = detect_ats_platform(url)
    blockers: list[str] = []
    # Strip <script> and <style> contents so inert JS function names (e.g. initCaptcha)
    # don't falsely trigger blockers after a human has cleared the visible challenge element.
    cleaned_html = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", page_html or "", flags=re.IGNORECASE | re.DOTALL)
    haystack_text = visible_text or ""

    if _CHALLENGE_PATTERNS["captcha"].search(cleaned_html) or _CHALLENGE_PATTERNS["captcha"].search(haystack_text):
        blockers.append("captcha")
    if _CHALLENGE_PATTERNS["otp"].search(haystack_text):
        blockers.append("otp")
    if _CHALLENGE_PATTERNS["login_wall"].search(haystack_text):
        blockers.append("expired_login")
    if _CHALLENGE_PATTERNS["duplicate_warning"].search(haystack_text):
        blockers.append("duplicate_application_warning")

    return {"ats_platform": ats, "blockers": blockers}
