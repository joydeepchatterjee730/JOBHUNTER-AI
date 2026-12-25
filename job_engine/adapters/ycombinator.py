from __future__ import annotations

import json
import re
from typing import Any

import httpx

from database.models import NormalizedJob
from job_engine.adapters.base import JobSourceAdapter
from job_engine.company_lookup import detect_ats_platform
from job_engine.job_normalizer import build_normalized_job


class YCombinatorAdapter(JobSourceAdapter):
    """Polite discovery-only parser for public YC Jobs Inertia.js data-page payload."""

    source_name = "ycombinator"
    ats_platform = "ycombinator"
    classification = "DISCOVERY_ONLY"
    apply_classification = "MANUAL_AUTHORIZATION_REQUIRED"

    def __init__(
        self,
        url: str = "https://www.ycombinator.com/jobs",
        job_roles_cfg: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.url = url
        self.job_roles_cfg = job_roles_cfg or {}
        self.timeout = timeout

    def parse_inertia_jobs(self, html_text: str) -> list[dict[str, Any]]:
        m = re.search(r'data-page="([^"]+)"', html_text)
        if not m:
            return []
        import html as html_lib

        raw_json = html_lib.unescape(m.group(1))
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError:
            return []
        props = data.get("props") or {}
        jobs = props.get("jobPostings") or props.get("jobs") or []
        return jobs if isinstance(jobs, list) else []

    def search_jobs(self, since_iso: str | None = None, max_results: int = 50) -> list[dict[str, Any]]:
        with httpx.Client(timeout=self.timeout, headers={"User-Agent": "JOBHUNTER-AI/1.0"}) as client:
            resp = client.get(self.url, follow_redirects=True)
            if resp.status_code != 200:
                return []
            return self.parse_inertia_jobs(resp.text)[:max_results]

    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        return raw_or_id if isinstance(raw_or_id, dict) else {"id": raw_or_id}

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        from core.utils import parse_iso_datetime

        company = raw.get("companyName") or (raw.get("company") or {}).get("name") or "YC Startup"
        url = str(raw.get("url") or raw.get("applyUrl") or "")
        if url.startswith("/"):
            url = f"https://www.ycombinator.com{url}"
        raw_date = raw.get("createdAt") or raw.get("publishedAt")
        iso_date = str(raw_date) if (raw_date and parse_iso_datetime(str(raw_date))) else None
        job = build_normalized_job(
            source_name=self.source_name,
            source_job_id=str(raw.get("id") or url),
            ats_platform=detect_ats_platform(url),
            company=str(company),
            title=str(raw.get("title") or ""),
            description_plain=str(raw.get("description") or raw.get("snippet") or ""),
            location=str(raw.get("location") or ""),
            raw_employment_type=str(raw.get("type") or ""),
            salary=str(raw.get("salaryRange") or ""),
            posting_date=iso_date,
            original_url=url,
            application_url=url,
            job_roles_cfg=self.job_roles_cfg,
        )
        if not iso_date and raw_date:
            job.eligibility_notes = f"YC relative date: {raw_date}"
        return job
