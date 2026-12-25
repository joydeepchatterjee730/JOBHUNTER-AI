from __future__ import annotations

import json
import uuid
from typing import Any

from core.statuses import TERMINAL_APPLIED_STATUSES
from core.utils import utc_now_iso
from database.db import Database


class CompletionQueueManager:
    """Persistent SQLite-backed queue for multi-vacancy application completion and crash resumption."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def enqueue(
        self,
        *,
        application_id: str,
        job_id: str,
        stage: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Idempotently enqueue an application task; never re-enqueues verified APPLIED applications."""
        app = self.db.get_application(application_id)
        if app and app.get("status") in TERMINAL_APPLIED_STATUSES and app.get("submission_verified") == 1:
            return {"enqueued": False, "reason": "ALREADY_APPLIED_VERIFIED", "application_id": application_id}

        with self.db.transaction() as conn:
            existing = conn.execute(
                """
                SELECT * FROM pending_tasks
                WHERE application_id = ? AND task_type = 'COMPLETE_APPLICATION'
                  AND status IN ('PENDING', 'IN_PROGRESS', 'PAUSED')
                LIMIT 1
                """,
                (application_id,),
            ).fetchone()
            now = utc_now_iso()
            if existing:
                conn.execute(
                    "UPDATE pending_tasks SET payload_json = ?, updated_at = ? WHERE task_id = ?",
                    (json.dumps({**(payload or {}), "stage": stage}), now, existing["task_id"]),
                )
                return {"enqueued": True, "deduplicated": True, "task_id": existing["task_id"], "stage": stage}

            task_id = f"task_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO pending_tasks (task_id, task_type, job_id, application_id, payload_json, status, created_at, updated_at)
                VALUES (?, 'COMPLETE_APPLICATION', ?, ?, ?, 'PENDING', ?, ?)
                """,
                (task_id, job_id, application_id, json.dumps({**(payload or {}), "stage": stage}), now, now),
            )
            return {"enqueued": True, "deduplicated": False, "task_id": task_id, "stage": stage}

    def list_queue(self, statuses: tuple[str, ...] = ("PENDING", "IN_PROGRESS", "PAUSED")) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in statuses)
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT t.*, a.status AS app_status, a.humanization_status, a.content_validated,
                       a.submission_verified, j.company, j.title, j.ats_platform, j.location
                FROM pending_tasks t
                LEFT JOIN applications a ON t.application_id = a.application_id
                LEFT JOIN discovered_jobs j ON t.job_id = j.job_id
                WHERE t.task_type = 'COMPLETE_APPLICATION' AND t.status IN ({placeholders})
                ORDER BY t.created_at ASC
                """,
                statuses,
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d.get("payload_json") or "{}")
            out.append(d)
        return out

    def update_task(
        self,
        task_id: str,
        *,
        status: str,
        stage: str | None = None,
        error: str | None = None,
        increment_attempt: bool = False,
    ) -> None:
        now = utc_now_iso()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT payload_json, attempts FROM pending_tasks WHERE task_id = ?", (task_id,)).fetchone()
            if not row:
                return
            payload = json.loads(row["payload_json"] or "{}")
            if stage:
                payload["stage"] = stage
            attempts = int(row["attempts"]) + (1 if increment_attempt else 0)
            conn.execute(
                """
                UPDATE pending_tasks
                SET status = ?, payload_json = ?, attempts = ?, last_error = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (status, json.dumps(payload), attempts, error, now, task_id),
            )

    def recover_interrupted(self) -> int:
        """Reset any interrupted IN_PROGRESS completion tasks back to PENDING for safe restart recovery."""
        return self.db.recover_interrupted_tasks()
