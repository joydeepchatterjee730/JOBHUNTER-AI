from __future__ import annotations

import time
from typing import Any

import httpx

from database.models import NormalizedJob
from job_engine.adapters.base import JobSourceAdapter
from job_engine.job_normalizer import build_normalized_job


class GreenhouseAdapter(JobSourceAdapter):
    """Official public Greenhouse Job Board API adapter.

    Endpoint: https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true
    """

    source_name = "greenhouse"
    ats_platform = "greenhouse"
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
                url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
                try:
                    resp = client.get(url)
                except Exception:
                    continue
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                jobs = payload.get("jobs", [])
                # Prefer tech/AI/data/product/intern titles before unrelated departments
                def _rank(j: dict[str, Any]) -> tuple[int, str]:
                    t = str(j.get("title") or "").lower()
                    loc = str((j.get("location") or {}).get("name") or "").lower()
                    is_tech = any(k in t for k in ("engineer", "developer", "intern", "ml", "ai", "data", "product", "software", "backend", "full stack", "frontend", "scientist"))
                    is_entry = any(k in t for k in ("intern", "junior", "associate", "graduate", "new grad", "entry"))
                    is_india = any(k in loc for k in ("india", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "mumbai", "delhi", "remote"))
                    score = (0 if is_tech else 2) + (0 if is_entry else 1) + (0 if is_india else 1)
                    return (score, str(j.get("updated_at") or ""))

                jobs_sorted = sorted(jobs, key=_rank)
                taken = 0
                for item in jobs_sorted:
                    item["_board_token"] = board
                    results.append(item)
                    taken += 1
                    if taken >= per_board_cap or len(results) >= max_results:
                        break
                if self.request_delay > 0:
                    time.sleep(self.request_delay)
        return results

    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        if isinstance(raw_or_id, dict) and raw_or_id.get("content"):
            return raw_or_id
        if isinstance(raw_or_id, dict):
            board = raw_or_id.get("_board_token", "")
            job_id = raw_or_id.get("id", "")
        else:
            board, _, job_id = raw_or_id.partition(":")
        if not board or not job_id:
            return raw_or_id if isinstance(raw_or_id, dict) else {}
        url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}"
        with httpx.Client(timeout=self.timeout) as client:
            r = client.get(url)
            if r.status_code == 200:
                data = r.json()
                data["_board_token"] = board
                return data
        return raw_or_id if isinstance(raw_or_id, dict) else {}

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        board = str(raw.get("_board_token") or raw.get("company") or "greenhouse")
        loc_obj = raw.get("location") or {}
        location = loc_obj.get("name", "") if isinstance(loc_obj, dict) else str(loc_obj)
        abs_url = str(raw.get("absolute_url") or "")
        return build_normalized_job(
            source_name=self.source_name,
            source_job_id=f"{board}:{raw.get('id', '')}",
            ats_platform=self.ats_platform,
            company=raw.get("company_name") or board.replace("-", " ").title(),
            title=str(raw.get("title") or ""),
            description_html=str(raw.get("content") or ""),
            location=location,
            posting_date=raw.get("updated_at") or raw.get("first_published"),
            original_url=abs_url,
            application_url=abs_url,
            job_roles_cfg=self.job_roles_cfg,
        )
