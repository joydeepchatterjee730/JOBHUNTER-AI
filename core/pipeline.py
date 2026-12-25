from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ai_engine.orchestrator import AIOrchestrator
from application_engine.adapters.email_app import extract_apply_email
from application_engine.email_pipeline import EmailApplicationPipeline
from application_engine.retry_manager import RetryManager
from application_engine.submission_controller import SubmissionController
from core.config import AppConfig, ensure_directories
from core.logging_utils import get_logger
from core.statuses import ApplicationStatus, PASSED_HUMANIZATION_STATUSES
from core.utils import safe_filename
from database.db import Database
from humanizer.clever_browser import CleverStandaloneBrowserAutomator
from humanizer.clever_workbench import CleverWorkbench
from humanizer.humanization_pipeline import HumanizationPipeline
from job_engine.discovery import DiscoveryEngine
from profile_engine.profile_manager import ProfileManager
from quality_engine.application_validation import validate_application_package
from resume_engine.resume_tailor import ResumeTailor
from tracker.excel_manager import ExcelTrackerManager


class JobHunterPipeline:
    """Persistent, incremental end-to-end JOBHUNTER AI orchestrator."""

    def __init__(self, config: AppConfig, adapters: list | None = None) -> None:
        self.config = config
        ensure_directories(config.root)
        self.logger = get_logger("jobhunter.pipeline", config.logs_dir)
        self.db = Database(config.db_path)
        self.profile_mgr = ProfileManager(config.profile_path, self.db)
        self.discovery = DiscoveryEngine(self.db, config, adapters=adapters)
        self.ai = AIOrchestrator(self.db, config)
        self.resume_tailor = ResumeTailor(self.db, self.ai, config.tailored_resumes_dir)
        self.humanizer = HumanizationPipeline(self.db, config.clever_queue_dir)
        self.clever_browser = CleverStandaloneBrowserAutomator(
            self.db, config.root / "browser_data" / "clever_chrome_profile", channel="chrome"
        )
        self.clever_workbench = CleverWorkbench(self.db)
        self.submitter = SubmissionController(self.db, config)
        self.email_pipeline = EmailApplicationPipeline(self.db, config)
        self.tracker = ExcelTrackerManager(self.db, config.tracker_path)
        self.retry_mgr = RetryManager(self.db)

    def run_full_workflow(
        self,
        *,
        skip_browser: bool = False,
        max_prepare: int | None = None,
        batch_approved: bool = False,
        use_clever_browser: bool = False,
        clever_headless: bool = True,
    ) -> dict[str, Any]:
        recovered = self.db.recover_interrupted_tasks()
        run_id = self.db.start_run("run")
        if recovered:
            self.logger.info(f"Recovered {recovered} interrupted task/application record(s) from previous run.")

        profile = self.profile_mgr.load()
        disc_stats = self.discovery.discover()
        eval_stats = self.discovery.evaluate_pending(profile)
        self.clever_workbench.reconcile_queue()

        disc_cfg = self.config.preferences.get("discovery") or {}
        email_cfg = (self.config.application_policy or {}).get("email_automation") or {}
        prep_limit = max_prepare if max_prepare is not None else int(disc_cfg.get("max_applications_to_prepare_per_run", 20))
        resume_limit = int(disc_cfg.get("max_resumes_per_run", prep_limit))
        email_limit = int(email_cfg.get("max_emails_per_run", 5))
        sub_limit = int(disc_cfg.get("max_applications_to_submit_per_run", 10))
        hard_block_unhum = bool((self.config.preferences.get("humanizer") or {}).get("hard_block_unhumanized", True))
        auth_is_unknown = (profile.work_authorization or "").strip().upper() in ("", "UNKNOWN")

        all_eligible_backlog = self.db.list_applications(status=ApplicationStatus.ELIGIBLE.value)
        from job_engine.freshness_filter import classify_remote_scope

        def _is_compatible_scope(row: dict[str, Any]) -> bool:
            if not auth_is_unknown:
                return True
            scope = str(row.get("remote_scope") or "")
            if scope in ("", "unknown"):
                sc = classify_remote_scope(row.get("location") or "", "", row.get("work_mode") or "")
                scope = str(sc["remote_scope"])
            return scope in {"india_onsite_or_hybrid", "india_remote", "worldwide_remote", "remote_unverified"}

        # Filter backlog to avoid wasting resumes on CLOSED/EXPIRED/STALE or non-India roles while work_auth=UNKNOWN
        eligible_apps = [
            a for a in all_eligible_backlog
            if str(a.get("listing_status") or "") not in {"CLOSED", "EXPIRED", "STALE", "DUPLICATE"}
            and _is_compatible_scope(a)
            and not a.get("resume_id")
        ][:prep_limit]

        resumes_generated = 0
        apps_prepared = 0
        clever_stats: dict[str, Any] = {"enabled": use_clever_browser, "processed": 0, "humanized_valid": 0, "paused_reason": None}
        emails_attempted = 0
        apps_submitted = 0
        apps_verified = 0
        apps_blocked = 0
        apps_failed = 0

        # Stage A: prepare tailored packages ONLY for genuinely compatible apps lacking a resume
        for app_row in eligible_apps:
            if resumes_generated >= resume_limit:
                break
            app_id = app_row["application_id"]
            job = self.db.get_job(app_row["job_id"])
            if not job:
                continue
            matched = json.loads(app_row.get("matched_skills_json") or "[]")
            res_out = self.resume_tailor.build_tailored_resume(profile, job, matched_skills=matched)
            resumes_generated += 1

            cover_text, _ = self.ai.generate_cover_letter(profile, job, matched)
            cl_path = self.config.cover_letters_dir / f"{safe_filename(job['company'], 24)}_{safe_filename(job['title'], 28)}_CoverLetter.txt"
            cl_path.parent.mkdir(parents=True, exist_ok=True)
            cl_path.write_text(cover_text, encoding="utf-8")

            self.db.update_application_status(
                app_id,
                ApplicationStatus.RESUME_GENERATED.value,
                details=f"Tailored resume generated (ATS={res_out['ats']['ats_score']}%)",
                extra_fields={"resume_id": res_out["resume_id"], "cover_letter_path": str(cl_path)},
            )
            hum_res = self.humanizer.process_bundle(
                job_id=job["job_id"],
                application_id=app_id,
                contents={"summary": res_out["summary"], "cover_letter": cover_text},
                profile=profile,
            )
            hum_status = hum_res["summary_status"]
            if hum_status == "WAITING_FOR_CLEVER":
                self.db.update_application_status(
                    app_id,
                    ApplicationStatus.WAITING_FOR_CLEVER.value,
                    details="Queued for standalone Clever AI Playwright automation.",
                    extra_fields={"humanization_status": hum_status, "content_validated": 0},
                )
            apps_prepared += 1

        # Stage B: run standalone Clever Playwright automator across queued pending documents (NO fake API!)
        if use_clever_browser:
            clever_stats = self.clever_browser.run_queue(profile, headless=clever_headless, max_items=max(2, prep_limit * 2))
            clever_stats["enabled"] = True

        # Stage C: validate & route ready applications (WAITING_FOR_CLEVER that passed ALL sections + CONTENT_VALIDATED)
        ready_candidates = (
            self.db.list_applications(status=ApplicationStatus.CONTENT_VALIDATED.value)
            + self.db.list_applications(status=ApplicationStatus.WAITING_FOR_CLEVER.value)
        )
        for app_row in ready_candidates:
            app_id = app_row["application_id"]
            job = self.db.get_job(app_row["job_id"])
            if not job:
                continue
            hum_status = str(app_row.get("humanization_status") or "")
            if hard_block_unhum and hum_status not in PASSED_HUMANIZATION_STATUSES:
                apps_blocked += 1
                continue
            cover_text = ""
            if app_row.get("cover_letter_path") and Path(app_row["cover_letter_path"]).exists():
                cover_text = Path(app_row["cover_letter_path"]).read_text(encoding="utf-8")
            val_ok, val_issues = validate_application_package(
                profile=profile,
                job=job,
                resume_pdf_path=app_row.get("resume_pdf_path"),
                cover_letter_text=cover_text,
                summary_text=profile.summary or "",
                humanization_status=hum_status,
                require_clever_humanized=hard_block_unhum,
            )
            if not val_ok:
                apps_blocked += 1
                continue
            apply_email = extract_apply_email(job.get("description") or "", ats_platform=job.get("ats_platform"))
            if apply_email and emails_attempted < email_limit:
                is_dry = str(self.config.application_policy.get("mode", "MODE_1_PREPARE_ONLY")) == "MODE_1_PREPARE_ONLY"
                emails_attempted += 1
                em_res = self.email_pipeline.evaluate_and_execute_single(
                    application_id=app_id,
                    profile=profile,
                    dry_run=is_dry,
                    batch_approved=batch_approved,
                )
                if em_res.get("sent"):
                    apps_submitted += 1
                elif em_res.get("status") == "FAILED":
                    apps_failed += 1
                else:
                    apps_blocked += 1
            elif not skip_browser and apps_submitted < sub_limit:
                sub_res = self.submitter.process_application(
                    app_row=app_row,
                    profile=profile,
                    cover_letter_text=cover_text,
                    batch_approved=batch_approved,
                )
                if sub_res.get("status") == "APPLIED":
                    apps_submitted += 1
                    apps_verified += 1
                elif sub_res.get("status") == "SUBMISSION_UNVERIFIED":
                    apps_submitted += 1
                elif sub_res.get("status") == "FAILED":
                    apps_failed += 1
                else:
                    apps_blocked += 1

        # Always keep single Excel tracker synced with authoritative SQLite
        tracker_path = self.tracker.sync()
        stats = {
            "run_id": run_id,
            "recovered_tasks": recovered,
            "jobs_discovered": disc_stats["jobs_discovered"],
            "jobs_new": disc_stats["jobs_new"],
            "jobs_updated": disc_stats["jobs_updated"],
            "jobs_eligible": eval_stats["eligible"],  # newly discovered & evaluated in THIS run
            "jobs_newly_eligible_this_run": eval_stats["eligible"],
            "eligible_backlog_total": len(all_eligible_backlog),
            "eligible_compatible_unprepared": len(eligible_apps),
            "resumes_generated": resumes_generated,
            "apps_prepared": apps_prepared,
            "clever_browser_processed": clever_stats.get("processed", 0),
            "clever_humanized_valid": clever_stats.get("humanized_valid", 0),
            "clever_paused_reason": clever_stats.get("paused_reason"),
            "apps_blocked": apps_blocked,
            "apps_submitted": apps_submitted,
            "apps_verified": apps_verified,
            "apps_failed": apps_failed,
            "tracker_path": str(tracker_path),
            "ai_provider": self.ai.active_provider_name(),
            "clever_status": (
                f"STANDALONE_BROWSER_PAUSED:{clever_stats.get('paused_reason')}"
                if clever_stats.get("paused_reason")
                else ("STANDALONE_BROWSER_ACTIVE" if use_clever_browser else self.humanizer.adapter.status()["status"])
            ),
            "clever_rest_api_status": self.humanizer.adapter.status()["status"],
        }
        self.db.finish_run(run_id, "COMPLETED", stats)
        return stats

    def run_scheduled_safe(
        self,
        *,
        max_prepare: int = 3,
        max_eval: int | None = None,
    ) -> dict[str, Any]:
        """Dedicated SAFE unattended scheduled-execution mode.

        Performs incremental discovery, normalization, deduplication, lifecycle refresh,
        suitability evaluation, ranking, bounded resume/cover-letter preparation, Clever queueing,
        Excel synchronization, logging, and execution summary recording.

        HARD SAFETY GUARANTEE: NEVER sends emails and NEVER clicks/submits ATS applications,
        regardless of what `application_policy.yaml` mode is configured.
        """
        recovered = self.db.recover_interrupted_tasks()
        run_id = self.db.start_run("run-scheduled")
        if recovered:
            self.logger.info(f"[run-scheduled] Recovered {recovered} interrupted task/application record(s).")

        profile = self.profile_mgr.load()
        disc_stats = self.discovery.discover()
        eval_stats = self.discovery.evaluate_pending(profile, limit=max_eval)

        from job_engine.db_refresh import classify_and_refresh_database

        refresh_stats = classify_and_refresh_database(
            self.db, self.config, profile, verify_live_urls=False
        )
        from humanizer.clever_workbench import CleverWorkbench

        CleverWorkbench(self.db).reconcile_queue()

        # Prepare up to `max_prepare` India-compatible/worldwide eligible jobs that lack a tailored resume
        resumes_generated = 0
        apps_prepared = 0
        prep_errors: list[str] = []

        with self.db.transaction() as conn:
            candidates = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT a.*, j.company, j.title, j.remote_scope, s.overall_score, s.matched_skills_json
                    FROM applications a
                    JOIN discovered_jobs j ON a.job_id = j.job_id
                    LEFT JOIN job_scores s ON a.job_id = s.job_id
                    WHERE a.status = 'ELIGIBLE'
                      AND (a.resume_id IS NULL OR a.resume_id = '')
                      AND j.listing_status NOT IN ('CLOSED', 'EXPIRED', 'DUPLICATE')
                      AND j.remote_scope IN ('india_onsite_or_hybrid', 'india_remote', 'worldwide_remote')
                    ORDER BY COALESCE(s.overall_score, 0) DESC
                    LIMIT ?
                    """,
                    (max(0, int(max_prepare)),),
                ).fetchall()
            ]

        for app_row in candidates:
            app_id = app_row["application_id"]
            job = self.db.get_job(app_row["job_id"])
            if not job:
                continue
            try:
                matched = json.loads(app_row.get("matched_skills_json") or "[]")
                res_out = self.resume_tailor.build_tailored_resume(profile, job, matched_skills=matched)
                resumes_generated += 1

                cover_text, _ = self.ai.generate_cover_letter(profile, job, matched)
                cl_path = self.config.cover_letters_dir / (
                    f"{safe_filename(job['company'], 24)}_{safe_filename(job['title'], 28)}_CoverLetter.txt"
                )
                cl_path.parent.mkdir(parents=True, exist_ok=True)
                cl_path.write_text(cover_text, encoding="utf-8")

                self.db.update_application_status(
                    app_id,
                    ApplicationStatus.RESUME_GENERATED.value,
                    details=f"[run-scheduled] Tailored resume prepared (ATS={res_out['ats']['ats_score']}%)",
                    extra_fields={"resume_id": res_out["resume_id"], "cover_letter_path": str(cl_path)},
                )

                hum_res = self.humanizer.process_bundle(
                    job_id=job["job_id"],
                    application_id=app_id,
                    contents={"summary": res_out["summary"], "cover_letter": cover_text},
                    profile=profile,
                )
                hum_status = hum_res["summary_status"]
                self.db.update_application_status(
                    app_id,
                    ApplicationStatus.WAITING_FOR_CLEVER.value if hum_status == "WAITING_FOR_CLEVER" else ApplicationStatus.PREPARED.value,
                    details="[run-scheduled] Prepared safely (no email or ATS submission attempted).",
                    extra_fields={"humanization_status": hum_status, "content_validated": 0},
                )
                apps_prepared += 1
            except Exception as exc:
                err_msg = f"{app_id}: {type(exc).__name__}: {exc}"
                prep_errors.append(err_msg)
                self.logger.warning(f"[run-scheduled] Prep error (continuing): {err_msg}")

        tracker_path = self.tracker.sync()
        stats = {
            "mode": "SAFE_SCHEDULED_NO_SUBMISSION",
            "run_id": run_id,
            "recovered_tasks": recovered,
            "jobs_discovered": disc_stats["jobs_discovered"],
            "jobs_new": disc_stats["jobs_new"],
            "jobs_updated": disc_stats["jobs_updated"],
            "source_results": disc_stats.get("sources", {}),
            "jobs_evaluated": eval_stats["evaluated"],
            "jobs_eligible": eval_stats["eligible"],
            "eligibility_reclassified_not_eligible": refresh_stats["eligibility_reclassified_to_not_eligible"],
            "resumes_generated": resumes_generated,
            "apps_prepared": apps_prepared,
            "apps_submitted": 0,
            "apps_verified": 0,
            "emails_sent": 0,
            "ats_submissions_attempted": 0,
            "apps_failed": len(prep_errors),
            "prep_errors": prep_errors,
            "tracker_path": str(tracker_path),
            "ai_provider": self.ai.active_provider_name(),
            "clever_status": self.humanizer.adapter.status()["status"],
        }
        status_label = "COMPLETED" if not prep_errors else "COMPLETED_WITH_WARNINGS"
        self.db.finish_run(run_id, status_label, stats)
        self.logger.info(
            f"[run-scheduled] Done run_id={run_id} discovered={stats['jobs_discovered']} "
            f"new={stats['jobs_new']} prepared={apps_prepared} submitted=0"
        )
        return stats

    def run_scheduled_auto(
        self,
        *,
        max_prepare: int = 5,
        max_eval: int | None = 50,
    ) -> dict[str, Any]:
        """Scheduled execution under explicit AUTO_SUBMIT_WITH_HUMAN_VERIFICATION standing authorization.

        - Discovers, evaluates, prepares tailored docs, reconciles Clever queue, and validates content.
        - Routes ONLY genuinely eligible, validated, Clever-humanized, India/worldwide-compatible,
          non-duplicate applications through SubmissionController / EmailApplicationPipeline.
        - Sends Gmail action emails EXCEPTIONALLY only when CAPTCHA, MFA, login, legal consent,
          or missing mandatory candidate info pauses an application.
        - NEVER resubmits ALBERT (app_123568513208), Dreamshift (app_e0c79c00ba3a), or any sent/applied app.
        - NEVER weakens validation, eligibility, work-authorization, or legal-declaration gates.
        """
        from application_engine.gmail_client import GmailClient
        from core.statuses import AuthorizationMode

        mode = str((self.config.application_policy or {}).get("mode", ""))
        if mode != AuthorizationMode.AUTO_SUBMIT_WITH_HUMAN_VERIFICATION.value:
            return self.run_scheduled_safe(max_prepare=max_prepare, max_eval=max_eval)

        gc = GmailClient(
            client_secrets_path=self.config.root / "secrets" / "google-oauth-client.json",
            vault_path=self.config.root / "database" / "vault" / "gmail_tokens.enc",
            logs_dir=self.config.logs_dir,
        )
        self.submitter.gmail_client = gc
        self.submitter.recipient_email = gc.expected_email

        # Reuse safe discovery/eval/refresh/prep stage first
        prep_stats = self.run_scheduled_safe(max_prepare=max_prepare, max_eval=max_eval)
        profile = self.profile_mgr.load()
        criteria = (self.config.application_policy or {}).get("autonomous_criteria") or {}
        sub_limit = int(criteria.get("max_submissions_per_run", 10))
        email_limit = int(((self.config.application_policy or {}).get("email_automation") or {}).get("max_emails_per_run", 5))
        min_score = float(criteria.get("min_match_score", 70.0))

        # Only consider apps that are READY/VALIDATED/HUMANIZED, NOT already submitted/sent, NOT held non-India!
        ready_apps = (
            self.db.list_applications(status=ApplicationStatus.READY_FOR_SUBMISSION.value)
            + self.db.list_applications(status=ApplicationStatus.CONTENT_VALIDATED.value)
        )
        submitted = 0
        verified = 0
        emails_sent = 0
        paused_for_human = 0
        skipped_gates = 0
        failed = 0

        for app_row in ready_apps:
            if submitted >= sub_limit:
                break
            aid = app_row["application_id"]
            if aid in {"app_123568513208", "app_e0c79c00ba3a"}:
                skipped_gates += 1
                continue
            if float(app_row.get("overall_score") or 0.0) < min_score or not bool(app_row.get("eligible")):
                skipped_gates += 1
                continue
            if str(app_row.get("humanization_status") or "") not in PASSED_HUMANIZATION_STATUSES:
                skipped_gates += 1
                continue
            if not bool(app_row.get("content_validated")):
                skipped_gates += 1
                continue
            scope = str(app_row.get("remote_scope") or "").strip().lower()
            if (profile.work_authorization or "").strip().upper() in ("", "UNKNOWN") and scope not in (
                "india_onsite_or_hybrid", "india_remote", "worldwide_remote"
            ):
                skipped_gates += 1
                continue
            job = self.db.get_job(app_row["job_id"])
            if not job or str(job.get("listing_status") or "") in {"CLOSED", "EXPIRED", "DUPLICATE"}:
                skipped_gates += 1
                continue

            apply_email = extract_apply_email(job.get("description") or "", ats_platform=job.get("ats_platform"))
            if apply_email and emails_sent < email_limit:
                em_res = self.email_pipeline.evaluate_and_execute_single(
                    application_id=aid,
                    profile=profile,
                    dry_run=False,
                )
                if em_res.get("sent"):
                    emails_sent += 1
                    submitted += 1
                elif em_res.get("status") == "FAILED":
                    failed += 1
                else:
                    skipped_gates += 1
            else:
                cover_text = ""
                if app_row.get("cover_letter_path") and Path(app_row["cover_letter_path"]).exists():
                    cover_text = Path(app_row["cover_letter_path"]).read_text(encoding="utf-8")
                sub_res = self.submitter.process_application(
                    app_row=app_row,
                    profile=profile,
                    cover_letter_text=cover_text,
                )
                st = sub_res.get("status")
                if st == "APPLIED":
                    submitted += 1
                    verified += 1
                elif st == "SUBMISSION_UNVERIFIED":
                    submitted += 1
                elif st == "AWAITING_USER_INPUT":
                    paused_for_human += 1
                elif st == "FAILED":
                    failed += 1
                else:
                    skipped_gates += 1

        self.tracker.sync()
        return {
            **prep_stats,
            "mode": AuthorizationMode.AUTO_SUBMIT_WITH_HUMAN_VERIFICATION.value,
            "apps_submitted": submitted,
            "apps_verified": verified,
            "emails_sent": emails_sent,
            "paused_for_human_verification": paused_for_human,
            "skipped_by_gates": skipped_gates,
            "auto_submit_failed": failed,
        }
