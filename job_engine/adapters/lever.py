from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import httpx

from database.models import NormalizedJob
from job_engine.adapters.base import JobSourceAdapter
from job_engine.job_normalizer import build_normalized_job


class LeverAdapter(JobSourceAdapter):
    """Official public Lever Postings API adapter.

    Endpoint: https://api.lever.co/v0/postings/{account_name}?mode=json
    """

    source_name = "lever"
    ats_platform = "lever"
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
                url = f"https://api.lever.co/v0/postings/{board}?mode=json"
                try:
                    resp = client.get(url)
                except Exception:
                    continue
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                if not isinstance(payload, list):
                    continue

                def _rank(j: dict[str, Any]) -> tuple[int, int]:
                    t = str(j.get("text") or "").lower()
                    loc = str((j.get("categories") or {}).get("location") or "").lower()
                    is_tech = any(k in t for k in ("engineer", "developer", "intern", "ml", "ai", "data", "product", "software", "backend", "full stack", "frontend", "scientist"))
                    is_entry = any(k in t for k in ("intern", "junior", "associate", "graduate", "new grad", "entry"))
                    is_india = any(k in loc for k in ("india", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "mumbai", "delhi", "remote"))
                    score = (0 if is_tech else 2) + (0 if is_entry else 1) + (0 if is_india else 1)
                    return (score, -int(j.get("createdAt") or 0))

                taken = 0
                for item in sorted(payload, key=_rank):
                    item["_board_slug"] = board
                    results.append(item)
                    taken += 1
                    if taken >= per_board_cap or len(results) >= max_results:
                        break
                if self.request_delay > 0:
                    time.sleep(self.request_delay)
        return results

    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        if isinstance(raw_or_id, dict) and (raw_or_id.get("descriptionPlain") or raw_or_id.get("description")):
            return raw_or_id
        if isinstance(raw_or_id, dict):
            board = raw_or_id.get("_board_slug", "")
            pid = raw_or_id.get("id", "")
        else:
            board, _, pid = raw_or_id.partition(":")
        if not board or not pid:
            return raw_or_id if isinstance(raw_or_id, dict) else {}
        url = f"https://api.lever.co/v0/postings/{board}/{pid}"
        with httpx.Client(timeout=self.timeout) as client:
            r = client.get(url)
            if r.status_code == 200:
                data = r.json()
                data["_board_slug"] = board
                return data
        return raw_or_id if isinstance(raw_or_id, dict) else {}

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        board = str(raw.get("_board_slug") or "lever")
        cats = raw.get("categories") or {}
        location = str(cats.get("location") or "")
        commitment = str(cats.get("commitment") or "")
        workplace = str(raw.get("workplaceType") or "").strip().title() or None
        created_ms = raw.get("createdAt")
        posting_date = None
        if isinstance(created_ms, (int, float)) and created_ms > 0:
            posting_date = datetime.fromtimestamp(created_ms / 1000.0, tz=timezone.utc).replace(microsecond=0).isoformat()
        lists_text = "\n".join(
            f"{sec.get('text', '')}\n{sec.get('content', '')}" for sec in (raw.get("lists") or [])
        )
        desc_plain = "\n\n".join(
            filter(None, [str(raw.get("descriptionPlain") or ""), lists_text, str(raw.get("additionalPlain") or "")])
        )
        desc_html = "\n".join(
            filter(None, [str(raw.get("description") or ""), str(raw.get("additional") or "")])
        )
        hosted_url = str(raw.get("hostedUrl") or "")
        apply_url = str(raw.get("applyUrl") or hosted_url)
        return build_normalized_job(
            source_name=self.source_name,
            source_job_id=f"{board}:{raw.get('id', '')}",
            ats_platform=self.ats_platform,
            company=board.replace("-", " ").title(),
            title=str(raw.get("text") or ""),
            description_plain=desc_plain,
            description_html=desc_html,
            location=location,
            raw_employment_type=commitment,
            posting_date=posting_date,
            original_url=hosted_url,
            application_url=apply_url,
            work_mode_override=workplace,
            job_roles_cfg=self.job_roles_cfg,
        )
