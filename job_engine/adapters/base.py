from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from database.models import NormalizedJob


class JobSourceAdapter(ABC):
    """Consistent interface for every job source adapter."""

    source_name: str = "base"
    ats_platform: str = "unknown"
    classification: str = "DISCOVERY_ONLY"
    apply_classification: str = "MANUAL_AUTHORIZATION_REQUIRED"

    @abstractmethod
    def search_jobs(self, since_iso: str | None = None, max_results: int = 100) -> list[dict[str, Any]]:
        """Discover raw job records from the source."""

    @abstractmethod
    def get_job_details(self, raw_or_id: dict[str, Any] | str) -> dict[str, Any]:
        """Fetch or return full job details including description."""

    @abstractmethod
    def normalize_job(self, raw: dict[str, Any]) -> NormalizedJob:
        """Convert raw source payload into NormalizedJob."""

    def get_application_url(self, raw: dict[str, Any]) -> str:
        return str(raw.get("application_url") or raw.get("url") or "")

    def check_source_status(self) -> dict[str, Any]:
        return {
            "source_name": self.source_name,
            "classification": self.classification,
            "apply_classification": self.apply_classification,
            "status": "configured",
        }
