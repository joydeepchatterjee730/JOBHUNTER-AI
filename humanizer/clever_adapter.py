from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from core.statuses import HumanizationStatus
from core.utils import utc_now_iso
from database.db import Database
from database.models import CandidateProfile
from humanizer.clever_client import CleverOfficialAPIClient
from humanizer.humanization_status import detect_clever_integration_status
from humanizer.humanization_validator import validate_humanized_content


class CleverAdapter:
    """Unified adapter over official API (when configured) and honest manual/widget queue."""

    def __init__(self, db: Database, queue_dir: Path) -> None:
        self.db = db
        self.queue_dir = Path(queue_dir)
        self.queue_dir.mkdir(parents=True, exist_ok=True)
        self.api_client = CleverOfficialAPIClient()

    def status(self) -> dict[str, Any]:
        return detect_clever_integration_status()

    def submit_text(
        self,
        *,
        job_id: str,
        application_id: str | None,
        content_type: str,
        original_text: str,
        profile: CandidateProfile,
    ) -> dict[str, Any]:
        rec_id = f"hum_{uuid.uuid4().hex[:12]}"
        if self.api_client.is_configured():
            res = self.api_client.humanize(original_text)
            if res.get("ok"):
                hum_text = res["humanized_text"]
                valid, issues = validate_humanized_content(original_text, hum_text, profile)
                status = (
                    HumanizationStatus.FACTS_VALIDATED.value
                    if valid
                    else HumanizationStatus.HUMANIZATION_FAILED.value
                )
                rec = {
                    "record_id": rec_id,
                    "job_id": job_id,
                    "application_id": application_id,
                    "content_type": content_type,
                    "original_text": original_text,
                    "humanized_text": hum_text,
                    "integration_mode": "clever_official_api",
                    "status": status,
                    "validation_passed": valid,
                    "validation_issues": issues,
                    "humanized_at": utc_now_iso(),
                }
                self.db.save_humanization_record(rec)
                return rec
            rec = {
                "record_id": rec_id,
                "job_id": job_id,
                "application_id": application_id,
                "content_type": content_type,
                "original_text": original_text,
                "integration_mode": "clever_official_api",
                "status": HumanizationStatus.HUMANIZATION_FAILED.value,
                "error_details": res.get("error"),
            }
            self.db.save_humanization_record(rec)
            return rec

        # Honest blocked state: queue for official web/widget processing
        status_val = HumanizationStatus.CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE.value
        rec = {
            "record_id": rec_id,
            "job_id": job_id,
            "application_id": application_id,
            "content_type": content_type,
            "original_text": original_text,
            "humanized_text": None,
            "integration_mode": "manual_queue",
            "status": status_val,
            "error_details": (
                "No open public REST API on https://cleverhumanizer.ai/api. "
                "Export via `main.py humanize export`, process via official Clever UI/widget, "
                "then import via `main.py humanize import <file.json>`."
            ),
        }
        self.db.save_humanization_record(rec)
        return rec

    def export_pending_bundle(self, out_path: Path | None = None) -> tuple[Path, int]:
        from core.statuses import NON_ACTIONABLE_APPLICATION_STATUSES

        raw_pending = self.db.list_humanization_records(
            status=HumanizationStatus.CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE.value
        ) + self.db.list_humanization_records(status=HumanizationStatus.WAITING_FOR_CLEVER.value)
        pending = []
        for r in raw_pending:
            aid = r.get("application_id")
            if aid:
                app = self.db.get_application(aid)
                if app and app["status"] in NON_ACTIONABLE_APPLICATION_STATUSES:
                    continue
            pending.append(r)
        dest = out_path or (self.queue_dir / "clever_pending_export.json")
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "exported_at": utc_now_iso(),
            "instructions": (
                "Paste each item's `original_text` into https://cleverhumanizer.ai/ (or your official widget), "
                "put the returned text into `humanized_text`, save, and run: "
                "py -3.13 main.py humanize import <this_file>"
            ),
            "items": [
                {
                    "record_id": r["record_id"],
                    "job_id": r["job_id"],
                    "application_id": r["application_id"],
                    "content_type": r["content_type"],
                    "original_text": r["original_text"],
                    "humanized_text": "",
                }
                for r in pending
            ],
        }
        dest.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return dest, len(pending)

    def import_returned_bundle(self, in_path: Path, profile: CandidateProfile) -> dict[str, Any]:
        data = json.loads(Path(in_path).read_text(encoding="utf-8"))
        items = data.get("items", []) if isinstance(data, dict) else data
        stats = {"imported": 0, "validated": 0, "rejected": 0, "skipped_empty": 0}
        for item in items:
            hum_text = (item.get("humanized_text") or "").strip()
            if not hum_text:
                stats["skipped_empty"] += 1
                continue
            orig_text = item.get("original_text", "")
            valid, issues = validate_humanized_content(orig_text, hum_text, profile)
            status = (
                HumanizationStatus.FACTS_VALIDATED.value
                if valid
                else HumanizationStatus.HUMANIZATION_FAILED.value
            )
            self.db.save_humanization_record(
                {
                    "record_id": item["record_id"],
                    "job_id": item["job_id"],
                    "application_id": item.get("application_id"),
                    "content_type": item.get("content_type", "general"),
                    "original_text": orig_text,
                    "humanized_text": hum_text,
                    "integration_mode": "clever_web_manual_import",
                    "status": status,
                    "error_details": "; ".join(issues) if issues else None,
                    "validation_passed": valid,
                    "validation_issues": issues,
                    "humanized_at": utc_now_iso(),
                }
            )
            stats["imported"] += 1
            if valid:
                stats["validated"] += 1
                if item.get("application_id"):
                    self.db.update_application_status(
                        item["application_id"],
                        "CONTENT_VALIDATED",
                        details="Clever returned content imported and passed factual validation",
                        extra_fields={"humanization_status": "HUMANIZED", "content_validated": 1},
                    )
            else:
                stats["rejected"] += 1
        return stats
