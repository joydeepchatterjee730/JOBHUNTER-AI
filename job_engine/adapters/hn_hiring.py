from __future__ import annotations

import re
from typing import Any

import httpx

from core.utils import strip_html
from database.models import NormalizedJob
from job_engine.adapters.base import JobSourceAdapter
from job_engine.company_lookup import detect_ats_platform
from job_engine.job_normalizer import build_normalized_job


class HNHiringAdapter(JobSourceAdapter):
    """Uses official public Hacker News Algolia Search API for 'Ask HN: Who is hiring?' threads."""

    source_name = "hn_hiring"
    ats_platform = "direct_career"
    classification = "DISCOVERY_ONLY"
    apply_classification = "LIMITED_BROWSER_AUTOMATION"

    def __init__(
        self,
        api_url: str = "https://hn.algolia.com/api/v1/search",
        job_roles_cfg: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.api_url = api_url
        self.job_roles_cfg = job_roles_cfg or {}
        self.timeout = timeout

    def search_jobs(self, since_iso: str | None = None, max_results: int = 40) -> list[dict[str, Any]]:
        # Use search_by_date so we always fetch the latest monthly 'Who is hiring?' thread
        by_date_url = self.api_url.replace("/search", "/search_by_date") if self.api_url.endswith("/search") else self.api_url
        with httpx.Client(timeout=self.timeout, headers={"User-Agent": "JOBHUNTER-AI/1.0"}) as client:
            r = client.get(
                by_date_url,
                params={"query": "Ask HN: Who is hiring?", "tags": "story,author_whoishiring", "hitsPerPage": 3},
            )
            if r.status_code != 200:
                return []
            hits = r.json().get("hits") or []
            if not hits:
                return []
            story_id = hits[0].get("objectID")
            if not story_id:
                return []
            c_resp = client.get(
                self.api_url,
                params={"tags": f"comment,story_{story_id}", "hitsPerPage": min(max_results, 100)},
            )
            if c_resp.status_code != 200:
                return []
            comments = c_resp.json().get("hits") or []
            return [c for c in comments if c.get("parent_id") == int(story_id)][:max_results]

    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        return raw_or_id if isinstance(raw_or_id, dict) else {"objectID": raw_or_id}

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        raw_html = (raw.get("comment_text") or "").replace("<p>", "\n").replace("<br>", "\n").replace("<br/>", "\n")
        text = strip_html(raw_html)
        first_line = text.splitlines()[0] if text else ""
        parts = [p.strip() for p in first_line.split("|")]
        company = parts[0] if parts else "HN Startup"
        title = parts[1] if len(parts) > 1 else "Software / AI Engineer"
        location = parts[2] if len(parts) > 2 else ""
        urls = re.findall(r"https?://[^\s<>\"')]+", text)
        app_url = urls[0].rstrip(".,;:") if urls else f"https://news.ycombinator.com/item?id={raw.get('objectID', '')}"
        return build_normalized_job(
            source_name=self.source_name,
            source_job_id=str(raw.get("objectID") or ""),
            ats_platform=detect_ats_platform(app_url),
            company=company[:80],
            title=title[:120],
            description_plain=text,
            location=location[:100],
            posting_date=raw.get("created_at"),
            original_url=f"https://news.ycombinator.com/item?id={raw.get('objectID', '')}",
            application_url=app_url,
            job_roles_cfg=self.job_roles_cfg,
        )
