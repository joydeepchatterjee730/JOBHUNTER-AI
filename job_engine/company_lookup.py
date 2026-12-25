from __future__ import annotations

import re
from typing import Any

import httpx

from core.utils import normalize_text


def detect_ats_platform(url: str) -> str:
    lower = (url or "").lower()
    if "greenhouse.io" in lower:
        return "greenhouse"
    if "lever.co" in lower:
        return "lever"
    if "ashbyhq.com" in lower:
        return "ashby"
    if "fabrichq.ai" in lower:
        return "fabrichq"
    if "ycombinator.com" in lower or "workatastartup.com" in lower:
        return "ycombinator"
    if "linkedin.com" in lower:
        return "linkedin"
    if "indeed." in lower:
        return "indeed"
    if "wellfound.com" in lower:
        return "wellfound"
    if "naukri.com" in lower:
        return "naukri"
    if "glassdoor." in lower:
        return "glassdoor"
    if "joinhandshake.com" in lower:
        return "handshake"
    if lower.startswith("http://127.0.0.1") or lower.startswith("file://") or "localhost" in lower:
        return "local_test_form"
    return "direct_career"


def normalize_company_name(name: str) -> str:
    s = re.sub(r"\b(inc|llc|ltd|corp|pvt|private|limited)\b\.?", "", normalize_text(name))
    return re.sub(r"\s+", " ", s).strip()


def probe_company_ats(company_slug: str, timeout: float = 10.0) -> dict[str, Any]:
    """Check whether a company slug hosts a public Greenhouse, Lever, or Ashby board."""
    slug = re.sub(r"[^a-z0-9\-]", "", company_slug.lower().strip())
    results: dict[str, Any] = {"slug": slug, "detected": []}
    if not slug:
        return results
    checks = [
        ("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"),
        ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json"),
        ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}"),
    ]
    with httpx.Client(timeout=timeout) as client:
        for platform, url in checks:
            try:
                r = client.get(url)
                if r.status_code == 200:
                    results["detected"].append({"platform": platform, "url": url})
            except Exception:
                continue
    return results
