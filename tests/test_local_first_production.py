from __future__ import annotations

import os
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.portal_monitor import (
    PORTAL_ACCESS_STATES,
    EmployerPortalMonitor,
    classify_portal_page,
)
from application_engine.six_hour_report import REQUIRED_SHEETS, current_six_hour_window_ist
from core.config import load_config
from core.execution_lease import ExecutionLeaseConflict, ExecutionLeaseManager
from core.recovery import (
    create_full_local_backup,
    detect_missed_windows,
    run_missed_recovery,
    verify_backup_restore_to_temp,
)
from dashboard.local_server import create_app
from database.db import Database
from scheduler.windows_task_scheduler import write_all_schedule_xmls


def test_execution_lease_and_idempotency_claims(tmp_path: Path):
    db = Database(tmp_path / "lease.db")
    mgr = ExecutionLeaseManager(db, mode="LOCAL")
    assert mgr.status()["cost_tier"] == "ZERO_COST_LOCAL"
    assert mgr.status()["pc_off_state"] == "OFFLINE_PAUSED"

    with mgr.acquire("send-report", owner="runner-a", ttl_seconds=120) as meta:
        assert meta["execution_mode"] == "LOCAL"
        with pytest.raises(ExecutionLeaseConflict):
            with mgr.acquire("send-report", owner="runner-b", ttl_seconds=120):
                pass
    assert mgr.active_leases() == []

    # Expired lease can be reclaimed safely
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(microsecond=0).isoformat()
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO execution_leases (lease_key, owner, execution_mode, host, pid, acquired_at, expires_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("run-scheduled", "dead-host", "LOCAL", "OLDPC", 123, past, past, past),
        )
    with mgr.acquire("run-scheduled", owner="runner-c", ttl_seconds=120):
        assert len(mgr.active_leases()) == 1

    # Idempotency claim prevents duplicate submission/report across retries
    assert mgr.claim_idempotency("report:2026-12-25_12_IST", task_name="send-report", owner="runner-c") is True
    assert mgr.claim_idempotency("report:2026-12-25_12_IST", task_name="send-report", owner="runner-d") is False
    mgr.finalize_idempotency("report:2026-12-25_12_IST", status="DONE")
    mgr.release_idempotency("report:2026-12-25_12_IST")  # Must NOT delete finalized claim
    assert mgr.claim_idempotency("report:2026-12-25_12_IST", task_name="send-report", owner="runner-e") is False


def test_missed_window_detection_and_safe_recovery_skips_sent_report(tmp_path: Path):
    db = Database(tmp_path / "rec.db")
    cfg = load_config(ROOT)
    cfg.root = tmp_path
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tracker").mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    wk, _, _ = current_six_hour_window_ist(now)
    recent_iso = (now - timedelta(minutes=20)).replace(microsecond=0).isoformat()
    old_iso = (now - timedelta(hours=4)).replace(microsecond=0).isoformat()

    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO execution_history (run_id, command, started_at, finished_at, status) VALUES ('r1', 'run-scheduled', ?, ?, 'COMPLETED')",
            (recent_iso, recent_iso),
        )
        conn.execute(
            "INSERT INTO monitoring_checkpoints (checkpoint_key, value, updated_at) VALUES ('gmail_inbox_last_poll', ?, ?)",
            (old_iso, old_iso),
        )
        conn.execute(
            """
            INSERT INTO report_runs (
                report_id, window_key, period_start_ist, period_end_ist, recipient, subject,
                workbook_path, workbook_valid, workbook_size_bytes, gmail_message_id, delivery_status,
                attempts, created_at, sent_at, updated_at
            ) VALUES ('rpt1', ?, ?, ?, 'x@y.com', 's', 'p', 1, 2048, 'g1', 'ACCEPTED_BY_GMAIL', 1, ?, ?, ?)
            """,
            (wk, recent_iso, recent_iso, recent_iso, recent_iso, recent_iso),
        )

    missed = detect_missed_windows(db, now_utc=now)
    assert missed["discovery"]["overdue"] is False
    assert missed["monitoring"]["overdue"] is True
    assert missed["report"]["already_sent"] is True
    assert missed["report"]["overdue"] is False
    assert missed["any_overdue"] is True

    dr = run_missed_recovery(db, cfg, dry_run=True)
    assert dr["dry_run"] is True
    assert dr["actions"] == {}


def test_full_local_backup_excludes_secrets_and_restores_to_temp(tmp_path: Path):
    db_path = tmp_path / "database" / "jobs.db"
    db = Database(db_path)
    db.upsert_job({
        "job_id": "j_bk1", "source_name": "greenhouse", "source_job_id": "1",
        "ats_platform": "greenhouse", "company": "BackupCo", "title": "SWE",
        "description": "Python", "location": "Bengaluru", "work_mode": "Onsite",
        "employment_type": "Full-time", "original_url": "https://example.com/1",
        "application_url": "https://example.com/1", "dedup_key": "dk_bk1", "content_hash": "ch_bk1",
    })
    db.get_or_create_application("j_bk1", initial_status="EMAIL_SENT")

    # Create dummy secrets/files that MUST NEVER enter the backup archive
    (tmp_path / ".env").write_text("SECRET=DO_NOT_BACKUP", encoding="utf-8")
    (tmp_path / "secrets").mkdir(parents=True, exist_ok=True)
    (tmp_path / "secrets" / "google-oauth-client.json").write_text("{}", encoding="utf-8")
    (tmp_path / "database" / "vault").mkdir(parents=True, exist_ok=True)
    (tmp_path / "database" / "vault" / "gmail_tokens.enc").write_text("enc", encoding="utf-8")
    (tmp_path / "browser_data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "browser_data" / "cookies").write_text("cookie", encoding="utf-8")
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "application_policy.yaml").write_text("mode: MODE_2_BATCH_APPROVAL\n", encoding="utf-8")

    cfg = load_config(ROOT)
    cfg.root = tmp_path
    res = create_full_local_backup(db, cfg, backup_dir=tmp_path / "database" / "backups")
    assert res["ok"] is True
    assert res["secrets_excluded"] is True

    with zipfile.ZipFile(res["archive_path"], "r") as zf:
        names = zf.namelist()
    assert not any(".env" in n or "secrets/" in n or "vault/" in n or "browser_data/" in n for n in names)
    assert any(n.startswith("database/jobs_backup_") for n in names)
    assert "config/application_policy.yaml" in names

    restored = verify_backup_restore_to_temp(Path(res["db_backup_path"]), tmp_path / "restore_tmp")
    assert restored["ok"] is True
    assert restored["integrity_check"] == "ok"
    assert restored["foreign_key_violations"] == 0
    assert restored["discovered_jobs"] == 1
    assert restored["applications"] == 1


def test_portal_monitor_explicit_access_states(tmp_path: Path):
    assert classify_portal_page("Please verify you are human (hCaptcha)", 200, "https://example.com")["monitor_status"] == "CAPTCHA_REQUIRED"
    assert classify_portal_page("Enter your 2FA authenticator app code", 200, "https://example.com")["monitor_status"] == "MFA_REQUIRED"
    assert classify_portal_page("Sign in to view your application status", 200, "https://example.com")["monitor_status"] == "AUTH_REQUIRED"
    assert classify_portal_page("Server error", 503, "https://example.com")["monitor_status"] == "PORTAL_UNAVAILABLE"
    assert classify_portal_page("", None, "mailto:hr@example.com")["monitor_status"] == "NOT_SUPPORTED"
    assert classify_portal_page("Application received and active", 200, "https://example.com")["monitor_status"] == "MONITORED_SUCCESSFULLY"

    db = Database(tmp_path / "pm.db")
    db.upsert_job({
        "job_id": "j_em", "source_name": "hn_hiring", "source_job_id": "1",
        "ats_platform": "email", "company": "MailCo", "title": "SWE",
        "description": "Email hr@mailco.com", "location": "Remote", "work_mode": "Remote",
        "employment_type": "Full-time", "original_url": "mailto:hr@mailco.com",
        "application_url": "mailto:hr@mailco.com", "dedup_key": "dk_em", "content_hash": "ch_em",
    })
    aid = db.get_or_create_application("j_em", initial_status="EMAIL_SENT")["application_id"]
    out = EmployerPortalMonitor(db, tmp_path / "prof").run_monitor(dry_run=False)
    assert out["results"][0]["status"] == "MONITORED_VIA_EMAIL"
    assert out["results"][0]["status"] in PORTAL_ACCESS_STATES
    assert out["results"][0]["application_id"] == aid
    assert out["results"][0]["last_successful_at"] is not None


def test_required_sheets_has_all_eight_sheets_and_xml_has_restart_policy(tmp_path: Path):
    assert len(REQUIRED_SHEETS) == 8
    assert "Resume Versions" in REQUIRED_SHEETS

    xmls = write_all_schedule_xmls(tmp_path, ROOT)
    for name, path in xmls.items():
        txt = path.read_text(encoding="utf-16")
        assert "<StartWhenAvailable>true</StartWhenAvailable>" in txt
        assert "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" in txt
        assert "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>" in txt
        assert "<WakeToRun>false</WakeToRun>" in txt
        assert "<RestartOnFailure>" in txt
        assert "<Count>3</Count>" in txt


def test_dashboard_optional_auth_guard_and_ops_status(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DASHBOARD_AUTH_TOKEN", raising=False)
    client = TestClient(create_app())
    r = client.get("/api/ops/status")
    assert r.status_code == 200
    body = r.json()
    assert body["execution"]["execution_mode"] == "LOCAL"
    assert body["execution"]["pc_off_state"] == "OFFLINE_PAUSED"
    assert "missed_windows" in body
    assert "recent_reports" in body
    assert "recent_source_scans" in body

    monkeypatch.setenv("DASHBOARD_AUTH_TOKEN", "test-secret-token-123")
    r_unauth = client.get("/api/ops/status")
    assert r_unauth.status_code == 401
    r_wrong = client.get("/api/ops/status", headers={"Authorization": "Bearer wrong"})
    assert r_wrong.status_code == 401
    r_ok_bearer = client.get("/api/ops/status", headers={"Authorization": "Bearer test-secret-token-123"})
    assert r_ok_bearer.status_code == 200
    r_ok_key = client.get("/api/ops/status", headers={"X-API-Key": "test-secret-token-123"})
    assert r_ok_key.status_code == 200
