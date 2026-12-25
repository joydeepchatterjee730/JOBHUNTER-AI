from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ai_engine.provider_manager import ProviderManager
from core.config import ensure_directories, load_config
from core.pipeline import JobHunterPipeline
from database.db import Database
from humanizer.clever_adapter import CleverAdapter
from humanizer.humanization_status import detect_clever_integration_status
from profile_engine.profile_manager import ProfileManager
from scheduler.scheduler import SchedulerManager
from tracker.excel_manager import ExcelTrackerManager


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jobhunter", description="JOBHUNTER AI autonomous job application platform")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("setup", help="Initialize directories, SQLite database, and Excel tracker")

    p_prof = sub.add_parser("profile", help="Inspect or import candidate master profile")
    p_prof.add_argument("--resume", type=str, default=None, help="Path to master PDF/DOCX resume")
    p_prof.add_argument("--github", type=str, default=None, help="GitHub username or URL")
    p_prof.add_argument("--check", action="store_true", help="Run candidate profile integrity check against master resume")

    p_auth = sub.add_parser("auth", help="Authenticate OpenAI SIWC or Gmail API")
    p_auth.add_argument(
        "provider",
        choices=["siwc", "status", "test-inference", "gmail", "gmail-status"],
        help="SIWC login/status/test-inference or Gmail OAuth login/status",
    )
    p_auth.add_argument("--force-reregister", action="store_true", help="Clear saved client_id and run fresh dynamic registration")
    p_auth.add_argument("--include-readonly", action="store_true", help="For Gmail OAuth: also request gmail.readonly for inbox monitoring")

    sub.add_parser("search", help="Run incremental multi-source job discovery and scoring")
    p_run = sub.add_parser("run", help="Run the complete incremental workflow")
    p_run.add_argument("--skip-browser", action="store_true", help="Skip Playwright browser stage")
    p_run.add_argument("--batch-approved", action="store_true", help="Approve Mode 2 batch submission for fully gated apps")
    p_run.add_argument("--use-clever-browser", action="store_true", help="Run standalone Clever AI Playwright automator before routing submissions")
    p_run.add_argument("--clever-visible", action="store_true", help="Show visible Clever AI browser window for one-time sign-in")
    p_sched_run = sub.add_parser("run-scheduled", help="Scheduled workflow (uses AUTO_SUBMIT_WITH_HUMAN_VERIFICATION when configured; pass --safe-only to disable submissions)")
    p_sched_run.add_argument("--max-prepare", type=int, default=3, help="Max new tailored packages to prepare per scheduled run")
    p_sched_run.add_argument("--max-eval", type=int, default=50, help="Max unscored jobs to evaluate per scheduled run")
    p_sched_run.add_argument("--safe-only", action="store_true", help="Force zero submissions even when AUTO_SUBMIT_WITH_HUMAN_VERIFICATION is enabled")

    sub.add_parser("applications", help="List tracked applications")
    sub.add_parser("tracker", help="Synchronize and print Excel tracker path")
    sub.add_parser("status", help="Show system, AI, Clever, source, and analytics status")

    p_hum = sub.add_parser("humanize", help="Manage Clever AI Humanizer queue")
    p_hum.add_argument("action", choices=["status", "export", "import"], help="Queue action")
    p_hum.add_argument("file", nargs="?", default=None, help="JSON bundle path for export/import")

    p_sched = sub.add_parser("schedule", help="Configure Windows Task Scheduler")
    p_sched.add_argument("--hours", type=int, default=12, help="Interval in hours")
    p_sched.add_argument("--on-logon", action="store_true", help="Also run on every Windows user logon")
    p_sched.add_argument("--register", action="store_true", help="Attempt to register task via schtasks")

    sub.add_parser("review-centre", help="Output grouped Application Review Centre JSON summary")
    sub.add_parser("clever-workbench", help="List Clever AI Humanization Workbench queue (PII-redacted)")
    p_clogin = sub.add_parser("clever-login", help="Launch installed Google Chrome (no automation flags) for one-time Clever sign-in")
    p_clogin.add_argument("--no-wait", action="store_true", help="Launch Chrome and return immediately without waiting for close")
    p_clogin.add_argument("--timeout", type=int, default=600, help="Seconds to wait for external Chrome window to close")
    p_crun = sub.add_parser("clever-run", help="Run standalone https://cleverhumanizer.ai/ Playwright browser queue using installed Chrome profile")
    p_crun.add_argument("--headless", action="store_true", help="Run headless (default is visible browser for login handoff)")
    p_crun.add_argument("--style", type=str, default="Standard", help="Writing style label")
    p_crun.add_argument("--max-items", type=int, default=20, help="Max queued records to process")
    p_crun.add_argument("--login-timeout", type=int, default=300, help="Seconds to keep visible browser open waiting for login")

    p_mon = sub.add_parser("monitor-applications", help="Run 6-hour Gmail inbox + employer portal monitor + Excel sync")
    p_mon.add_argument("--dry-run", action="store_true", help="Skip live portal browser checks and notification sending")
    sub.add_parser("schedule-monitor", help="Generate JOBHUNTER_AI_MONITOR_task.xml (6-hour monitoring task)")
    sub.add_parser("schedule-all", help="Generate PT2H discovery, PT2H monitor, and PT6H report task XMLs")
    p_sr = sub.add_parser("send-report", help="Generate, validate, and email the 6-hour Excel tracker report")
    p_sr.add_argument("--dry-run", action="store_true", help="Build and validate workbook without sending email")
    p_sr.add_argument("--force", action="store_true", help="Ignore duplicate reporting-window guard")
    p_sr.add_argument("--test", action="store_true", help="Label report subject/body explicitly as [TEST]")
    p_ref = sub.add_parser("refresh-db", help="Classify listing lifecycle statuses & re-evaluate non-protected eligibility")
    p_ref.add_argument("--verify-live", action="store_true", help="Probe live HTTP URLs for India/worldwide/email/tracked jobs")
    p_ref.add_argument("--max-checks", type=int, default=80, help="Maximum live URL checks")

    sub.add_parser("retry", help="List retryable failed applications")
    sub.add_parser("backup", help="Create SQLite database backup")
    sub.add_parser("backup-all", help="Create verified SQLite + non-secret documents/config ZIP backup")
    sub.add_parser("health", help="Show zero-cost local-first operational health and missed windows")
    p_rec = sub.add_parser("recover-missed", help="Detect and safely recover overdue discovery/monitor/report windows")
    p_rec.add_argument("--dry-run", action="store_true", help="Inspect missed windows without executing tasks")
    sub.add_parser("review-queue", help="List unresolved questions across AWAITING_USER_INPUT applications")
    p_rexp = sub.add_parser("review-export", help="Export unresolved questions for batch candidate review")
    p_rexp.add_argument("--out", type=str, default=None, help="Output JSON path")
    p_rimp = sub.add_parser("review-import", help="Import candidate-approved batch answers")
    p_rimp.add_argument("file", type=str, help="Approved JSON bundle path")
    sub.add_parser("queue", help="Show persistent SQLite application completion queue")
    p_nc = sub.add_parser("notify-checkpoints", help="Send deduplicated actionable Gmail emails for pending checkpoints")
    p_nc.add_argument("--dry-run", action="store_true", help="Build and preview action emails without sending")
    p_nc.add_argument("--include-non-india", action="store_true", help="Also include non-India held checkpoints")
    sub.add_parser("interventions", help="List Gmail human-intervention records and lifecycle states")
    p_cp = sub.add_parser("checkpoints", help="Build and export centralized human checkpoint register")
    p_cp.add_argument("--out", type=str, default=None, help="Output JSON path")
    p_cp.add_argument("--plan-resume", type=str, default=None, help="Inspect idempotent resume plan for an application ID")

    p_gmail = sub.add_parser("gmail", help="Official Gmail API (gmail.send scope only) alias")
    p_gmail.add_argument("action", choices=["auth", "status", "test-self", "send"], help="Gmail action")
    p_gmail.add_argument("--app-id", type=str, default=None, help="Application ID (for send)")
    p_gmail.add_argument("--eml", type=str, default=None, help="EML draft path (for send)")
    p_gmail.add_argument("--authorize", action="store_true", help="Explicitly authorize sending this single email")

    p_email = sub.add_parser("email", help="Primary Gmail API email workflow (test-send, preview, send)")
    email_sub = p_email.add_subparsers(dest="email_action", required=True)
    p_et = email_sub.add_parser("test-send", help="Send one test email to your own Gmail address")
    p_et.add_argument("--yes", action="store_true", help="Skip interactive confirmation prompt")
    p_ep = email_sub.add_parser("preview", help="Preview an application email draft")
    p_ep.add_argument("application_id", type=str, help="Application ID to preview")
    p_ep.add_argument("--eml", type=str, default=None, help="Optional explicit .eml path")
    p_es = email_sub.add_parser("send", help="Send an authorized application email via Gmail API")
    p_es.add_argument("application_id", type=str, help="Application ID to send")
    p_es.add_argument("--eml", type=str, default=None, help="Optional explicit .eml path")
    p_es.add_argument("--authorize", action="store_true", help="Explicitly authorize sending this single email")
    email_sub.add_parser("dry-run", help="Run the complete Gmail email application pipeline in DRY RUN mode")
    p_epq = email_sub.add_parser("process-queue", help="Process queued email applications via Gmail API")
    p_epq.add_argument("--dry-run", action="store_true", help="Simulate without sending emails")
    p_epq.add_argument("--batch-approved", action="store_true", help="Approve Mode 2 batch sending")

    args = parser.parse_args(argv)
    config = load_config()
    ensure_directories(config.root)
    db = Database(config.db_path)

    if args.command == "setup":
        ExcelTrackerManager(db, config.tracker_path).sync()
        from job_engine.source_manager import SourceManager

        SourceManager(db, config).sync_registry()
        print(json.dumps({"status": "initialized", "db": str(config.db_path), "tracker": str(config.tracker_path)}, indent=2))
        return 0

    if args.command == "profile":
        pm = ProfileManager(config.profile_path, db)
        result: dict = {}
        if args.resume:
            _, meta = pm.import_from_resume(Path(args.resume))
            result["resume_import"] = meta
        if args.github:
            _, gmeta = pm.enrich_from_github(args.github)
            result["github_import"] = gmeta
        prof = pm.load()
        result["profile_summary"] = {
            "name": prof.name,
            "email": prof.email,
            "skills_count": len(prof.all_skills()),
            "projects_count": len(prof.projects),
            "missing_required": pm.missing_required_fields(prof),
        }
        if args.check:
            from profile_engine.integrity_check import check_profile_integrity

            mr = Path(prof.master_resume_path) if prof.master_resume_path else (config.root / "profile" / "master_resume.pdf")
            result["integrity_check"] = check_profile_integrity(prof, mr if mr.exists() else None)
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "auth":
        if args.provider in ("gmail", "gmail-status"):
            from application_engine.gmail_client import GmailClient

            gc = GmailClient(
                client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
                vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
                logs_dir=config.logs_dir,
            )
            if args.provider == "gmail-status":
                print(json.dumps(gc.status(), indent=2))
                return 0
            res = gc.interactive_login(include_readonly=bool(getattr(args, "include_readonly", False)))
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1

        pm = ProviderManager(config)
        if args.provider == "status":
            print(json.dumps(pm.get_all_statuses(), indent=2))
            return 0
        if args.provider == "test-inference":
            active = pm.get_active_provider()
            siwc = pm.providers["siwc"]
            if active.provider_name != "siwc":
                print(json.dumps({
                    "ok": False,
                    "active_provider": active.provider_name,
                    "error": "SIWC is not the active provider.",
                }, indent=2))
                return 1
            models = siwc.list_models()
            prompt = "Reply with exactly: SIWC_INFERENCE_OK"
            text, meta = siwc.generate_text(prompt, system_prompt="Follow the instruction strictly.")
            print(json.dumps({
                "ok": bool(text) and meta.get("provider") == "siwc",
                "active_provider": active.provider_name,
                "available_models_count": len(models),
                "available_models_sample": models[:15],
                "response_text": text,
                "meta": meta,
            }, indent=2))
            return 0
        siwc = pm.providers["siwc"]
        res = siwc.interactive_login(force_reregister=args.force_reregister)  # type: ignore[attr-defined]
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "search":
        pipe = JobHunterPipeline(config)
        prof = pipe.profile_mgr.load()
        disc = pipe.discovery.discover()
        ev = pipe.discovery.evaluate_pending(prof)
        pipe.tracker.sync()
        print(json.dumps({"discovery": disc, "evaluation": ev}, indent=2))
        return 0

    if args.command == "run":
        pipe = JobHunterPipeline(config)
        stats = pipe.run_full_workflow(
            skip_browser=args.skip_browser,
            batch_approved=bool(args.batch_approved),
            use_clever_browser=bool(args.use_clever_browser),
            clever_headless=not bool(args.clever_visible),
        )
        print(json.dumps(stats, indent=2))
        return 0

    if args.command == "run-scheduled":
        from core.execution_lease import ExecutionLeaseConflict, ExecutionLeaseManager
        from core.process_lock import ProcessLockError, acquire_process_lock

        lock_path = config.logs_dir / "locks" / "run_scheduled.lock"
        try:
            with acquire_process_lock(lock_path, owner="run-scheduled"):
                with ExecutionLeaseManager(db).acquire("run-scheduled", owner="run-scheduled", ttl_seconds=3600):
                    pipe = JobHunterPipeline(config)
                    mode = str((config.application_policy or {}).get("mode", ""))
                    if not getattr(args, "safe_only", False) and mode == "AUTO_SUBMIT_WITH_HUMAN_VERIFICATION":
                        stats = pipe.run_scheduled_auto(max_prepare=args.max_prepare, max_eval=args.max_eval)
                    else:
                        stats = pipe.run_scheduled_safe(max_prepare=args.max_prepare, max_eval=args.max_eval)
                    print(json.dumps(stats, indent=2))
                    return 0
        except (ProcessLockError, ExecutionLeaseConflict) as exc:
            print(json.dumps({"status": "SKIPPED_LOCKED", "reason": str(exc)}, indent=2))
            return 0

    if args.command == "applications":
        apps = db.list_applications()
        for a in apps[:50]:
            print(f"{a['application_id']} | {a['status']:22s} | {a.get('overall_score') or '-':>5} | {a['company']} — {a['title']}")
        print(f"Total applications: {len(apps)}")
        return 0

    if args.command == "tracker":
        path = ExcelTrackerManager(db, config.tracker_path).sync()
        print(f"Tracker updated: {path}")
        return 0

    if args.command == "status":
        out = {
            "analytics": db.get_analytics(),
            "ai_providers": ProviderManager(config).get_all_statuses(),
            "clever_humanizer": detect_clever_integration_status(),
            "sources": db.get_all_source_sync_states(),
            "authorization_mode": config.application_policy.get("mode"),
        }
        print(json.dumps(out, indent=2))
        return 0

    if args.command == "humanize":
        adapter = CleverAdapter(db, config.clever_queue_dir)
        if args.action == "status":
            print(json.dumps(adapter.status(), indent=2))
            return 0
        if args.action == "export":
            out_p, count = adapter.export_pending_bundle(Path(args.file) if args.file else None)
            print(json.dumps({"exported": count, "file": str(out_p)}, indent=2))
            return 0
        if args.action == "import":
            if not args.file:
                print("Error: specify JSON bundle file to import.", file=sys.stderr)
                return 1
            prof = ProfileManager(config.profile_path, db).load()
            stats = adapter.import_returned_bundle(Path(args.file), prof)
            ExcelTrackerManager(db, config.tracker_path).sync()
            print(json.dumps(stats, indent=2))
            return 0

    if args.command == "schedule":
        sm = SchedulerManager(config)
        print(json.dumps(sm.configure_schedule(interval_hours=args.hours, generate_only=not args.register, on_logon=args.on_logon), indent=2))
        return 0

    if args.command == "review-centre":
        from application_engine.batch_review import BatchReviewManager

        mgr = BatchReviewManager(db, config.confirmations_dir, config.root / "config" / "answer_templates.yaml")
        print(json.dumps(mgr.build_review_centre(), indent=2, ensure_ascii=False))
        return 0

    if args.command == "clever-workbench":
        from humanizer.clever_workbench import CleverWorkbench

        prof = ProfileManager(config.profile_path, db).load()
        wb = CleverWorkbench(db)
        wb.reconcile_queue()
        print(json.dumps({"widget": wb.get_widget_config(), "queue": wb.list_pending_grouped(prof)}, indent=2, ensure_ascii=False))
        return 0

    if args.command == "clever-login":
        from humanizer.clever_browser import CleverStandaloneBrowserAutomator

        auto = CleverStandaloneBrowserAutomator(
            db, config.root / "browser_data" / "clever_chrome_profile", channel="chrome"
        )
        res = auto.launch_external_chrome_for_login(
            wait_for_close=not bool(args.no_wait),
            timeout_seconds=int(args.timeout),
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.command == "clever-run":
        from humanizer.clever_browser import CleverStandaloneBrowserAutomator

        prof = ProfileManager(config.profile_path, db).load()
        auto = CleverStandaloneBrowserAutomator(
            db, config.root / "browser_data" / "clever_chrome_profile", channel="chrome"
        )
        res = auto.run_queue(
            prof,
            headless=bool(args.headless),
            style=args.style,
            max_items=int(args.max_items),
            login_timeout_seconds=int(args.login_timeout),
        )
        ExcelTrackerManager(db, config.tracker_path).sync()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "monitor-applications":
        from application_engine.gmail_client import GmailClient
        from application_engine.inbox_monitor import GmailInboxMonitor
        from application_engine.notifications import CandidateNotifier
        from application_engine.portal_monitor import EmployerPortalMonitor
        from core.execution_lease import ExecutionLeaseConflict, ExecutionLeaseManager
        from core.process_lock import ProcessLockError, acquire_process_lock

        lock_path = config.logs_dir / "locks" / "monitor_applications.lock"
        try:
            with acquire_process_lock(lock_path, owner="monitor-applications"):
                with ExecutionLeaseManager(db).acquire("monitor-applications", owner="monitor-applications", ttl_seconds=1800):
                    gc = GmailClient(
                        client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
                        vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
                        logs_dir=config.logs_dir,
                    )
                    inbox = GmailInboxMonitor(db, gc).poll_inbox()
                    portal = EmployerPortalMonitor(db, config.root / "browser_data" / "portals").run_monitor(dry_run=bool(args.dry_run))
                    notifier = CandidateNotifier(db, gc, gc.expected_email)
                    retried = notifier.retry_pending_notifications(dry_run=bool(args.dry_run))
                    notified = []
                    for ev in inbox.get("events") or []:
                        notified.append(notifier.notify_employer_event(ev, dry_run=bool(args.dry_run)))
                    ExcelTrackerManager(db, config.tracker_path).sync()
                    print(json.dumps({"inbox": inbox, "portal": portal, "retried": retried, "notifications": notified}, indent=2, ensure_ascii=False))
                    return 0
        except (ProcessLockError, ExecutionLeaseConflict) as exc:
            print(json.dumps({"status": "SKIPPED_LOCKED", "reason": str(exc)}, indent=2))
            return 0

    if args.command == "checkpoints":
        from application_engine.checkpoints import HumanCheckpointManager

        mgr = HumanCheckpointManager(db, config.confirmations_dir)
        if args.plan_resume:
            print(json.dumps(mgr.plan_resume(args.plan_resume), indent=2, ensure_ascii=False))
            return 0
        out_p, reg = mgr.export_register(Path(args.out) if args.out else None)
        print(json.dumps({"file": str(out_p), "total_checkpoints": reg["total_checkpoints"], "india_or_worldwide_count": reg["india_or_worldwide_count"], "bucket_counts": reg["bucket_counts"], "category_counts": reg["category_counts"]}, indent=2, ensure_ascii=False))
        return 0

    if args.command == "schedule-all":
        from scheduler.windows_task_scheduler import write_all_schedule_xmls

        xmls = write_all_schedule_xmls(config.reports_dir, config.root)
        print(json.dumps({
            "tasks": {
                name: {
                    "xml_path": str(path),
                    "schtasks_command": f'schtasks /Create /TN "{name}" /XML "{path}" /F',
                }
                for name, path in xmls.items()
            },
            "schedule": {"JOBHUNTER_AI": "PT2H", "JOBHUNTER_AI_MONITOR": "PT2H", "JOBHUNTER_AI_REPORT": "PT6H"},
        }, indent=2))
        return 0

    if args.command == "send-report":
        from application_engine.gmail_client import GmailClient
        from application_engine.six_hour_report import SixHourReportGenerator
        from core.execution_lease import ExecutionLeaseConflict, ExecutionLeaseManager
        from core.process_lock import ProcessLockError, acquire_process_lock

        lock_path = config.logs_dir / "locks" / "send_report.lock"
        try:
            with acquire_process_lock(lock_path, owner="send-report"):
                with ExecutionLeaseManager(db).acquire("send-report", owner="send-report", ttl_seconds=900):
                    gc = GmailClient(
                        client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
                        vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
                        logs_dir=config.logs_dir,
                    )
                    gen = SixHourReportGenerator(db, config.tracker_path, gc, gc.expected_email)
                    res = gen.generate_and_send(dry_run=bool(args.dry_run), force=bool(args.force), is_test=bool(args.test))
                    print(json.dumps(res, indent=2, ensure_ascii=False))
                    return 0 if (res.get("sent") or args.dry_run or res.get("status") == "DUPLICATE_WINDOW_SKIPPED") else 1
        except (ProcessLockError, ExecutionLeaseConflict) as exc:
            print(json.dumps({"status": "SKIPPED_LOCKED", "reason": str(exc)}, indent=2))
            return 0

    if args.command == "schedule-monitor":
        from scheduler.windows_task_scheduler import write_monitor_task_xml

        xml_path = config.reports_dir / "JOBHUNTER_AI_MONITOR_task.xml"
        write_monitor_task_xml(out_path=xml_path, project_root=config.root, interval_hours=6)
        print(json.dumps({
            "task_name": "JOBHUNTER_AI_MONITOR",
            "interval_hours": 6,
            "xml_path": str(xml_path),
            "schtasks_command": f'schtasks /Create /TN "JOBHUNTER_AI_MONITOR" /XML "{xml_path}" /F',
            "schtasks_query_command": 'schtasks /Query /TN "JOBHUNTER_AI_MONITOR" /V /FO LIST',
        }, indent=2))
        return 0

    if args.command == "refresh-db":
        from job_engine.db_refresh import classify_and_refresh_database

        prof = ProfileManager(config.profile_path, db).load()
        stats = classify_and_refresh_database(
            db, config, prof, verify_live_urls=bool(args.verify_live), max_live_checks=int(args.max_checks)
        )
        ExcelTrackerManager(db, config.tracker_path).sync()
        print(json.dumps(stats, indent=2))
        return 0

    if args.command == "retry":
        pipe = JobHunterPipeline(config)
        items = pipe.retry_mgr.get_retryable()
        print(json.dumps({"retryable_count": len(items), "items": [i["application_id"] for i in items]}, indent=2))
        return 0

    if args.command == "backup":
        dest = db.backup()
        print(json.dumps({"backup_path": str(dest)}, indent=2))
        return 0

    if args.command == "backup-all":
        from core.recovery import create_full_local_backup

        res = create_full_local_backup(db, config)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "health":
        from core.recovery import get_local_health_report

        res = get_local_health_report(db, config)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "recover-missed":
        from core.recovery import run_missed_recovery

        res = run_missed_recovery(db, config, dry_run=bool(args.dry_run))
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command in ("review-queue", "review-export", "review-import"):
        from application_engine.batch_review import BatchReviewManager

        mgr = BatchReviewManager(db, config.confirmations_dir, config.root / "config" / "answer_templates.yaml")
        if args.command == "review-queue":
            print(json.dumps(mgr.collect_queue(), indent=2, ensure_ascii=False))
            return 0
        if args.command == "review-export":
            dest = Path(args.out) if args.out else (config.reports_dir / "pending_answers_review.json")
            out_p, count = mgr.export_review_bundle(dest)
            print(json.dumps({"exported_applications": count, "file": str(out_p)}, indent=2))
            return 0
        stats = mgr.import_review_bundle(Path(args.file))
        ExcelTrackerManager(db, config.tracker_path).sync()
        print(json.dumps(stats, indent=2))
        return 0

    if args.command == "queue":
        from application_engine.completion_queue import CompletionQueueManager

        q = CompletionQueueManager(db).list_queue()
        print(json.dumps(q, indent=2, ensure_ascii=False))
        return 0

    if args.command == "notify-checkpoints":
        from application_engine.action_workflow import ActionWorkflowManager
        from application_engine.gmail_client import GmailClient

        gc = GmailClient(
            client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
            vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
            logs_dir=config.logs_dir,
        )
        awm = ActionWorkflowManager(db, gmail_client=gc, recipient_email=gc.expected_email)
        res = awm.process_checkpoint_notifications(
            config.confirmations_dir,
            dry_run=bool(args.dry_run),
            include_non_india=bool(args.include_non_india),
        )
        if not args.dry_run:
            ExcelTrackerManager(db, config.tracker_path).sync()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "interventions":
        from application_engine.action_workflow import ActionWorkflowManager

        print(json.dumps({"interventions": ActionWorkflowManager(db).list_interventions(limit=100)}, indent=2, ensure_ascii=False))
        return 0

    if args.command == "gmail":
        from application_engine.adapters.email_app import EmailApplicationAdapter
        from application_engine.gmail_client import GmailClient

        gc = GmailClient(
            client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
            vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
            logs_dir=config.logs_dir,
        )
        if args.action == "status":
            print(json.dumps(gc.status(), indent=2))
            return 0
        if args.action == "auth":
            res = gc.interactive_login(include_readonly=bool(getattr(args, "include_readonly", False)))
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
        if args.action == "test-self":
            res = gc.send_self_test()
            print(json.dumps(res, indent=2))
            return 0 if res.get("sent") else 1
        if args.action == "send":
            if not args.app_id or not args.eml:
                print("Error: --app-id and --eml are required for `gmail send`.", file=sys.stderr)
                return 1
            ea = EmailApplicationAdapter(config.root / "output" / "email_drafts")
            res = ea.send_via_gmail(
                db=db,
                gmail_client=gc,
                application_id=args.app_id,
                eml_path=Path(args.eml),
                explicit_send_authorized=args.authorize,
            )
            ExcelTrackerManager(db, config.tracker_path).sync()
            print(json.dumps(res, indent=2))
            return 0 if res.get("sent") else 1

    if args.command == "email":
        from application_engine.adapters.email_app import EmailApplicationAdapter
        from application_engine.gmail_client import GmailClient

        gc = GmailClient(
            client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
            vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
            logs_dir=config.logs_dir,
        )
        ea = EmailApplicationAdapter(config.root / "output" / "email_drafts")

        if args.email_action == "test-send":
            if not args.yes:
                confirm = input(f"Send ONE test email to {gc.expected_email} via Gmail API? Type YES to confirm: ").strip()
                if confirm != "YES":
                    print(json.dumps({"sent": False, "status": "CANCELLED_BY_USER"}, indent=2))
                    return 1
            res = gc.send_self_test()
            print(json.dumps(res, indent=2))
            return 0 if res.get("sent") else 1

        if args.email_action == "preview":
            prev = ea.preview_application_email(db, args.application_id, Path(args.eml) if args.eml else None)
            print(json.dumps(prev, indent=2, ensure_ascii=False))
            return 0 if prev.get("ok") else 1

        if args.email_action == "send":
            prev = ea.preview_application_email(db, args.application_id, Path(args.eml) if args.eml else None)
            if not prev.get("ok"):
                print(json.dumps(prev, indent=2))
                return 1
            authorized = args.authorize
            if not authorized:
                print(f"To: {prev['to']}\nSubject: {prev['subject']}\nAttachments: {[a['filename'] for a in prev['attachments']]}")
                confirm = input("Type SEND to explicitly authorize sending this single email via Gmail API: ").strip()
                authorized = confirm == "SEND"
            res = ea.send_via_gmail(
                db=db,
                gmail_client=gc,
                application_id=args.application_id,
                eml_path=Path(prev["eml_path"]),
                explicit_send_authorized=authorized,
            )
            ExcelTrackerManager(db, config.tracker_path).sync()
            print(json.dumps(res, indent=2))
            return 0 if res.get("sent") else 1

        if args.email_action in ("dry-run", "process-queue"):
            from application_engine.email_pipeline import EmailApplicationPipeline

            prof = ProfileManager(config.profile_path, db).load()
            pipe = EmailApplicationPipeline(db, config, gmail_client=gc)
            is_dry = True if args.email_action == "dry-run" else bool(args.dry_run)
            batch_ok = False if is_dry else bool(getattr(args, "batch_approved", False))
            res = pipe.process_email_queue(profile=prof, dry_run=is_dry, batch_approved=batch_ok)
            if not is_dry:
                ExcelTrackerManager(db, config.tracker_path).sync()
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
