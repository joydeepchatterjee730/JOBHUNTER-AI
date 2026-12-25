from __future__ import annotations

import time
from typing import Any

import httpx

from database.models import NormalizedJob
from job_engine.adapters.base import JobSourceAdapter
from job_engine.job_normalizer import build_normalized_job


class AshbyAdapter(JobSourceAdapter):
    """Official public Ashby Job Postings API adapter.

    Endpoint: https://api.ashbyhq.com/posting-api/job-board/{board_name}?includeCompensation=true
    """

    source_name = "ashby"
    ats_platform = "ashby"
    classification = "FULLY_SUPPORTED"
    apply_classification = "LIMITED_BROWSER_AUTOMATION"

    def __init__(
        self,
        boards: list[str] | None = None,
        job_roles_cfg: dict[str, Any] | None = None,
        timeout: float = 20.0,
        request_delay: float = 0.8,
    ) -> None:
        self.boards = boards or []
        self.job_roles_cfg = job_roles_cfg or {}
        self.timeout = timeout
        self.request_delay = request_delay

    def search_jobs(self, since_iso: str | None = None, max_results: int = 100) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        if not self.boards:
            return results
        per_board_cap = max(5, max_results // max(1, len(self.boards)))
        with httpx.Client(timeout=self.timeout, headers={"User-Agent": "JOBHUNTER-AI/1.0"}) as client:
            for board in self.boards:
                if len(results) >= max_results:
                    break
                url = f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true"
                try:
                    resp = client.get(url)
                except Exception:
                    continue
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                jobs = [it for it in payload.get("jobs", []) if it.get("isListed") is not False]

                def _rank(j: dict[str, Any]) -> tuple[int, str]:
                    t = str(j.get("title") or "").lower()
                    loc = str(j.get("location") or "").lower()
                    is_tech = any(k in t for k in ("engineer", "developer", "intern", "ml", "ai", "data", "product", "software", "backend", "full stack", "frontend", "scientist"))
                    is_entry = any(k in t for k in ("intern", "junior", "associate", "graduate", "new grad", "entry"))
                    is_india = any(k in loc for k in ("india", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "mumbai", "delhi", "remote")) or bool(j.get("isRemote"))
                    score = (0 if is_tech else 2) + (0 if is_entry else 1) + (0 if is_india else 1)
                    return (score, str(j.get("publishedAt") or ""))

                taken = 0
                for item in sorted(jobs, key=_rank):
                    item["_board_name"] = board
                    results.append(item)
                    taken += 1
                    if taken >= per_board_cap or len(results) >= max_results:
                        break
                if self.request_delay > 0:
                    time.sleep(self.request_delay)
        return results

    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        return raw_or_id if isinstance(raw_or_id, dict) else {"id": raw_or_id}

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        board = str(raw.get("_board_name") or "ashby")
        comp = raw.get("compensation") or {}
        salary = ""
        if isinstance(comp, dict):
            salary = str(comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary") or "")
        workplace = str(raw.get("workplaceType") or "")
        if not workplace and raw.get("isRemote"):
            workplace = "Remote"
        job_url = str(raw.get("jobUrl") or "")
        apply_url = str(raw.get("applyUrl") or job_url)
        source_job_id = str(raw.get("id") or job_url.rsplit("/", 1)[-1] or raw.get("title", ""))
        return build_normalized_job(
            source_name=self.source_name,
            source_job_id=f"{board}:{source_job_id}",
            ats_platform=self.ats_platform,
            company=board.replace("-", " ").title(),
            title=str(raw.get("title") or ""),
            description_plain=str(raw.get("descriptionPlain") or ""),
            description_html=str(raw.get("descriptionHtml") or ""),
            location=str(raw.get("location") or ""),
            raw_employment_type=str(raw.get("employmentType") or ""),
            salary=salary,
            posting_date=raw.get("publishedAt"),
            original_url=job_url,
            application_url=apply_url,
            work_mode_override=workplace or None,
            job_roles_cfg=self.job_roles_cfg,
        )
