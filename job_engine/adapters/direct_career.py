from __future__ import annotations

import json
import re
from typing import Any

import httpx

from database.models import NormalizedJob
from job_engine.adapters.base import JobSourceAdapter
from job_engine.company_lookup import detect_ats_platform
from job_engine.job_normalizer import build_normalized_job


class DirectCareerAdapter(JobSourceAdapter):
    """Generic direct employer career page adapter using Schema.org JobPosting JSON-LD."""

    source_name = "direct_career"
    ats_platform = "direct_career"
    classification = "LIMITED_BROWSER_AUTOMATION"
    apply_classification = "LIMITED_BROWSER_AUTOMATION"

    def __init__(
        self,
        urls: list[str] | None = None,
        job_roles_cfg: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.urls = urls or []
        self.job_roles_cfg = job_roles_cfg or {}
        self.timeout = timeout

    def extract_jsonld_job_postings(self, html_text: str, page_url: str = "") -> list[dict[str, Any]]:
        matches = re.findall(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html_text,
            re.DOTALL | re.IGNORECASE,
        )
        postings: list[dict[str, Any]] = []
        for block in matches:
            try:
                data = json.loads(block.strip())
            except json.JSONDecodeError:
                continue
            items = data if isinstance(data, list) else data.get("@graph", [data])
            for item in items:
                if isinstance(item, dict) and str(item.get("@type", "")).lower() == "jobposting":
                    item["_page_url"] = page_url
                    postings.append(item)
        return postings

    def search_jobs(self, since_iso: str | None = None, max_results: int = 50) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        with httpx.Client(timeout=self.timeout, headers={"User-Agent": "JOBHUNTER-AI/1.0"}) as client:
            for url in self.urls:
                if len(found) >= max_results:
                    break
                r = client.get(url, follow_redirects=True)
                if r.status_code != 200:
                    continue
                found.extend(self.extract_jsonld_job_postings(r.text, str(r.url)))
        return found[:max_results]

    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        return raw_or_id if isinstance(raw_or_id, dict) else {"url": raw_or_id}

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        org = raw.get("hiringOrganization") or {}
        company = org.get("name", "") if isinstance(org, dict) else str(org)
        loc = raw.get("jobLocation") or {}
        loc_str = ""
        if isinstance(loc, dict):
            addr = loc.get("address") or {}
            if isinstance(addr, dict):
                loc_str = ", ".join(filter(None, [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")]))
        elif isinstance(loc, list) and loc:
            addr = (loc[0].get("address") or {}) if isinstance(loc[0], dict) else {}
            loc_str = ", ".join(filter(None, [addr.get("addressLocality"), addr.get("addressCountry")]))
        page_url = str(raw.get("url") or raw.get("_page_url") or "")
        return build_normalized_job(
            source_name=self.source_name,
            source_job_id=str(raw.get("identifier", {}).get("value") if isinstance(raw.get("identifier"), dict) else page_url),
            ats_platform=detect_ats_platform(page_url),
            company=company or "Employer",
            title=str(raw.get("title") or ""),
            description_html=str(raw.get("description") or ""),
            location=loc_str,
            raw_employment_type=str(raw.get("employmentType") or ""),
            posting_date=raw.get("datePosted"),
            original_url=page_url,
            application_url=page_url,
            job_roles_cfg=self.job_roles_cfg,
        )
