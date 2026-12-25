from __future__ import annotations

import os
import socket
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from core.utils import utc_now_iso
from database.db import Database

VALID_EXECUTION_MODES = {"LOCAL", "CLOUD", "CLOUD_WITH_LOCAL_FALLBACK"}


def get_execution_mode() -> str:
    raw = (os.environ.get("EXECUTION_MODE") or "LOCAL").strip().upper()
    return raw if raw in VALID_EXECUTION_MODES else "LOCAL"


class ExecutionLeaseConflict(RuntimeError):
    """Raised when another local or external scheduler currently holds a DB lease."""


class ExecutionLeaseManager:
    """DB-backed leases and idempotency claims preventing duplicate execution across runners."""

    def __init__(self, db: Database, mode: str | None = None) -> None:
        self.db = db
        self.mode = (mode or get_execution_mode()).strip().upper()
        if self.mode not in VALID_EXECUTION_MODES:
            self.mode = "LOCAL"
        self.host = socket.gethostname()
        self.pid = os.getpid()

    @contextmanager
    def acquire(
        self,
        lease_key: str,
        *,
        owner: str = "jobhunter",
        ttl_seconds: int = 3600,
    ) -> Iterator[dict[str, Any]]:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()
        exp_iso = (now_dt + timedelta(seconds=max(30, int(ttl_seconds)))).replace(microsecond=0).isoformat()

        acquired = False
        with self.db.transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT owner, host, pid, expires_at FROM execution_leases WHERE lease_key = ?",
                (lease_key,),
            ).fetchone()
            if row is not None:
                try:
                    exp_dt = datetime.fromisoformat(str(row["expires_at"]))
                except ValueError:
                    exp_dt = now_dt - timedelta(seconds=1)
                if exp_dt > now_dt:
                    raise ExecutionLeaseConflict(
                        f"Lease '{lease_key}' held by {row['owner']} on {row['host']} (pid={row['pid']}) until {row['expires_at']}"
                    )
            conn.execute(
                """
                INSERT INTO execution_leases (lease_key, owner, execution_mode, host, pid, acquired_at, expires_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(lease_key) DO UPDATE SET
                    owner=excluded.owner,
                    execution_mode=excluded.execution_mode,
                    host=excluded.host,
                    pid=excluded.pid,
                    acquired_at=excluded.acquired_at,
                    expires_at=excluded.expires_at,
                    updated_at=excluded.updated_at
                """,
                (lease_key, owner, self.mode, self.host, self.pid, now_iso, exp_iso, now_iso),
            )
            acquired = True

        meta = {
            "lease_key": lease_key,
            "owner": owner,
            "execution_mode": self.mode,
            "host": self.host,
            "pid": self.pid,
            "acquired_at": now_iso,
            "expires_at": exp_iso,
        }
        try:
            yield meta
        finally:
            if acquired:
                with self.db.transaction() as conn:
                    conn.execute(
                        "DELETE FROM execution_leases WHERE lease_key = ? AND owner = ? AND pid = ?",
                        (lease_key, owner, self.pid),
                    )

    def claim_idempotency(
        self,
        claim_key: str,
        *,
        task_name: str,
        owner: str = "jobhunter",
        details: str = "",
    ) -> bool:
        """Atomically claim an idempotency key. Returns True if newly claimed, False if already seen."""
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO idempotency_claims (
                    claim_key, task_name, owner, execution_mode, status, details, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'CLAIMED', ?, ?, ?)
                """,
                (claim_key, task_name, owner, self.mode, details, now_iso, now_iso),
            )
            return cur.rowcount == 1

    def finalize_idempotency(self, claim_key: str, *, status: str, details: str = "") -> None:
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE idempotency_claims SET status = ?, details = ?, updated_at = ? WHERE claim_key = ?",
                (status, details, now_iso, claim_key),
            )

    def release_idempotency(self, claim_key: str) -> None:
        """Remove an uncompleted claim only when execution safely failed before side effects."""
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM idempotency_claims WHERE claim_key = ? AND status = 'CLAIMED'",
                (claim_key,),
            )

    def active_leases(self) -> list[dict[str, Any]]:
        now_iso = utc_now_iso()
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT lease_key, owner, execution_mode, host, pid, acquired_at, expires_at FROM execution_leases WHERE expires_at > ? ORDER BY acquired_at DESC",
                (now_iso,),
            ).fetchall()
            return [dict(r) for r in rows]

    def status(self) -> dict[str, Any]:
        return {
            "execution_mode": self.mode,
            "cost_tier": "ZERO_COST_LOCAL" if self.mode == "LOCAL" else "OPTIONAL_EXTERNAL",
            "host": self.host,
            "pc_off_state": "OFFLINE_PAUSED" if self.mode == "LOCAL" else "HOST_DEPENDENT",
            "active_leases": self.active_leases(),
        }
