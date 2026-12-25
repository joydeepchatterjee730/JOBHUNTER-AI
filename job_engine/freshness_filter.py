from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from core.utils import parse_iso_datetime

_INDIA_RE = re.compile(
    r"\b(india|bengaluru|bangalore|chennai|hyderabad|pune|mumbai|delhi|ncr|noida|gurgaon|gurugram|kolkata|ahmedabad|kochi|jaipur|indore|tamil\s+nadu|karnataka|maharashtra|telangana|rajasthan|gujarat|kerala|west\s+bengal|haryana|uttar\s+pradesh|chandigarh|coimbatore)\b",
    re.IGNORECASE,
)
_WORLDWIDE_RE = re.compile(
    r"\b(worldwide|global|anywhere(?:\s+in\s+the\s+world)?|almost\s+anywhere|work\s+from\s+anywhere|remote\s*[\(\-\u2013/,]?\s*global|all\s+countries|international\s+remote|distributed\s+globally)\b",
    re.IGNORECASE,
)
_RESTRICTED_REGION_RE = re.compile(
    r"\b(u\.?s\.?a?\.?|united\s+states|north\s+america|americas|canada|uk|united\s+kingdom|europe|eu\b|emea|latam|apac\s+except\s+india|san\s+francisco|new\s+york|nyc|seattle|austin|boston|chicago|los\s+angeles|san\s+diego|palo\s+alto|mountain\s+view|denver|raleigh|charlotte|fort\s+lauderdale|honolulu|laurel|norfolk|bay\s+area|washington\s*,?\s*d\.?c\.?|london|berlin|paris|dublin|warsaw|amsterdam|tokyo|singapore|sg\b|sydney|toronto|vancouver|sao\s+paulo|mexico\s+city|poland|germany|france|spain|barcelona|sweden|stockholm|serbia|belgrade|south\s+korea|seoul|qatar|doha|kuwait|nigeria|abuja|brazil|israel|tel\s+aviv|ireland|switzerland|zurich|italy|milan|japan|australia|new\s+zealand)\b|,\s*(?:CA|NY|TX|WA|MA|IL|CO|FL|NC|VA|MD|GA|PA|DC|HI|OH|MI|MN|OR|AZ|UT|NJ|CT|TN)\b",
    re.IGNORECASE,
)
_US_ONLY_REMOTE_RE = re.compile(
    r"remote\s*[\(\-\u2013/,:]?\s*(?:us|u\.s\.|usa|united\s+states|north\s+america|americas|canada|uk|eu|europe|emea|us\s+only|us/canada|pst|est|cst|mst|us\s+time\s*zones?)",
    re.IGNORECASE,
)
_REMOTE_WORD_RE = re.compile(r"\b(remote|work\s+from\s+home|wfh|distributed)\b", re.IGNORECASE)


def classify_remote_scope(location: str, description: str = "", work_mode: str = "") -> dict[str, object]:
    """Classify geographic scope honestly — NEVER label US-only remote as worldwide remote."""
    loc = (location or "").strip()
    desc_head = (description or "")[:1500]
    wm = (work_mode or "").lower()
    is_remote = bool(_REMOTE_WORD_RE.search(loc) or "remote" in wm)
    has_india = bool(_INDIA_RE.search(loc))
    has_worldwide = bool(_WORLDWIDE_RE.search(loc))
    has_restricted_remote = bool(_US_ONLY_REMOTE_RE.search(loc))
    has_non_india_region = bool(_RESTRICTED_REGION_RE.search(loc))

    if has_india and is_remote:
        scope = "india_remote"
        is_ww = False
    elif has_india:
        scope = "india_onsite_or_hybrid"
        is_ww = False
    elif is_remote and has_worldwide:
        # Guard against JD contradicting header like "US only"
        if re.search(r"\b(us\s+only|must\s+be\s+located\s+in\s+the\s+u\.?s\.?|united\s+states\s+only|no\s+international)\b", desc_head, re.IGNORECASE):
            scope = "region_restricted_remote"
            is_ww = False
        else:
            scope = "worldwide_remote"
            is_ww = True
    elif has_restricted_remote:
        scope = "region_restricted_remote"
        is_ww = False
    elif is_remote and has_non_india_region:
        scope = "region_restricted_remote"
        is_ww = False
    elif is_remote:
        # Remote with no country qualifier — check description snippet explicitly
        if _INDIA_RE.search(desc_head):
            scope = "india_remote"
            is_ww = False
        elif _US_ONLY_REMOTE_RE.search(desc_head) or re.search(r"\b(us[\s\-]based|located\s+in\s+the\s+us|u\.s\.\s+only|must\s+reside\s+in)\b", desc_head, re.IGNORECASE):
            scope = "region_restricted_remote"
            is_ww = False
        else:
            scope = "remote_unverified"
            is_ww = False
    elif has_non_india_region:
        scope = "non_india_onsite_or_hybrid"
        is_ww = False
    else:
        scope = "unknown"
        is_ww = False

    return {
        "remote_scope": scope,
        "is_worldwide_remote": is_ww,
        "is_india_compatible": scope in {"india_remote", "india_onsite_or_hybrid", "worldwide_remote"},
        "is_remote": is_remote,
    }


def is_within_overlap_window(
    posting_date_iso: str | None,
    last_success_iso: str | None,
    overlap_hours: int = 24,
) -> bool:
    """Return True if a job should be processed given last_success_at minus overlap window.

    When posting_date is missing or unparseable (e.g. relative text), return True
    (caller relies on DB idempotency + discovery timestamp).
    """
    if not last_success_iso or not posting_date_iso:
        return True
    last_dt = parse_iso_datetime(last_success_iso)
    post_dt = parse_iso_datetime(posting_date_iso)
    if not last_dt or not post_dt:
        return True
    cutoff = last_dt - timedelta(hours=max(0, overlap_hours))
    return post_dt >= cutoff


def is_stale(posting_date_iso: str | None, max_age_days: int = 60) -> bool:
    if not posting_date_iso:
        return False
    dt = parse_iso_datetime(posting_date_iso)
    if not dt:
        return False
    return dt < (datetime.now(timezone.utc) - timedelta(days=max_age_days))


def is_expired_deadline(deadline_iso: str | None) -> bool:
    if not deadline_iso:
        return False
    dt = parse_iso_datetime(deadline_iso)
    if not dt:
        return False
    return dt < datetime.now(timezone.utc)
