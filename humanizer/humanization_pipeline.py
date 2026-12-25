from __future__ import annotations

from pathlib import Path
from typing import Any

from database.db import Database
from database.models import CandidateProfile
from humanizer.clever_adapter import CleverAdapter


class HumanizationPipeline:
    """Runs generated application content through Clever AI integration + validation."""

    def __init__(self, db: Database, queue_dir: Path) -> None:
        self.db = db
        self.adapter = CleverAdapter(db, queue_dir)

    def process_bundle(
        self,
        *,
        job_id: str,
        application_id: str,
        contents: dict[str, str],
        profile: CandidateProfile,
    ) -> dict[str, Any]:
        results: dict[str, Any] = {}
        all_validated = True
        any_blocked = False
        for content_type, text in contents.items():
            if not (text or "").strip():
                continue
            rec = self.adapter.submit_text(
                job_id=job_id,
                application_id=application_id,
                content_type=content_type,
                original_text=text,
                profile=profile,
            )
            results[content_type] = rec
            if rec["status"] != "FACTS_VALIDATED":
                all_validated = False
            if "BLOCKED" in rec["status"] or rec["status"] == "WAITING_FOR_CLEVER":
                any_blocked = True
        return {
            "all_validated": all_validated,
            "any_blocked": any_blocked,
            "records": results,
            "summary_status": (
                "HUMANIZED"
                if all_validated
                else ("WAITING_FOR_CLEVER" if any_blocked else "HUMANIZATION_FAILED")
            ),
        }
