from __future__ import annotations

import shutil
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from application_engine.six_hour_report import current_six_hour_window_ist
from core.config import AppConfig
from core.execution_lease import ExecutionLeaseConflict, ExecutionLeaseManager
from core.process_lock import ProcessLockError, acquire_process_lock
from core.utils import utc_now_iso
from database.db import Database


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def detect_missed_windows(
    db: Database,
    *,
    now_utc: datetime | None = None,
    discovery_interval_hours: float = 2.0,
    monitor_interval_hours: float = 2.0,
) -> dict[str, Any]:
    """Detect overdue discovery, monitoring, or 6-hour IST Excel report windows after PC sleep/off."""
    now = now_utc or datetime.now(timezone.utc)
    grace = timedelta(minutes=10)

    with db.transaction() as conn:
        last_disc_row = conn.execute(
            """
            SELECT finished_at, started_at, status FROM execution_history
            WHERE command IN ('run-scheduled', 'run') AND status = 'COMPLETED'
            ORDER BY COALESCE(finished_at, started_at) DESC LIMIT 1
            """
        ).fetchone()
        last_poll_row = conn.execute(
            "SELECT value, updated_at FROM monitoring_checkpoints WHERE checkpoint_key = 'gmail_inbox_last_poll'"
        ).fetchone()
        wk, _, _ = current_six_hour_window_ist(now)
        rpt_row = conn.execute(
            "SELECT delivery_status, sent_at FROM report_runs WHERE window_key = ?", (wk,)
        ).fetchone()
        pending_notifs = int(
            conn.execute(
                "SELECT COUNT(*) FROM notification_queue WHERE delivery_status = 'PENDING_RETRY'"
            ).fetchone()[0]
        )

    last_disc_dt = _parse_iso(
        (last_disc_row["finished_at"] or last_disc_row["started_at"]) if last_disc_row else None
    )
    last_poll_dt = _parse_iso(
        (last_poll_row["updated_at"] or last_poll_row["value"]) if last_poll_row else None
    )

    disc_overdue = (last_disc_dt is None) or ((now - last_disc_dt) > (timedelta(hours=discovery_interval_hours) + grace))
    mon_overdue = (last_poll_dt is None) or ((now - last_poll_dt) > (timedelta(hours=monitor_interval_hours) + grace))
    rpt_sent = bool(rpt_row and rpt_row["delivery_status"] == "ACCEPTED_BY_GMAIL")
    rpt_overdue = not rpt_sent

    return {
        "checked_at_utc": now.replace(microsecond=0).isoformat(),
        "current_report_window_ist": wk,
        "discovery": {
            "last_completed_at": last_disc_dt.isoformat() if last_disc_dt else None,
            "overdue": disc_overdue,
            "interval_hours": discovery_interval_hours,
        },
        "monitoring": {
            "last_completed_at": last_poll_dt.isoformat() if last_poll_dt else None,
            "overdue": mon_overdue,
            "interval_hours": monitor_interval_hours,
        },
        "report": {
            "window_key": wk,
            "already_sent": rpt_sent,
            "overdue": rpt_overdue,
            "last_sent_at": rpt_row["sent_at"] if rpt_row else None,
        },
        "pending_notification_retries": pending_notifs,
        "any_overdue": disc_overdue or mon_overdue or rpt_overdue or (pending_notifs > 0),
    }


def run_missed_recovery(
    db: Database,
    config: AppConfig,
    *,
    dry_run: bool = True,
    gmail_client: Any | None = None,
) -> dict[str, Any]:
    """Safely recover ONLY overdue tasks under PID locks & DB leases. Never replays submissions."""
    missed = detect_missed_windows(db)
    actions: dict[str, Any] = {}
    if dry_run:
        return {"dry_run": True, "missed": missed, "actions": actions, "note": "Dry run only; no tasks executed."}

    lease_mgr = ExecutionLeaseManager(db)
    try:
        with lease_mgr.acquire("recover-missed", owner="recover-missed", ttl_seconds=1800):
            if missed["discovery"]["overdue"]:
                lock_p = config.logs_dir / "locks" / "run_scheduled.lock"
                try:
                    with acquire_process_lock(lock_p, owner="recover-discovery"):
                        from core.pipeline import JobHunterPipeline

                        actions["discovery"] = JobHunterPipeline(config).run_scheduled_safe(max_prepare=0, max_eval=20)
                except ProcessLockError as exc:
                    actions["discovery"] = {"status": "SKIPPED_LOCKED", "reason": str(exc)}

            if missed["monitoring"]["overdue"] or missed["pending_notification_retries"] > 0:
                lock_p = config.logs_dir / "locks" / "monitor_applications.lock"
                try:
                    with acquire_process_lock(lock_p, owner="recover-monitoring"):
                        from application_engine.gmail_client import GmailClient
                        from application_engine.inbox_monitor import GmailInboxMonitor
                        from application_engine.notifications import CandidateNotifier
                        from application_engine.portal_monitor import EmployerPortalMonitor
                        from tracker.excel_manager import ExcelTrackerManager

                        gc = gmail_client or GmailClient(
                            client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
                            vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
                            logs_dir=config.logs_dir,
                        )
                        inbox = GmailInboxMonitor(db, gc).poll_inbox()
                        portal = EmployerPortalMonitor(db, config.root / "browser_data" / "portals").run_monitor(dry_run=False)
                        notifier = CandidateNotifier(db, gc, gc.expected_email)
                        retried = notifier.retry_pending_notifications(dry_run=False)
                        notified = [notifier.notify_employer_event(ev, dry_run=False) for ev in (inbox.get("events") or [])]
                        ExcelTrackerManager(db, config.tracker_path).sync()
                        actions["monitoring"] = {
                            "inbox": inbox,
                            "portal": portal,
                            "retried": retried,
                            "notifications": notified,
                        }
                except ProcessLockError as exc:
                    actions["monitoring"] = {"status": "SKIPPED_LOCKED", "reason": str(exc)}

            if missed["report"]["overdue"]:
                lock_p = config.logs_dir / "locks" / "send_report.lock"
                try:
                    with acquire_process_lock(lock_p, owner="recover-report"):
                        from application_engine.gmail_client import GmailClient
                        from application_engine.six_hour_report import SixHourReportGenerator

                        gc = gmail_client or GmailClient(
                            client_secrets_path=config.root / "secrets" / "google-oauth-client.json",
                            vault_path=config.root / "database" / "vault" / "gmail_tokens.enc",
                            logs_dir=config.logs_dir,
                        )
                        actions["report"] = SixHourReportGenerator(
                            db, config.tracker_path, gc, gc.expected_email
                        ).generate_and_send(dry_run=False)
                except ProcessLockError as exc:
                    actions["report"] = {"status": "SKIPPED_LOCKED", "reason": str(exc)}
    except ExecutionLeaseConflict as exc:
        return {"dry_run": False, "status": "SKIPPED_LEASE_HELD", "reason": str(exc), "missed": missed}

    return {"dry_run": False, "status": "RECOVERY_COMPLETED", "missed": missed, "actions": actions}


def create_full_local_backup(db: Database, config: AppConfig, *, backup_dir: Path | None = None) -> dict[str, Any]:
    """Create verified atomic SQLite backup + non-secret documents/config ZIP archive.

    STRICTLY EXCLUDES `.env`, `secrets/`, `database/vault/`, and `browser_data/`.
    """
    target_dir = Path(backup_dir) if backup_dir else (config.root / "database" / "backups")
    target_dir.mkdir(parents=True, exist_ok=True)
    db_backup = db.backup(target_dir)

    stamp = utc_now_iso().replace(":", "-")
    zip_path = target_dir / f"jobhunter_local_backup_{stamp}.zip"
    included_files = 0
    with zipfile.ZipFile(str(zip_path), "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(str(db_backup), arcname=f"database/{db_backup.name}")
        included_files += 1
        if config.tracker_path.exists():
            zf.write(str(config.tracker_path), arcname=f"tracker/{config.tracker_path.name}")
            included_files += 1
        safe_dirs = [
            config.root / "config",
            config.root / "output" / "tailored_resumes",
            config.root / "output" / "cover_letters",
        ]
        for sdir in safe_dirs:
            if not sdir.exists():
                continue
            for fp in sorted(sdir.rglob("*")):
                if fp.is_file() and fp.suffix.lower() not in {".env", ".key", ".pem", ".token", ".enc"}:
                    rel = fp.relative_to(config.root).as_posix()
                    zf.write(str(fp), arcname=rel)
                    included_files += 1
        if config.profile_path.exists():
            zf.write(str(config.profile_path), arcname="profile/master_profile.json")
            included_files += 1

    # Independently verify archive readability
    with zipfile.ZipFile(str(zip_path), "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"Backup ZIP integrity check failed at member: {bad}")
        member_count = len(zf.namelist())

    return {
        "ok": True,
        "db_backup_path": str(db_backup),
        "db_backup_bytes": db_backup.stat().st_size,
        "archive_path": str(zip_path),
        "archive_bytes": zip_path.stat().st_size,
        "included_files": included_files,
        "zip_member_count": member_count,
        "secrets_excluded": True,
    }


def verify_backup_restore_to_temp(backup_path: Path, temp_dir: Path) -> dict[str, Any]:
    """Safely restore a SQLite backup to a temporary copy and run integrity + row checks."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    restored = temp_dir / f"restored_{Path(backup_path).name}"
    shutil.copy2(str(backup_path), str(restored))
    conn = sqlite3.connect(str(restored))
    try:
        ic = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fks = conn.execute("PRAGMA foreign_key_check").fetchall()
        jobs_cnt = int(conn.execute("SELECT COUNT(*) FROM discovered_jobs").fetchone()[0])
        apps_cnt = int(conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0])
    finally:
        conn.close()
    return {
        "ok": ic == "ok" and len(fks) == 0,
        "integrity_check": ic,
        "foreign_key_violations": len(fks),
        "discovered_jobs": jobs_cnt,
        "applications": apps_cnt,
        "restored_temp_path": str(restored),
    }


def get_local_health_report(db: Database, config: AppConfig) -> dict[str, Any]:
    """Comprehensive zero-cost local-first health snapshot (no secrets exposed)."""
    with db.transaction() as conn:
        ic = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fks = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        migrations = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]
        scans = int(conn.execute("SELECT COUNT(*) FROM source_scan_logs").fetchone()[0])
        reports = [
            dict(r) for r in conn.execute(
                "SELECT window_key, delivery_status, gmail_message_id, sent_at FROM report_runs ORDER BY created_at DESC LIMIT 5"
            ).fetchall()
        ]
    bdir = config.root / "database" / "backups"
    backups = sorted(bdir.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True) if bdir.exists() else []
    lease_status = ExecutionLeaseManager(db).status()
    return {
        "checked_at_utc": utc_now_iso(),
        "execution": lease_status,
        "pc_off_note": "When Windows is powered off or sleeping, ALL scheduled discovery, monitoring, notifications, and 6-hour Excel reports pause (OFFLINE/PAUSED). Missed windows recover on wake/logon.",
        "db": {
            "path": str(config.db_path),
            "size_bytes": config.db_path.stat().st_size if config.db_path.exists() else 0,
            "integrity_check": ic,
            "foreign_key_violations": fks,
            "migrations": migrations,
            "source_scan_logs": scans,
        },
        "missed_windows": detect_missed_windows(db),
        "recent_reports": reports,
        "last_backup": {
            "path": str(backups[0]),
            "size_bytes": backups[0].stat().st_size,
        } if backups else None,
        "analytics": db.get_analytics(),
    }
