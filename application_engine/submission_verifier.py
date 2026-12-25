from __future__ import annotations

import re
from typing import Any

_CONFIRM_TEXT_PATTERNS = [
    re.compile(r"thank you for applying", re.IGNORECASE),
    re.compile(r"application (?:has been )?(?:received|submitted)", re.IGNORECASE),
    re.compile(r"we have received your application", re.IGNORECASE),
    re.compile(r"confirmation (?:number|code|id|reference)", re.IGNORECASE),
    re.compile(r"successfully submitted", re.IGNORECASE),
]

_REF_ID_PATTERN = re.compile(
    r"(?:confirmation|reference|application)\s*(?:number|code|id|#)?\s*[:\-]?\s*([A-Z0-9]{4,}[A-Z0-9\-]*)",
    re.IGNORECASE,
)


def verify_submission_evidence(url: str, visible_text: str) -> dict[str, Any]:
    """Verify genuine submission confirmation. Clicking Submit alone is NOT proof."""
    text = visible_text or ""
    url_lower = (url or "").lower()
    matched_phrase = None
    for pat in _CONFIRM_TEXT_PATTERNS:
        m = pat.search(text)
        if m:
            matched_phrase = m.group(0)
            break

    url_confirmed = any(k in url_lower for k in ("confirmation", "thank-you", "thankyou", "submitted", "success"))
    ref_match = _REF_ID_PATTERN.search(text)
    ref_id = ref_match.group(1) if ref_match else None

    verified = bool(matched_phrase or url_confirmed)
    return {
        "verified": verified,
        "confirmation_reference": ref_id,
        "confirmation_url": url if verified else None,
        "evidence_summary": (
            f"Phrase='{matched_phrase or ''}' Ref='{ref_id or ''}' URLConfirmed={url_confirmed}"
        ).strip(),
    }
