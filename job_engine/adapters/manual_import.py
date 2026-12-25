from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from database.models import NormalizedJob
from job_engine.adapters.base import JobSourceAdapter
from job_engine.company_lookup import detect_ats_platform
from job_engine.job_normalizer import build_normalized_job


class ManualImportAdapter(JobSourceAdapter):
    """Imports user-saved jobs from restricted portals (LinkedIn, Handshake, Wellfound, Naukri, Indeed)."""

    source_name = "manual_import"
    ats_platform = "manual"
    classification = "MANUAL_AUTHORIZATION_REQUIRED"
    apply_classification = "MANUAL_AUTHORIZATION_REQUIRED"

    def __init__(
        self,
        import_path: Path | None = None,
        job_roles_cfg: dict[str, Any] | None = None,
    ) -> None:
        self.import_path = Path(import_path) if import_path else None
        self.job_roles_cfg = job_roles_cfg or {}

    def search_jobs(self, since_iso: str | None = None, max_results: int = 100) -> list[dict[str, Any]]:
        if not self.import_path or not self.import_path.exists():
            return []
        data = json.loads(self.import_path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else data.get("jobs", [])
        return items[:max_results]

    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        return raw_or_id if isinstance(raw_or_id, dict) else {"id": raw_or_id}

    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        url = str(raw.get("application_url") or raw.get("url") or "")
        return build_normalized_job(
            source_name=self.source_name,
            source_job_id=str(raw.get("id") or url or f"{raw.get('company')}_{raw.get('title')}"),
            ats_platform=detect_ats_platform(url),
            company=str(raw.get("company") or "Unknown"),
            title=str(raw.get("title") or "Untitled Role"),
            description_plain=str(raw.get("description") or ""),
            location=str(raw.get("location") or ""),
            raw_employment_type=str(raw.get("employment_type") or ""),
            salary=str(raw.get("salary") or ""),
            posting_date=raw.get("posting_date"),
            original_url=str(raw.get("url") or url),
            application_url=url,
            job_roles_cfg=self.job_roles_cfg,
        )
