from __future__ import annotations

from typing import Any

from core.config import AppConfig
from core.logging_utils import get_logger
from core.statuses import ApplicationStatus
from database.db import Database
from database.models import CandidateProfile
from job_engine.adapters.base import JobSourceAdapter
from job_engine.deduplication import deduplicate_batch
from job_engine.freshness_filter import is_within_overlap_window
from job_engine.job_parser import extract_job_requirements
from job_engine.job_scoring import score_job
from job_engine.source_manager import SourceManager
from job_engine.source_registry import build_adapters


class DiscoveryEngine:
    """Incremental, fault-isolated multi-source job discovery and evaluation engine."""

    def __init__(self, db: Database, config: AppConfig, adapters: list[JobSourceAdapter] | None = None) -> None:
        self.db = db
        self.config = config
        self.logger = get_logger("job_engine.discovery", config.logs_dir)
        self.source_manager = SourceManager(db, config)
        self.source_manager.sync_registry()
        self.adapters = adapters if adapters is not None else build_adapters(config)

    def discover(self, max_per_source: int | None = None) -> dict[str, Any]:
        disc_cfg = self.config.preferences.get("discovery") or {}
        overlap_hours = int(disc_cfg.get("overlap_window_hours", 24))
        max_total = int(disc_cfg.get("max_new_jobs_per_run", 200))
        per_source = max_per_source or max(20, max_total // max(1, len(self.adapters)))

        stats: dict[str, Any] = {
            "jobs_discovered": 0,
            "jobs_new": 0,
            "jobs_updated": 0,
            "duplicates_in_batch": 0,
            "sources": {},
        }
        batch: list[dict[str, Any]] = []
        import uuid
        from core.utils import utc_now_iso

        for adapter in self.adapters:
            src_name = adapter.source_name
            sync_state = self.db.get_source_sync_state(src_name) or {}
            last_success = sync_state.get("last_success_at")
            scan_start = utc_now_iso()
            try:
                raw_jobs = adapter.search_jobs(since_iso=last_success, max_results=per_source)
                normalized_dicts: list[dict[str, Any]] = []
                for raw in raw_jobs:
                    details = adapter.get_job_details(raw)
                    norm = adapter.normalize_job(details)
                    if not is_within_overlap_window(norm.posting_date, last_success, overlap_hours):
                        continue
                    normalized_dicts.append(norm.model_dump())

                batch.extend(normalized_dicts)
                self.db.update_source_sync_state(src_name, success=True, jobs_found=len(normalized_dicts))
                scan_end = utc_now_iso()
                stats["sources"][src_name] = {
                    "status": "SUCCESS",
                    "found": len(normalized_dicts),
                    "scan_start": scan_start,
                    "scan_end": scan_end,
                    "failed_requests": 0,
                    "error": None,
                }
                try:
                    with self.db.transaction() as conn:
                        conn.execute(
                            """
                            INSERT INTO source_scan_logs (
                                scan_id, run_id, source_name, scan_start, scan_end,
                                http_result, postings_discovered, new_postings, updated_postings,
                                duplicates, failed_requests, error_details
                            ) VALUES (?, NULL, ?, ?, ?, 'SUCCESS', ?, 0, 0, 0, 0, NULL)
                            """,
                            (f"scan_{uuid.uuid4().hex[:10]}", src_name, scan_start, scan_end, len(normalized_dicts)),
                        )
                except Exception:
                    pass
                self.logger.info(f"Source {src_name}: discovered {len(normalized_dicts)} candidate postings")
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                scan_end = utc_now_iso()
                # Never advance last_success_at on failure
                self.db.update_source_sync_state(src_name, success=False, error_message=msg)
                stats["sources"][src_name] = {
                    "status": "FAILED",
                    "found": 0,
                    "scan_start": scan_start,
                    "scan_end": scan_end,
                    "failed_requests": 1,
                    "error": msg,
                }
                try:
                    with self.db.transaction() as conn:
                        conn.execute(
                            """
                            INSERT INTO source_scan_logs (
                                scan_id, run_id, source_name, scan_start, scan_end,
                                http_result, postings_discovered, new_postings, updated_postings,
                                duplicates, failed_requests, error_details
                            ) VALUES (?, NULL, ?, ?, ?, 'FAILED', 0, 0, 0, 0, 1, ?)
                            """,
                            (f"scan_{uuid.uuid4().hex[:10]}", src_name, scan_start, scan_end, msg),
                        )
                except Exception:
                    pass
                self.logger.warning(f"Source {src_name} failed (continuing other sources): {msg}")

        unique_batch, dup_count = deduplicate_batch(batch)
        stats["duplicates_in_batch"] = dup_count
        stats["jobs_discovered"] = len(batch)

        for job_dict in unique_batch[:max_total]:
            job_id, is_new, jd_changed = self.db.upsert_job(job_dict)
            if is_new:
                stats["jobs_new"] += 1
            elif jd_changed:
                stats["jobs_updated"] += 1
                self.logger.info(f"Job JD updated (new version stored): {job_id}")

        return stats

    def evaluate_pending(self, profile: CandidateProfile, limit: int | None = None) -> dict[str, Any]:
        disc_cfg = self.config.preferences.get("discovery") or {}
        max_eval = limit or int(disc_cfg.get("max_jobs_to_evaluate_per_run", 50))
        min_score = float((self.config.preferences.get("thresholds") or {}).get("minimum_fit_score", 50.0))
        auth_mode = str(self.config.application_policy.get("mode", "MODE_1_PREPARE_ONLY"))

        unscored = self.db.get_unscored_jobs(limit=max_eval)
        stats = {"evaluated": 0, "eligible": 0, "rejected": 0, "not_eligible": 0}

        for job in unscored:
            reqs = extract_job_requirements(job)
            self.db.save_job_requirements(job["job_id"], reqs)
            score = score_job(job, profile, self.config.job_roles, self.config.preferences, reqs)
            self.db.save_job_score(job["job_id"], score)
            stats["evaluated"] += 1

            app = self.db.get_or_create_application(job["job_id"], authorization_mode=auth_mode)
            if not score["eligible"]:
                stats["not_eligible"] += 1
                if app["status"] == ApplicationStatus.DISCOVERED.value:
                    self.db.update_application_status(
                        app["application_id"],
                        ApplicationStatus.NOT_ELIGIBLE.value,
                        details=score["explanation"],
                    )
            elif score["overall_score"] >= min_score:
                stats["eligible"] += 1
                if app["status"] == ApplicationStatus.DISCOVERED.value:
                    self.db.update_application_status(
                        app["application_id"],
                        ApplicationStatus.ELIGIBLE.value,
                        details=score["explanation"],
                    )
            else:
                stats["rejected"] += 1
                if app["status"] == ApplicationStatus.DISCOVERED.value:
                    self.db.update_application_status(
                        app["application_id"],
                        ApplicationStatus.REJECTED.value,
                        details=f"Score {score['overall_score']} below threshold {min_score}",
                    )
        return stats
