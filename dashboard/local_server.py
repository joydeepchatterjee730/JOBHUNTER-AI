from __future__ import annotations

import html as _html
import os
import secrets
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from ai_engine.provider_manager import ProviderManager
from application_engine.action_workflow import ACTION_TYPE_LABELS, ActionWorkflowManager
from application_engine.batch_review import BatchReviewManager
from application_engine.checkpoints import HumanCheckpointManager
from application_engine.lifecycle import LifecycleManager
from core.config import load_config
from core.execution_lease import ExecutionLeaseConflict, ExecutionLeaseManager
from core.process_lock import ProcessLockError, acquire_process_lock
from core.statuses import effective_humanization_status
from database.db import Database
from humanizer.clever_workbench import CleverWorkbench
from humanizer.humanization_status import detect_clever_integration_status
from profile_engine.profile_manager import ProfileManager
from tracker.excel_manager import ExcelTrackerManager


class CleverConfirmRequest(BaseModel):
    record_id: str
    humanized_text: str
    user_confirmed_clever_processed: bool = False


class ReviewAnswerRequest(BaseModel):
    application_id: str
    label: str
    answer: str
    save_as_template_key: str = ""


def create_app() -> FastAPI:
    app = FastAPI(title="JOBHUNTER AI Local Operational Dashboard")

    @app.middleware("http")
    async def optional_token_auth(request: Request, call_next: Any) -> Any:
        token = (os.environ.get("DASHBOARD_AUTH_TOKEN") or "").strip()
        if token and request.url.path.startswith("/api/"):
            auth_hdr = (request.headers.get("Authorization") or "").strip()
            api_key = (request.headers.get("X-API-Key") or "").strip()
            supplied = ""
            if auth_hdr.lower().startswith("bearer "):
                supplied = auth_hdr[7:].strip()
            elif api_key:
                supplied = api_key
            if not supplied or not secrets.compare_digest(supplied, token):
                return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)
        return await call_next(request)

    def _ctx() -> tuple[Any, Database]:
        cfg = load_config(ROOT)
        return cfg, Database(cfg.db_path)

    @app.get("/api/overview")
    def api_overview() -> JSONResponse:
        from application_engine.gmail_client import GmailClient

        cfg, db = _ctx()
        gc = GmailClient(
            client_secrets_path=ROOT / "secrets" / "google-oauth-client.json",
            vault_path=ROOT / "database" / "vault" / "gmail_tokens.enc",
            logs_dir=cfg.logs_dir,
        )
        with db.transaction() as conn:
            exec_history = [
                dict(r)
                for r in conn.execute(
                    "SELECT run_id, command, started_at, finished_at, status, jobs_discovered, jobs_new, jobs_eligible, resumes_generated, apps_prepared, apps_submitted, apps_failed FROM execution_history ORDER BY started_at DESC LIMIT 20"
                ).fetchall()
            ]
            last_gmail_row = conn.execute(
                "SELECT value, updated_at FROM monitoring_checkpoints WHERE checkpoint_key = 'gmail_inbox_last_poll'"
            ).fetchone()
            ev_counts = {
                r["event_type"]: r["c"]
                for r in conn.execute(
                    "SELECT event_type, COUNT(*) c FROM processed_emails WHERE event_type != 'IRRELEVANT' GROUP BY event_type"
                ).fetchall()
            }
        return JSONResponse({
            "analytics": db.get_analytics(),
            "ai_providers": ProviderManager(cfg).get_all_statuses(),
            "gmail": gc.status(),
            "monitoring": {
                "last_gmail_scan": last_gmail_row["value"] if last_gmail_row else None,
                "assessments": int(ev_counts.get("ASSESSMENT_INVITATION", 0)),
                "interviews": int(ev_counts.get("INTERVIEW_INVITATION", 0)) + int(ev_counts.get("GD_INVITATION", 0)),
                "rejections": int(ev_counts.get("REJECTION", 0)),
                "offers": int(ev_counts.get("OFFER", 0)),
                "under_review": int(ev_counts.get("UNDER_REVIEW", 0)),
            },
            "clever_humanizer": detect_clever_integration_status(),
            "authorization_mode": cfg.application_policy.get("mode"),
            "sources": db.get_all_source_sync_states(),
            "execution_history": exec_history,
            "applications": [
                {
                    **row,
                    "effective_humanization_status": effective_humanization_status(
                        row.get("status"), row.get("humanization_status")
                    ),
                }
                for row in db.list_applications()[:100]
            ],
            "resumes": db.list_resume_versions()[:50],
        })

    @app.get("/api/review-queue")
    def api_review_queue() -> JSONResponse:
        cfg, db = _ctx()
        mgr = BatchReviewManager(db, cfg.confirmations_dir, ROOT / "config" / "answer_templates.yaml")
        return JSONResponse({"applications": mgr.collect_queue()})

    @app.get("/api/review-centre")
    def api_review_centre() -> JSONResponse:
        cfg, db = _ctx()
        mgr = BatchReviewManager(db, cfg.confirmations_dir, ROOT / "config" / "answer_templates.yaml")
        return JSONResponse(mgr.build_review_centre())

    @app.get("/api/checkpoints")
    def api_checkpoints() -> JSONResponse:
        cfg, db = _ctx()
        mgr = HumanCheckpointManager(db, cfg.confirmations_dir)
        return JSONResponse(mgr.build_register())

    @app.get("/api/my-applications")
    def api_my_applications(stage: str = "all", include_non_eligible: bool = False) -> JSONResponse:
        _, db = _ctx()
        return JSONResponse(LifecycleManager(db).list_my_applications(filter_stage=stage, include_non_eligible=include_non_eligible))

    @app.get("/api/applications/{application_id}/timeline")
    def api_application_timeline(application_id: str) -> JSONResponse:
        _, db = _ctx()
        res = LifecycleManager(db).get_application_timeline(application_id)
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    @app.get("/api/upcoming-events")
    def api_upcoming_events() -> JSONResponse:
        _, db = _ctx()
        return JSONResponse(LifecycleManager(db).list_upcoming_events())

    @app.get("/api/notifications")
    def api_notifications() -> JSONResponse:
        from application_engine.notifications import CandidateNotifier

        _, db = _ctx()
        return JSONResponse({"notifications": CandidateNotifier(db, None, "").list_notifications(limit=100)})

    @app.get("/api/interventions")
    def api_interventions() -> JSONResponse:
        _, db = _ctx()
        return JSONResponse({"interventions": ActionWorkflowManager(db).list_interventions(limit=100)})

    def _render_action_shell(title: str, body_html: str) -> str:
        return (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'/>"
            f"<title>{_html.escape(title)}</title>"
            "<style>body{font-family:system-ui,Segoe UI,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:24px;}"
            ".card{max-width:780px;margin:0 auto;background:#1e293b;border:1px solid #334155;border-radius:10px;padding:22px;}"
            "a{color:#7dd3fc;}input,textarea{width:100%;box-sizing:border-box;background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:6px;padding:8px;margin-top:6px;}"
            ".btn{background:#0284c7;color:#fff;border:none;border-radius:6px;padding:9px 16px;font-weight:600;cursor:pointer;margin-top:12px;}"
            ".warn{background:#3f2d14;border:1px solid #a16207;padding:10px;border-radius:6px;margin:12px 0;font-size:13px;}"
            ".ok{background:#14532d;border:1px solid #16a34a;padding:10px;border-radius:6px;margin:12px 0;font-size:13px;}"
            "pre{background:#0f172a;padding:12px;border-radius:6px;white-space:pre-wrap;font-size:12.5px;}</style>"
            f"</head><body><div class='card'>{body_html}</div></body></html>"
        )

    @app.get("/action/{action_type}", response_class=HTMLResponse)
    def action_page_readonly(action_type: str, token: str = "") -> HTMLResponse:
        # STRICTLY READ-ONLY: safe against email link scanners & previews (never modifies state or submits!)
        if action_type not in {"recheck", "complete_info", "review_content", "view_details"}:
            return HTMLResponse(_render_action_shell("Invalid Action", "<h2>Invalid Action Type</h2>"), status_code=404)
        _, db = _ctx()
        awm = ActionWorkflowManager(db)
        insp = awm.inspect_token_readonly(token, expected_action_type=action_type)
        if not insp.get("ok"):
            return HTMLResponse(
                _render_action_shell(
                    "Link Unavailable",
                    f"<h2>Action Link Unavailable</h2><div class='warn'>{_html.escape(insp.get('message') or insp.get('error') or 'Invalid token')}</div>"
                    "<p>No application state was modified.</p>",
                ),
                status_code=400,
            )
        t = insp["token"]
        csrf = awm._issue_csrf_for_existing_token(token) or ""
        lbl = ACTION_TYPE_LABELS.get(str(t["int_action_type"]), str(t["int_action_type"]))
        ext_url = str(t.get("application_url") or "")
        ext_link = f"<a href='{_html.escape(ext_url)}' target='_blank' rel='noopener noreferrer'>Open Official Application Page</a>" if ext_url else "<em>URL unavailable</em>"
        deadline_html = f"<p><strong>Verified Deadline:</strong> {_html.escape(str(t['deadline']))}</p>" if t.get("deadline") else ""

        header = (
            f"<h2>JOBHUNTER AI — {_html.escape(lbl)}</h2>"
            f"<p><strong>Company:</strong> {_html.escape(str(t['company']))}<br>"
            f"<strong>Position:</strong> {_html.escape(str(t['title']))}<br>"
            f"<strong>Application ID:</strong> {_html.escape(str(t['application_id']))}<br>"
            f"<strong>Application Status:</strong> {_html.escape(str(t['app_status']))}<br>"
            f"<strong>Intervention State:</strong> {_html.escape(str(t['int_state']))}</p>"
            f"{deadline_html}"
            f"<p><strong>Reason Waiting:</strong> {_html.escape(str(t['reason']))}</p>"
            f"<p><strong>Application Page:</strong> {ext_link}</p>"
            f"<pre>{_html.escape(str(t['instructions']))}</pre>"
        )
        form_html = ""
        if action_type == "recheck":
            form_html = (
                "<div class='warn'>Clicking Confirm below does NOT mark CAPTCHA solved or submit the application. "
                "JOBHUNTER AI will genuinely recheck the checkpoint and resume only authorized next stages.</div>"
                f"<form method='post' action='/action/recheck'>"
                f"<input type='hidden' name='token' value='{_html.escape(token)}'/>"
                f"<input type='hidden' name='csrf' value='{_html.escape(csrf)}'/>"
                "<button class='btn' type='submit'>Confirm Completion &amp; Recheck</button></form>"
            )
        elif action_type == "review_content":
            prev = str(t.get("content_preview") or "No essay preview attached.")
            form_html = (
                f"<h3>Content / Essay Preview</h3><pre>{_html.escape(prev)}</pre>"
                "<div class='warn'>Approving this content does NOT approve unrelated legal declarations or final submission.</div>"
                f"<form method='post' action='/action/approve-content'>"
                f"<input type='hidden' name='token' value='{_html.escape(token)}'/>"
                f"<input type='hidden' name='csrf' value='{_html.escape(csrf)}'/>"
                "<label>Optional Review Notes</label><input type='text' name='notes' placeholder='Approved as written / notes...'/>"
                "<button class='btn' type='submit'>Approve Content Only</button></form>"
            )
        elif action_type == "complete_info":
            form_html = (
                "<div class='warn'>Provide ONLY truthful verified answers. Never enter passwords or MFA codes.</div>"
                f"<form method='post' action='/action/save-info'>"
                f"<input type='hidden' name='token' value='{_html.escape(token)}'/>"
                f"<input type='hidden' name='csrf' value='{_html.escape(csrf)}'/>"
                "<label>Field / Question Name</label><input type='text' name='field_name' placeholder='e.g. notice_period'/>"
                "<label>Your Verified Answer</label><textarea name='field_value' rows='3' placeholder='Enter truthful answer...'></textarea>"
                "<button class='btn' type='submit'>Save Verified Answer</button></form>"
            )
        else:
            form_html = f"<div class='ok'>Read-only application details view. Last recheck: {_html.escape(str(t.get('last_recheck_result') or 'None yet'))}</div>"
        return HTMLResponse(_render_action_shell(f"JOBHUNTER Action — {t['company']}", header + form_html))

    @app.post("/action/recheck", response_class=HTMLResponse)
    async def action_post_recheck(request: Request) -> HTMLResponse:
        form = parse_qs((await request.body()).decode("utf-8"))
        token = (form.get("token") or [""])[0]
        csrf = (form.get("csrf") or [""])[0]
        _, db = _ctx()
        res = ActionWorkflowManager(db).handle_recheck(token, csrf)
        if not res.get("ok"):
            return HTMLResponse(
                _render_action_shell("Recheck Rejected", f"<h2>Recheck Rejected</h2><div class='warn'>{_html.escape(str(res.get('error')))}</div>"),
                status_code=400,
            )
        cls = "ok" if res.get("resumed") else "warn"
        return HTMLResponse(
            _render_action_shell(
                "Recheck Result",
                f"<h2>Recheck State: {_html.escape(str(res.get('state')))}</h2>"
                f"<div class='{cls}'>{_html.escape(str(res.get('detail')))}</div>"
                f"<p>Application ID: {_html.escape(str(res.get('application_id')))} | Resumed: {res.get('resumed')}</p>",
            )
        )

    @app.post("/action/approve-content", response_class=HTMLResponse)
    async def action_post_approve_content(request: Request) -> HTMLResponse:
        form = parse_qs((await request.body()).decode("utf-8"))
        token = (form.get("token") or [""])[0]
        csrf = (form.get("csrf") or [""])[0]
        notes = (form.get("notes") or [""])[0]
        _, db = _ctx()
        res = ActionWorkflowManager(db).approve_content_only(token, csrf, notes=notes)
        if not res.get("ok"):
            return HTMLResponse(
                _render_action_shell("Approval Rejected", f"<h2>Approval Rejected</h2><div class='warn'>{_html.escape(str(res.get('error')))}</div>"),
                status_code=400,
            )
        return HTMLResponse(
            _render_action_shell(
                "Content Approved",
                "<h2>Content Approved (Only)</h2>"
                f"<div class='ok'>Approved at {_html.escape(str(res.get('content_approved_at')))}. "
                "Legal declarations and final submission remain separate and unapproved.</div>",
            )
        )

    @app.post("/action/save-info", response_class=HTMLResponse)
    async def action_post_save_info(request: Request) -> HTMLResponse:
        form = parse_qs((await request.body()).decode("utf-8"))
        token = (form.get("token") or [""])[0]
        csrf = (form.get("csrf") or [""])[0]
        fname = (form.get("field_name") or [""])[0].strip()
        fval = (form.get("field_value") or [""])[0].strip()
        _, db = _ctx()
        res = ActionWorkflowManager(db).save_candidate_info(token, csrf, answers={fname: fval} if fname and fval else {})
        if not res.get("ok"):
            return HTMLResponse(
                _render_action_shell("Save Rejected", f"<h2>Save Rejected</h2><div class='warn'>{_html.escape(str(res.get('error')))}</div>"),
                status_code=400,
            )
        return HTMLResponse(
            _render_action_shell(
                "Answer Saved",
                f"<h2>Verified Answer Saved</h2><div class='ok'>Saved key(s): {_html.escape(', '.join(res.get('saved_keys') or []))}. Application was NOT submitted.</div>",
            )
        )

    ops_state: dict[str, Any] = {
        "discovery": {"status": "IDLE", "last_result": None},
        "monitoring": {"status": "IDLE", "last_result": None},
    }

    @app.get("/api/ops/status")
    def api_ops_status() -> JSONResponse:
        import json as _json
        from core.recovery import detect_missed_windows

        cfg, db = _ctx()
        with db.transaction() as conn:
            last_poll = conn.execute(
                "SELECT value FROM monitoring_checkpoints WHERE checkpoint_key = 'gmail_inbox_last_poll'"
            ).fetchone()
            recent_reports = [
                dict(r) for r in conn.execute(
                    "SELECT window_key, delivery_status, gmail_message_id, workbook_size_bytes, sent_at FROM report_runs ORDER BY created_at DESC LIMIT 10"
                ).fetchall()
            ]
            recent_scans = [
                dict(r) for r in conn.execute(
                    "SELECT source_name, scan_start, http_result, postings_discovered, new_postings, duplicates, failed_requests FROM source_scan_logs ORDER BY scan_start DESC LIMIT 20"
                ).fetchall()
            ]
            notif_pending = int(
                conn.execute(
                    "SELECT COUNT(*) FROM notification_queue WHERE delivery_status = 'PENDING_RETRY'"
                ).fetchone()[0]
            )
        bdir = cfg.root / "database" / "backups"
        backups = sorted(bdir.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True) if bdir.exists() else []
        hb_path = cfg.logs_dir / "worker_heartbeat.txt"
        hb = None
        if hb_path.exists():
            try:
                hb = _json.loads(hb_path.read_text(encoding="utf-8"))
            except Exception:
                hb = None
        return JSONResponse({
            **ops_state,
            "execution": ExecutionLeaseManager(db).status(),
            "missed_windows": detect_missed_windows(db),
            "last_gmail_scan": last_poll["value"] if last_poll else None,
            "notification_queue_pending": notif_pending,
            "recent_reports": recent_reports,
            "recent_source_scans": recent_scans,
            "last_backup": {"path": str(backups[0]), "size_bytes": backups[0].stat().st_size} if backups else None,
            "worker_heartbeat": hb,
        })

    @app.post("/api/ops/check-gmail")
    def api_ops_check_gmail() -> JSONResponse:
        from application_engine.gmail_client import GmailClient
        from application_engine.inbox_monitor import GmailInboxMonitor
        from application_engine.notifications import CandidateNotifier

        cfg, db = _ctx()
        lock_path = cfg.logs_dir / "locks" / "monitor_applications.lock"
        try:
            with acquire_process_lock(lock_path, owner="dashboard-gmail"):
                with ExecutionLeaseManager(db).acquire("monitor-applications", owner="dashboard-gmail", ttl_seconds=900):
                    gc = GmailClient(
                        client_secrets_path=ROOT / "secrets" / "google-oauth-client.json",
                        vault_path=ROOT / "database" / "vault" / "gmail_tokens.enc",
                        logs_dir=cfg.logs_dir,
                    )
                    inbox = GmailInboxMonitor(db, gc).poll_inbox()
                    notifier = CandidateNotifier(db, gc, gc.expected_email)
                    retried = notifier.retry_pending_notifications(dry_run=False)
                    notified = [notifier.notify_employer_event(ev, dry_run=False) for ev in (inbox.get("events") or [])]
                    ExcelTrackerManager(db, cfg.tracker_path).sync()
                    return JSONResponse({"ok": True, "status": "COMPLETED", "result": {"inbox": inbox, "retried": retried, "notifications": notified}})
        except (ProcessLockError, ExecutionLeaseConflict) as exc:
            return JSONResponse({"ok": False, "status": "LOCKED", "error": str(exc)}, status_code=409)
        except Exception as exc:
            return JSONResponse({"ok": False, "status": "FAILED", "error": f"{type(exc).__name__}: {exc}"}, status_code=500)

    @app.post("/api/ops/check-portals")
    def api_ops_check_portals() -> JSONResponse:
        from application_engine.portal_monitor import EmployerPortalMonitor

        cfg, db = _ctx()
        lock_path = cfg.logs_dir / "locks" / "monitor_portals.lock"
        try:
            with acquire_process_lock(lock_path, owner="dashboard-portals"):
                with ExecutionLeaseManager(db).acquire("monitor-portals", owner="dashboard-portals", ttl_seconds=900):
                    portal = EmployerPortalMonitor(db, ROOT / "browser_data" / "portals").run_monitor(dry_run=False)
                    ExcelTrackerManager(db, cfg.tracker_path).sync()
                    return JSONResponse({"ok": True, "status": "COMPLETED", "result": portal})
        except (ProcessLockError, ExecutionLeaseConflict) as exc:
            return JSONResponse({"ok": False, "status": "LOCKED", "error": str(exc)}, status_code=409)
        except Exception as exc:
            return JSONResponse({"ok": False, "status": "FAILED", "error": f"{type(exc).__name__}: {exc}"}, status_code=500)

    @app.post("/api/ops/process-clever")
    def api_ops_process_clever() -> JSONResponse:
        cfg, db = _ctx()
        prof = ProfileManager(cfg.profile_path, db).load()
        wb = CleverWorkbench(db)
        reconciled = wb.reconcile_queue()
        groups = wb.list_pending_grouped(prof)
        pending_items = sum(len(g.get("items") or []) for g in groups)
        return JSONResponse({
            "ok": True,
            "status": "IDLE_EMPTY" if pending_items == 0 else "READY_FOR_CHROME_OR_WORKBENCH",
            "reconciled": reconciled,
            "pending_apps": len(groups),
            "pending_items": pending_items,
            "command_hint": "py -3.13 main.py clever-run --max-items 5" if pending_items else "No eligible items pending Clever.",
        })

    @app.post("/api/ops/recover-missed")
    def api_ops_recover_missed() -> JSONResponse:
        from core.recovery import run_missed_recovery

        cfg, db = _ctx()
        res = run_missed_recovery(db, cfg, dry_run=False)
        return JSONResponse({"ok": res.get("status") in {"RECOVERY_COMPLETED", "SKIPPED_LEASE_HELD"}, "result": res})

    @app.post("/api/ops/backup")
    def api_ops_backup() -> JSONResponse:
        from core.recovery import create_full_local_backup

        cfg, db = _ctx()
        try:
            res = create_full_local_backup(db, cfg)
            return JSONResponse({"ok": True, "result": res})
        except Exception as exc:
            return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=500)

    @app.post("/api/ops/run-discovery")
    def api_ops_run_discovery() -> JSONResponse:
        from core.pipeline import JobHunterPipeline

        cfg, _ = _ctx()
        lock_path = cfg.logs_dir / "locks" / "run_scheduled.lock"
        try:
            with acquire_process_lock(lock_path, owner="dashboard-discovery"):
                ops_state["discovery"]["status"] = "RUNNING"
                res = JobHunterPipeline(cfg).run_scheduled_safe(max_prepare=0, max_eval=20)
                ops_state["discovery"] = {"status": "COMPLETED", "last_result": res}
                return JSONResponse({"ok": True, "status": "COMPLETED", "result": res})
        except ProcessLockError as exc:
            return JSONResponse({"ok": False, "status": "LOCKED", "error": str(exc)}, status_code=409)
        except Exception as exc:
            ops_state["discovery"] = {"status": "FAILED", "last_result": {"error": f"{type(exc).__name__}: {exc}"}}
            return JSONResponse({"ok": False, "status": "FAILED", "error": f"{type(exc).__name__}: {exc}"}, status_code=500)

    @app.post("/api/ops/check-updates")
    def api_ops_check_updates() -> JSONResponse:
        from application_engine.gmail_client import GmailClient
        from application_engine.inbox_monitor import GmailInboxMonitor
        from application_engine.notifications import CandidateNotifier
        from application_engine.portal_monitor import EmployerPortalMonitor

        cfg, db = _ctx()
        lock_path = cfg.logs_dir / "locks" / "monitor_applications.lock"
        try:
            with acquire_process_lock(lock_path, owner="dashboard-monitor"):
                ops_state["monitoring"]["status"] = "RUNNING"
                gc = GmailClient(
                    client_secrets_path=ROOT / "secrets" / "google-oauth-client.json",
                    vault_path=ROOT / "database" / "vault" / "gmail_tokens.enc",
                    logs_dir=cfg.logs_dir,
                )
                inbox = GmailInboxMonitor(db, gc).poll_inbox()
                portal = EmployerPortalMonitor(db, ROOT / "browser_data" / "portals").run_monitor(dry_run=False)
                notifier = CandidateNotifier(db, gc, gc.expected_email)
                retried = notifier.retry_pending_notifications(dry_run=False)
                notified = [notifier.notify_employer_event(ev, dry_run=False) for ev in (inbox.get("events") or [])]
                ExcelTrackerManager(db, cfg.tracker_path).sync()
                payload = {"inbox": inbox, "portal": portal, "retried": retried, "notifications": notified}
                ops_state["monitoring"] = {"status": "COMPLETED", "last_result": payload}
                return JSONResponse({"ok": True, "status": "COMPLETED", "result": payload})
        except ProcessLockError as exc:
            return JSONResponse({"ok": False, "status": "LOCKED", "error": str(exc)}, status_code=409)
        except Exception as exc:
            ops_state["monitoring"] = {"status": "FAILED", "last_result": {"error": f"{type(exc).__name__}: {exc}"}}
            return JSONResponse({"ok": False, "status": "FAILED", "error": f"{type(exc).__name__}: {exc}"}, status_code=500)

    @app.post("/api/ops/generate-report")
    def api_ops_generate_report() -> JSONResponse:
        from application_engine.six_hour_report import SixHourReportGenerator

        cfg, db = _ctx()
        res = SixHourReportGenerator(db, cfg.tracker_path, None, "").generate_and_send(dry_run=True)
        return JSONResponse({"ok": res.get("status") == "DRY_RUN_READY", "result": res}, status_code=200 if res.get("workbook_valid") else 500)

    @app.post("/api/ops/send-report")
    def api_ops_send_report() -> JSONResponse:
        from application_engine.gmail_client import GmailClient
        from application_engine.six_hour_report import SixHourReportGenerator

        cfg, db = _ctx()
        lock_path = cfg.logs_dir / "locks" / "send_report.lock"
        try:
            with acquire_process_lock(lock_path, owner="dashboard-report"):
                gc = GmailClient(
                    client_secrets_path=ROOT / "secrets" / "google-oauth-client.json",
                    vault_path=ROOT / "database" / "vault" / "gmail_tokens.enc",
                    logs_dir=cfg.logs_dir,
                )
                res = SixHourReportGenerator(db, cfg.tracker_path, gc, gc.expected_email).generate_and_send(dry_run=False)
                return JSONResponse({"ok": bool(res.get("sent")), "result": res})
        except ProcessLockError as exc:
            return JSONResponse({"ok": False, "status": "LOCKED", "error": str(exc)}, status_code=409)

    @app.post("/api/review-centre/answer")
    def api_review_answer(req: ReviewAnswerRequest) -> JSONResponse:
        cfg, db = _ctx()
        mgr = BatchReviewManager(db, cfg.confirmations_dir, ROOT / "config" / "answer_templates.yaml")
        res = mgr.save_single_answer(
            application_id=req.application_id,
            label=req.label,
            answer=req.answer,
            save_as_template_key=req.save_as_template_key,
        )
        if res.get("ok"):
            ExcelTrackerManager(db, cfg.tracker_path).sync()
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    @app.get("/api/clever/widget-config")
    def api_clever_widget_config() -> JSONResponse:
        _, db = _ctx()
        return JSONResponse(CleverWorkbench(db).get_widget_config())

    @app.get("/api/clever/queue")
    def api_clever_queue() -> JSONResponse:
        cfg, db = _ctx()
        prof = ProfileManager(cfg.profile_path, db).load()
        wb = CleverWorkbench(db)
        wb.reconcile_queue()
        return JSONResponse({"widget": wb.get_widget_config(), "groups": wb.list_pending_grouped(prof)})

    @app.post("/api/clever/submit-confirmed")
    def api_clever_submit_confirmed(req: CleverConfirmRequest) -> JSONResponse:
        cfg, db = _ctx()
        prof = ProfileManager(cfg.profile_path, db).load()
        wb = CleverWorkbench(db)
        res = wb.submit_user_confirmed_output(
            record_id=req.record_id,
            humanized_text=req.humanized_text,
            user_confirmed_clever_processed=req.user_confirmed_clever_processed,
            profile=prof,
        )
        if res.get("application_updated"):
            ExcelTrackerManager(db, cfg.tracker_path).sync()
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>JOBHUNTER AI — Operational Dashboard</title>
  <style>
    body { font-family: system-ui, Segoe UI, sans-serif; margin: 0; background: #0f172a; color: #e2e8f0; }
    header { padding: 14px 24px; background: #1e293b; border-bottom: 1px solid #334155; display: flex; justify-content: space-between; align-items: center; }
    nav { display: flex; gap: 8px; padding: 10px 24px; background: #131c31; border-bottom: 1px solid #334155; flex-wrap: wrap; }
    nav button { background: #1e293b; color: #cbd5e1; border: 1px solid #334155; border-radius: 6px; padding: 7px 14px; cursor: pointer; font-weight: 600; }
    nav button.active { background: #0284c7; color: #fff; border-color: #38bdf8; }
    main { padding: 20px 24px; max-width: 1440px; margin: 0 auto; }
    .tab { display: none; }
    .tab.active { display: block; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); gap: 12px; margin-bottom: 18px; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 14px; }
    .kpi { font-size: 24px; font-weight: 700; color: #38bdf8; margin-top: 4px; }
    .banner { background: #3f2d14; border: 1px solid #a16207; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; font-size: 13px; line-height: 1.5; }
    .privacy { background: #1e3a5f; border: 1px solid #38bdf8; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; font-size: 13px; }
    table { width: 100%; border-collapse: collapse; font-size: 12.5px; background: #1e293b; border-radius: 8px; overflow: hidden; margin-bottom: 18px; }
    th, td { padding: 8px 10px; border-bottom: 1px solid #334155; text-align: left; vertical-align: top; }
    th { background: #0f172a; color: #94a3b8; position: sticky; top: 0; }
    .badge { padding: 2px 7px; border-radius: 99px; font-size: 11px; background: #334155; display: inline-block; }
    .badge.ok { background: #14532d; color: #86efac; }
    .badge.warn { background: #713f12; color: #fde047; }
    .badge.err { background: #7f1d1d; color: #fca5a5; }
    textarea, input[type=text], select { width: 100%; box-sizing: border-box; background: #0f172a; color: #e2e8f0; border: 1px solid #475569; border-radius: 6px; padding: 8px; font-family: inherit; font-size: 12.5px; }
    .btn { background: #0284c7; color: #fff; border: none; border-radius: 6px; padding: 7px 12px; cursor: pointer; font-size: 12px; font-weight: 600; }
    .btn.secondary { background: #334155; }
    .wb-card { background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 16px; margin-bottom: 16px; }
    .wb-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-top: 8px; }
    .msg { font-size: 12px; margin-top: 6px; color: #86efac; }
    .msg.err { color: #fca5a5; }
    .pills { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px; }
    .pills button { background: #1e293b; color: #cbd5e1; border: 1px solid #475569; border-radius: 99px; padding: 5px 12px; font-size: 12px; cursor: pointer; }
    .pills button.active { background: #0369a1; border-color: #38bdf8; color: #fff; }
    a { color: #7dd3fc; }
  </style>
</head>
<body>
  <header>
    <strong>JOBHUNTER AI — Operational Dashboard</strong>
    <span id="mode" class="badge">Loading...</span>
  </header>
  <nav>
    <button class="active" onclick="showTab('overview', this)">Overview</button>
    <button onclick="showTab('myapps', this)">My Applications</button>
    <button onclick="showTab('upcoming', this)">Upcoming Events</button>
    <button onclick="showTab('checkpoints', this)">Human Checkpoints</button>
    <button onclick="showTab('review', this)">Application Review Centre</button>
    <button onclick="showTab('clever', this)">Clever AI Humanization Workbench</button>
    <button onclick="showTab('sources', this)">Job Sources</button>
    <button onclick="showTab('health', this)">Health &amp; History</button>
  </nav>
  <main>
    <div id="opsBar" class="wb-card" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:10px 14px;margin-bottom:12px;">
      <strong>Controls:</strong>
      <button class="btn" onclick="triggerDiscovery()">Run Job Discovery</button>
      <button class="btn" onclick="triggerCheckUpdates()">Check Updates (All)</button>
      <button class="btn secondary" onclick="triggerCheckGmail()">Check Gmail Now</button>
      <button class="btn secondary" onclick="triggerCheckPortals()">Check Portals Now</button>
      <button class="btn secondary" onclick="triggerCleverQueue()">Process Clever Queue</button>
      <button class="btn secondary" onclick="triggerRecoverMissed()">Recover Missed</button>
      <button class="btn secondary" onclick="triggerGenerateReport()">Generate Excel Report</button>
      <button class="btn secondary" onclick="triggerSendReport()">Send Report</button>
      <button class="btn secondary" onclick="triggerBackup()">Backup Now</button>
      <button class="btn secondary" onclick="refreshAll()">Refresh Dashboard</button>
      <span id="opsStatus" style="font-size:12px;color:#94a3b8;">Mode: LOCAL (Zero-Cost PC-First — OFFLINE when PC is off)</span>
    </div>
    <div id="cleverBanner" class="banner">Checking Clever AI Humanizer status...</div>

    <section id="tab-overview" class="tab active">
      <div class="grid" id="kpis"></div>
      <h2>Recent Applications</h2>
      <table>
        <thead><tr><th>Company</th><th>Role</th><th>Source</th><th>Channel</th><th>Score</th><th>Clever Status</th><th>Status</th><th>Verified</th></tr></thead>
        <tbody id="appsBody"></tbody>
      </table>
    </section>

    <section id="tab-myapps" class="tab">
      <h2>My Applications — Recruitment Lifecycle Tracker</h2>
      <div class="pills" id="myAppPills"></div>
      <table>
        <thead><tr><th>Company &amp; Role</th><th>Location / Source</th><th>Applied / Updated</th><th>Stage (ATS vs Email)</th><th>Docs</th><th>Next Action / Upcoming</th><th>Timeline</th></tr></thead>
        <tbody id="myAppsBody"></tbody>
      </table>
      <div id="timelineBox" class="wb-card" style="display:none;"></div>
    </section>

    <section id="tab-upcoming" class="tab">
      <h2>Upcoming Events &amp; Deadlines</h2>
      <div class="grid" id="upSummary"></div>
      <table>
        <thead><tr><th>Category</th><th>Company &amp; Role</th><th>Date</th><th>Time</th><th>Venue / Link</th><th>Next Action</th><th>Source</th></tr></thead>
        <tbody id="upBody"></tbody>
      </table>
    </section>

    <section id="tab-checkpoints" class="tab">
      <h2>Centralized Human Checkpoints</h2>
      <div class="grid" id="cpSummary"></div>
      <table>
        <thead><tr><th>Company &amp; Role</th><th>ID / Scope</th><th>Score</th><th>Categories</th><th>Progress</th><th>Next Human Action</th><th>Auto-Resume</th></tr></thead>
        <tbody id="cpBody"></tbody>
      </table>
    </section>

    <section id="tab-review" class="tab">
      <h2>Application Review Centre</h2>
      <div class="grid" id="reviewSummary"></div>
      <div class="pills" id="groupPills"></div>
      <div id="reviewTableWrap"></div>
    </section>

    <section id="tab-clever" class="tab">
      <h2>Clever AI Humanization Workbench</h2>
      <div id="cleverPrivacy" class="privacy"></div>
      <div id="widgetSlot" class="wb-card" style="display:none;"></div>
      <div id="cleverQueue"></div>
    </section>

    <section id="tab-sources" class="tab">
      <h2>Job Sources &amp; Sync Status</h2>
      <table>
        <thead><tr><th>Source</th><th>Discovery Class</th><th>Apply Class</th><th>Enabled</th><th>Last Status</th><th>Last Success</th></tr></thead>
        <tbody id="srcBody"></tbody>
      </table>
    </section>

    <section id="tab-health" class="tab">
      <h2>Integration Health</h2>
      <div class="grid" id="healthCards"></div>
      <h2>Execution History</h2>
      <table>
        <thead><tr><th>Run ID</th><th>Command</th><th>Started</th><th>Status</th><th>Discovered</th><th>New</th><th>Prepared</th><th>Submitted</th><th>Failed</th></tr></thead>
        <tbody id="histBody"></tbody>
      </table>
      <h2>Tailored Resumes</h2>
      <table>
        <thead><tr><th>Company</th><th>Role</th><th>ATS Score</th><th>Validation</th><th>Provider</th><th>PDF Path</th></tr></thead>
        <tbody id="resBody"></tbody>
      </table>
    </section>
  </main>

  <script>
    const GROUP_LABELS = {
      newly_discovered: 'Newly Discovered',
      strong_matches: 'Strong Matches',
      ready_for_application: 'Ready for Application',
      awaiting_clever: 'Awaiting Clever',
      awaiting_candidate_input: 'Awaiting Candidate Input',
      awaiting_captcha: 'Awaiting CAPTCHA',
      ready_for_submission: 'Ready for Submission',
      submitted: 'Submitted',
      failed: 'Failed',
      rejected: 'Rejected',
      closed: 'Closed',
    };
    let reviewData = null;
    let currentGroup = 'awaiting_candidate_input';

    function esc(s) {
      return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
    }

    function showTab(name, btn) {
      document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
      document.querySelectorAll('nav button').forEach(b => b.classList.remove('active'));
      document.getElementById('tab-' + name).classList.add('active');
      btn.classList.add('active');
      if (name === 'myapps') loadMyApplications(currentMyAppFilter);
      if (name === 'upcoming') loadUpcomingEvents();
      if (name === 'checkpoints') loadCheckpoints();
      if (name === 'review') loadReviewCentre();
      if (name === 'clever') loadCleverWorkbench();
    }

    const MY_APP_FILTERS = [
      ['all', 'All Active'],
      ['applied', 'Applied (ATS)'],
      ['email_sent', 'Email Sent'],
      ['application_received', 'Application Received'],
      ['under_review', 'Under Review'],
      ['shortlisted', 'Shortlisted'],
      ['assessment', 'Assessment / Test'],
      ['interview', 'Interview'],
      ['gd', 'Group Discussion'],
      ['offer', 'Offer / Selected'],
      ['rejected', 'Rejected'],
      ['withdrawn', 'Withdrawn'],
      ['awaiting_human_action', 'Awaiting Human Action'],
      ['closed', 'Closed'],
    ];
    let currentMyAppFilter = 'all';

    async function loadMyApplications(stage = 'all') {
      currentMyAppFilter = stage;
      const d = await (await fetch('/api/my-applications?stage=' + encodeURIComponent(stage))).json();
      const bc = d.bucket_counts || {};
      document.getElementById('myAppPills').innerHTML = MY_APP_FILTERS.map(
        ([k, lbl]) => `<button class="${k===stage?'active':''}" onclick="loadMyApplications('${k}')">${esc(lbl)}${k!=='all'?` (${esc(bc[k]??0)})`:''}</button>`
      ).join('');
      document.getElementById('myAppsBody').innerHTML = (d.applications || []).map(x => `
        <tr>
          <td><strong>${esc(x.company)}</strong> — ${esc(x.title)}<br><a href="${esc(x.application_url)}" target="_blank" rel="noopener">Open Listing</a></td>
          <td>${esc(x.location)}<br><span class="badge">${esc(x.source_name)} / ${esc(x.ats_platform)}</span></td>
          <td>App: ${esc((x.application_date||'-').slice(0,10))}<br>Upd: ${esc((x.latest_status_update||'-').slice(0,10))}</td>
          <td><span class="badge ${x.submission_verified?'ok':'warn'}">${esc(x.lifecycle_stage)}</span><br><span style="font-size:11px;color:#94a3b8;">${esc(x.status)}</span></td>
          <td>${x.resume_pdf_path?'PDF':'No PDF'} / ${x.cover_letter_path?'CL':'No CL'}</td>
          <td>${esc(x.next_action)}${x.deadline?`<br><strong>Deadline:</strong> ${esc(x.deadline)}`:''}${x.interview_datetime?`<br><strong>Interview:</strong> ${esc(x.interview_datetime)}`:''}</td>
          <td><button class="btn secondary" onclick="viewTimeline('${esc(x.application_id)}')">View (${esc(x.verified_events_count)})</button></td>
        </tr>`).join('') || '<tr><td colspan="7">No applications match this filter.</td></tr>';
    }

    async function viewTimeline(appId) {
      const box = document.getElementById('timelineBox');
      box.style.display = 'block';
      const d = await (await fetch('/api/applications/' + encodeURIComponent(appId) + '/timeline')).json();
      if (!d.ok) { box.innerHTML = `<span class="msg err">Timeline unavailable.</span>`; return; }
      const evHtml = (d.events || []).map(e => `<li><strong>${esc((e.timestamp||'').slice(0,19))}</strong> — ${esc(e.title)} <span class="badge">${esc(e.evidence_source)}</span><br><span style="font-size:11.5px;color:#94a3b8;">${esc(e.details)}</span></li>`).join('') || '<li>No recorded events yet.</li>';
      const pendHtml = (d.pending_actions || []).map(p => `<li><span class="badge warn">PENDING</span> <strong>${esc(p.title)}</strong> — ${esc(p.details)}</li>`).join('') || '<li>None.</li>';
      box.innerHTML = `<h3>Activity Timeline: ${esc(d.company)} — ${esc(d.title)} (${esc(d.status)})</h3><h4>Verified Events</h4><ul>${evHtml}</ul><h4>Pending Actions</h4><ul>${pendHtml}</ul>`;
    }

    async function loadUpcomingEvents() {
      const d = await (await fetch('/api/upcoming-events')).json();
      document.getElementById('upSummary').innerHTML = [
        ['Total Upcoming / Pending', d.total],
        ['Overdue Deadlines', d.overdue_count],
      ].map(([k, v]) => `<div class="card"><div>${esc(k)}</div><div class="kpi">${esc(v)}</div></div>`).join('');
      document.getElementById('upBody').innerHTML = (d.events || []).map(e => `
        <tr>
          <td><span class="badge ${e.is_overdue?'err':'warn'}">${esc(e.category)}${e.is_overdue?' (OVERDUE)':''}</span></td>
          <td><strong>${esc(e.company)}</strong> — ${esc(e.title)}</td>
          <td>${esc(e.event_date)}</td>
          <td>${esc(e.event_time)}</td>
          <td>${e.venue?esc(e.venue)+'<br>':''}${e.meeting_url?`<a href="${esc(e.meeting_url)}" target="_blank" rel="noopener">Open Link</a>`:'-'}</td>
          <td>${esc(e.next_action)}</td>
          <td>${esc(e.source)}</td>
        </tr>`).join('') || '<tr><td colspan="7">No upcoming events or deadlines.</td></tr>';
    }

    async function triggerDiscovery() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Running job discovery...';
      const r = await fetch('/api/ops/run-discovery', { method: 'POST' });
      const d = await r.json();
      el.textContent = r.ok ? `Discovery ${d.status}: discovered=${d.result.jobs_discovered}, new=${d.result.jobs_new}` : `Discovery ${d.status}: ${d.error}`;
      loadOverview();
    }

    async function triggerCheckUpdates() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Checking Gmail & portal updates...';
      const r = await fetch('/api/ops/check-updates', { method: 'POST' });
      const d = await r.json();
      el.textContent = r.ok ? `Monitoring ${d.status}: scanned=${d.result.inbox.messages_scanned ?? 0}, events=${d.result.inbox.events_detected ?? 0}` : `Monitoring ${d.status}: ${d.error}`;
      loadOverview();
    }

    function refreshAll() {
      loadOverview();
      if (document.getElementById('tab-myapps').classList.contains('active')) loadMyApplications(currentMyAppFilter);
      if (document.getElementById('tab-upcoming').classList.contains('active')) loadUpcomingEvents();
      if (document.getElementById('tab-checkpoints').classList.contains('active')) loadCheckpoints();
      document.getElementById('opsStatus').textContent = 'Refreshed at ' + new Date().toLocaleTimeString();
    }

    async function triggerGenerateReport() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Generating & validating Excel workbook...';
      const r = await fetch('/api/ops/generate-report', { method: 'POST' });
      const d = await r.json();
      el.textContent = d.ok ? `Workbook validated (${d.result.workbook_size_bytes} bytes)` : `Workbook error`;
    }

    async function triggerSendReport() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Sending 6-hour Excel report via Gmail...';
      const r = await fetch('/api/ops/send-report', { method: 'POST' });
      const d = await r.json();
      el.textContent = d.ok ? `Report sent (${d.result.gmail_message_id})` : `Report status: ${(d.result && d.result.status) || d.status || d.error}`;
    }

    async function triggerCheckGmail() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Checking Gmail inbox...';
      const r = await fetch('/api/ops/check-gmail', { method: 'POST' });
      const d = await r.json();
      el.textContent = r.ok ? `Gmail OK: scanned=${d.result.inbox.messages_scanned ?? 0}, events=${d.result.inbox.events_detected ?? 0}` : `Gmail ${d.status}: ${d.error}`;
      loadOverview();
    }

    async function triggerCheckPortals() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Checking supported employer portals...';
      const r = await fetch('/api/ops/check-portals', { method: 'POST' });
      const d = await r.json();
      el.textContent = r.ok ? `Portals checked: ${d.result.targets_checked ?? 0}` : `Portals ${d.status}: ${d.error}`;
    }

    async function triggerCleverQueue() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Reconciling Clever queue...';
      const r = await fetch('/api/ops/process-clever', { method: 'POST' });
      const d = await r.json();
      el.textContent = `Clever queue: ${d.status} (pending=${d.pending_items ?? 0}) — ${d.command_hint || ''}`;
    }

    async function triggerRecoverMissed() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Recovering overdue missed windows...';
      const r = await fetch('/api/ops/recover-missed', { method: 'POST' });
      const d = await r.json();
      el.textContent = `Recovery: ${(d.result && d.result.status) || d.status}`;
      loadOverview();
    }

    async function triggerBackup() {
      const el = document.getElementById('opsStatus');
      el.textContent = 'Creating verified DB & docs backup...';
      const r = await fetch('/api/ops/backup', { method: 'POST' });
      const d = await r.json();
      el.textContent = d.ok ? `Backup saved (${d.result.zip_member_count} files, secrets excluded)` : `Backup failed: ${d.error}`;
    }

    async function loadCheckpoints() {
      const d = await (await fetch('/api/checkpoints')).json();
      document.getElementById('cpSummary').innerHTML = [
        ['Total Checkpoints', d.total_checkpoints],
        ['India / Worldwide', d.india_or_worldwide_count],
        ['Non-India (Auth Unknown)', d.non_india_count],
        ['CAPTCHA Required', (d.category_counts||{}).CAPTCHA_REQUIRED || 0],
        ['Login Required', (d.category_counts||{}).LOGIN_REQUIRED || 0],
        ['Experience Mismatch', (d.category_counts||{}).EXPERIENCE_MISMATCH || 0],
      ].map(([k, v]) => `<div class="card"><div>${esc(k)}</div><div class="kpi">${esc(v)}</div></div>`).join('');
      document.getElementById('cpBody').innerHTML = (d.checkpoints || []).map(c => `
        <tr>
          <td><strong>${esc(c.company)}</strong> — ${esc(c.title)}<br><a href="${esc(c.application_url)}" target="_blank" rel="noopener">Open Official Form</a></td>
          <td>${esc(c.application_id)}<br><span class="badge">${esc(c.remote_scope)}</span></td>
          <td>${esc(c.score)}</td>
          <td>${(c.checkpoint_categories||[]).map(x => `<span class="badge warn">${esc(x)}</span>`).join(' ')}</td>
          <td>Filled: ${esc(c.fields_completed_count)}<br>Unanswered: ${esc(c.fields_unanswered_count)}<br>Listing: ${esc(c.listing_status)}</td>
          <td>${esc(c.next_required_human_action)}</td>
          <td>${c.can_resume_automatically_after_checkpoint ? '<span class="badge ok">YES</span>' : 'NO'}</td>
        </tr>`).join('') || '<tr><td colspan="7">No active human checkpoints.</td></tr>';
    }

    async function loadOverview() {
      const d = await (await fetch('/api/overview')).json();
      const a = d.analytics;
      document.getElementById('mode').textContent = d.authorization_mode || 'MODE_1_PREPARE_ONLY';
      document.getElementById('cleverBanner').innerHTML =
        `<strong>Clever AI Humanizer:</strong> ${esc(d.clever_humanizer.status)} — ${esc(d.clever_humanizer.message)}`;
      const cards = [
        ['Jobs Discovered', a.total_jobs_discovered],
        ['Eligible (Unprepared)', a.eligible_jobs],
        ['Score-Eligible Total', a.score_eligible_total],
        ['Prepared (Clever Queue)', a.apps_prepared],
        ['Valid Tailored Packages', a.tailored_packages_valid],
        ['Pending Clever (Items)', a.humanization_pending],
        ['Pending Clever (Apps)', a.humanization_pending_apps],
        ['Pending User Input', a.apps_pending_user],
        ['Email Sent', a.apps_email_sent],
        ['Verified Applied', a.apps_verified],
        ['Not Eligible', a.apps_not_eligible],
        ['Rejected', a.apps_rejected],
        ['Closed', a.apps_closed],
        ['Failed', a.apps_failed],
      ];
      document.getElementById('kpis').innerHTML = cards.map(
        ([k, v]) => `<div class="card"><div>${esc(k)}</div><div class="kpi">${esc(v)}</div></div>`
      ).join('');
      document.getElementById('appsBody').innerHTML = (d.applications || []).map(x => `
        <tr>
          <td>${esc(x.company)}</td><td>${esc(x.title)}</td><td>${esc(x.source_name)}</td>
          <td>${esc(x.application_channel || x.ats_platform)}</td>
          <td>${esc(x.overall_score ?? '-')}</td>
          <td><span class="badge">${esc(x.effective_humanization_status || x.humanization_status)}</span></td>
          <td><span class="badge">${esc(x.status)}</span></td>
          <td>${x.submission_verified ? '<span class="badge ok">VERIFIED</span>' : 'NO'}</td>
        </tr>`).join('') || '<tr><td colspan="8">No applications yet.</td></tr>';
      document.getElementById('srcBody').innerHTML = (d.sources || []).map(s => `
        <tr>
          <td>${esc(s.source_name)}</td><td>${esc(s.classification)}</td><td>${esc(s.apply_classification)}</td>
          <td>${s.enabled ? 'Yes' : 'No'}</td><td>${esc(s.last_status)}</td><td>${esc(s.last_success_at || '-')}</td>
        </tr>`).join('');
      const siwc = (d.ai_providers && d.ai_providers.siwc) || {};
      const gm = d.gmail || {};
      const mon = d.monitoring || {};
      const cl = d.clever_humanizer || {};
      const gmScopeTxt = gm.has_readonly_scope ? 'gmail.send + gmail.readonly' : (gm.strict_send_only_scope ? 'gmail.send only' : 'Check scopes');
      document.getElementById('healthCards').innerHTML = [
        ['OpenAI SIWC', siwc.status || 'UNKNOWN', siwc.plan_usage_enabled ? 'Plan usage enabled' : 'Identity only'],
        ['Gmail API', gm.status || 'UNKNOWN', gmScopeTxt],
        ['Clever AI', cl.status || 'UNKNOWN', cl.api_configured ? 'API configured' : 'Standalone Chrome + Workbench'],
        ['Last Gmail Scan', mon.last_gmail_scan ? mon.last_gmail_scan.slice(0,19) : 'NEVER', `Under review: ${mon.under_review||0} | Assessments: ${mon.assessments||0} | Interviews: ${mon.interviews||0}`],
      ].map(([t, st, sub]) => `<div class="card"><div><strong>${esc(t)}</strong></div><div style="margin:6px 0;"><span class="badge ${st==='CONNECTED'||st==='AUTHENTICATED'?'ok':'warn'}">${esc(st)}</span></div><div style="font-size:12px;color:#94a3b8;">${esc(sub)}</div></div>`).join('');
      document.getElementById('histBody').innerHTML = (d.execution_history || []).map(h => `
        <tr>
          <td>${esc(h.run_id)}</td><td>${esc(h.command)}</td><td>${esc((h.started_at||'').slice(0,19))}</td>
          <td><span class="badge ${h.status==='COMPLETED'?'ok':'warn'}">${esc(h.status)}</span></td>
          <td>${esc(h.jobs_discovered)}</td><td>${esc(h.jobs_new)}</td><td>${esc(h.apps_prepared)}</td>
          <td>${esc(h.apps_submitted)}</td><td>${esc(h.apps_failed)}</td>
        </tr>`).join('') || '<tr><td colspan="9">No runs recorded yet.</td></tr>';
      document.getElementById('resBody').innerHTML = (d.resumes || []).map(r => `
        <tr>
          <td>${esc(r.company)}</td><td>${esc(r.role)}</td><td>${esc(r.ats_score)}%</td>
          <td><span class="badge ${r.validation_passed?'ok':'err'}">${r.validation_passed?'PASS':'FAIL'}</span></td>
          <td>${esc(r.source_provider)}</td><td style="font-size:11px;">${esc(r.pdf_path)}</td>
        </tr>`).join('') || '<tr><td colspan="6">No resumes generated yet.</td></tr>';
    }

    async function loadReviewCentre() {
      reviewData = await (await fetch('/api/review-centre')).json();
      const s = reviewData.summary;
      document.getElementById('reviewSummary').innerHTML = Object.entries(GROUP_LABELS).map(
        ([k, lbl]) => `<div class="card"><div>${esc(lbl)}</div><div class="kpi">${esc(s[k] ?? 0)}</div></div>`
      ).join('');
      renderGroupPills();
      renderReviewGroup(currentGroup);
    }

    function renderGroupPills() {
      const s = reviewData.summary;
      document.getElementById('groupPills').innerHTML = Object.entries(GROUP_LABELS).map(
        ([k, lbl]) => `<button class="${k===currentGroup?'active':''}" onclick="selectGroup('${k}')">${esc(lbl)} (${esc(s[k]??0)})</button>`
      ).join('');
    }

    function selectGroup(g) {
      currentGroup = g;
      renderGroupPills();
      renderReviewGroup(g);
    }

    function renderReviewGroup(g) {
      const rows = (reviewData.groups && reviewData.groups[g]) || [];
      if (!rows.length) {
        document.getElementById('reviewTableWrap').innerHTML = '<div class="card">No applications in this group.</div>';
        return;
      }
      document.getElementById('reviewTableWrap').innerHTML = `<table>
        <thead><tr>
          <th>Company / Role</th><th>Location / Scope</th><th>Source / Channel</th><th>Posted</th>
          <th>Eligibility / Score</th><th>Docs &amp; Validation</th><th>Clever Status</th>
          <th>Readiness / Blocker</th><th>Next Action</th>
        </tr></thead>
        <tbody>${rows.slice(0, 150).map(r => {
          const qHtml = (r.unresolved_questions || []).length ? `<div style="margin-top:6px;">` +
            r.unresolved_questions.slice(0, 5).map((q, idx) => `
              <div style="margin-bottom:4px;font-size:11px;">
                <div>${esc(q.label)} (${esc(q.reason)})</div>
                <input type="text" id="ans_${esc(r.application_id)}_${idx}" value="${esc(q.candidate_answer)}" placeholder="Enter truthful answer..." />
                <button class="btn secondary" style="margin-top:3px;" onclick="saveAnswer('${esc(r.application_id)}', ${idx}, ${JSON.stringify(q.label)})">Save</button>
              </div>`).join('') + `</div>` : '';
          return `<tr>
            <td><strong>${esc(r.company)}</strong><br>${esc(r.title)}<br><a href="${esc(r.job_url)}" target="_blank" rel="noopener">Listing</a> | <a href="${esc(r.application_url)}" target="_blank" rel="noopener">Apply</a></td>
            <td>${esc(r.location)}<br><span class="badge">${esc(r.remote_scope)}</span> ${r.is_worldwide_remote ? '<span class="badge ok">Worldwide</span>' : ''}</td>
            <td>${esc(r.source)}<br><span class="badge">${esc(r.application_channel)}</span></td>
            <td>${esc((r.posting_date||'').slice(0,10))}</td>
            <td>${esc(r.eligibility)}<br>Score: <strong>${esc(r.fit_score ?? '-')}</strong></td>
            <td>Resume: ${r.resume?'YES':'NO'}<br>CL: ${r.cover_letter?'YES':'NO'}<br>Val: ${esc(r.content_validation)}</td>
            <td><span class="badge ${r.clever_status==='CLEVER_WIDGET_OUTPUT_USER_CONFIRMED'||r.clever_status==='HUMANIZED'?'ok':'warn'}">${esc(r.clever_status)}</span></td>
            <td><span class="badge">${esc(r.submission_readiness)}</span><br>${esc(r.exact_blocker)}</td>
            <td>${esc(r.next_action)}${qHtml}</td>
          </tr>`;
        }).join('')}</tbody></table>`;
    }

    async function saveAnswer(appId, idx, label) {
      const val = document.getElementById(`ans_${appId}_${idx}`).value.trim();
      if (!val) return;
      const res = await fetch('/api/review-centre/answer', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({ application_id: appId, label, answer: val })
      });
      const out = await res.json();
      alert(out.ok ? 'Answer saved to SQLite & Excel.' : ('Error: ' + out.error));
      if (out.ok) loadReviewCentre();
    }

    async function loadCleverWorkbench() {
      const d = await (await fetch('/api/clever/queue')).json();
      const w = d.widget;
      document.getElementById('cleverPrivacy').innerHTML =
        `<strong>${esc(w.branding_note)}</strong><br>${esc(w.privacy_notice)}<br>` +
        `Official site: <a href="${esc(w.official_url)}" target="_blank" rel="noopener">${esc(w.official_url)}</a> | ` +
        `API status: <a href="${esc(w.official_api_docs)}" target="_blank" rel="noopener">${esc(w.official_api_docs)}</a> (${esc(w.integration.status)})`;
      const slot = document.getElementById('widgetSlot');
      if (w.widget_loaded && w.widget_html) {
        slot.style.display = 'block';
        slot.innerHTML = `<strong>Official Clever Widget Embed</strong><div style="margin-top:8px;">${w.widget_html}</div>`;
      } else if (w.widget_error) {
        slot.style.display = 'block';
        slot.innerHTML = `<span class="msg err">${esc(w.widget_error)}</span>`;
      } else {
        slot.style.display = 'block';
        slot.innerHTML = `<em>No local widget snippet configured.</em> Set env var <code>CLEVER_WIDGET_SNIPPET_PATH</code> to an HTML file containing only your official Clever account embed snippet (preserving Clever branding).`;
      }

      const groups = d.groups || [];
      if (!groups.length) {
        document.getElementById('cleverQueue').innerHTML = '<div class="card">No content records in Clever Workbench queue.</div>';
        return;
      }
      document.getElementById('cleverQueue').innerHTML = groups.map(g => `
        <div class="wb-card">
          <h3>${esc(g.company)} — ${esc(g.title)} <span class="badge">${esc(g.app_humanization_status)}</span></h3>
          ${g.items.map(it => `
            <div style="border-top:1px solid #334155;padding-top:10px;margin-top:10px;">
              <div><strong>${esc(it.content_type)}</strong> <span class="badge ${it.status==='CLEVER_WIDGET_OUTPUT_USER_CONFIRMED'?'ok':'warn'}">${esc(it.status)}</span>
              ${it.redactions_applied.length ? `<span class="badge">PII Redacted: ${esc(it.redactions_applied.join(', '))}</span>` : ''}</div>
              <div class="wb-cols">
                <div>
                  <label>Original Text (PII-Redacted Copy for Clever)</label>
                  <textarea rows="6" readonly id="orig_${esc(it.record_id)}">${esc(it.pii_redacted_text)}</textarea>
                  <button class="btn secondary" style="margin-top:6px;" onclick="copyText('orig_${esc(it.record_id)}')">Copy PII-Redacted Text</button>
                </div>
                <div>
                  <label>Paste Actual Clever AI Returned Text</label>
                  <textarea rows="6" id="hum_${esc(it.record_id)}" placeholder="Paste the result returned by Clever AI Humanizer...">${esc(it.humanized_text)}</textarea>
                  <label style="display:block;margin-top:6px;font-size:12px;">
                    <input type="checkbox" id="chk_${esc(it.record_id)}" /> I confirm this text was genuinely processed by Clever AI Humanizer.
                  </label>
                  <button class="btn" style="margin-top:6px;" onclick="confirmClever('${esc(it.record_id)}')">Validate &amp; Approve Clever Output</button>
                  <div id="msg_${esc(it.record_id)}" class="msg"></div>
                </div>
              </div>
            </div>`).join('')}
        </div>`).join('');
    }

    function copyText(id) {
      const el = document.getElementById(id);
      el.select();
      navigator.clipboard?.writeText(el.value);
    }

    async function confirmClever(recId) {
      const text = document.getElementById('hum_' + recId).value;
      const checked = document.getElementById('chk_' + recId).checked;
      const msgEl = document.getElementById('msg_' + recId);
      const res = await fetch('/api/clever/submit-confirmed', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({ record_id: recId, humanized_text: text, user_confirmed_clever_processed: checked })
      });
      const out = await res.json();
      if (out.ok) {
        msgEl.className = 'msg';
        msgEl.textContent = `Approved (${out.status}) & passed factual validation.`;
        loadOverview();
      } else {
        msgEl.className = 'msg err';
        msgEl.textContent = out.error || (out.validation_issues || []).join('; ');
      }
    }

    loadOverview();
  </script>
</body>
</html>"""

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
    port = int(os.environ.get("DASHBOARD_PORT", "8787"))
    if host not in {"127.0.0.1", "localhost", "::1"} and not (os.environ.get("DASHBOARD_AUTH_TOKEN") or "").strip():
        print("WARNING: DASHBOARD_HOST is non-loopback without DASHBOARD_AUTH_TOKEN set!", file=sys.stderr)
    uvicorn.run(app, host=host, port=port)
