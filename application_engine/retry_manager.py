from __future__ import annotations

from database.db import Database


class RetryManager:
    """Selects safely retryable FAILED applications (never retries APPLIED)."""

    def __init__(self, db: Database, max_retries: int = 3) -> None:
        self.db = db
        self.max_retries = max_retries

    def get_retryable(self) -> list[dict]:
        failed = self.db.list_applications(status="FAILED")
        return [
            a for a in failed
            if not a.get("submission_verified") and int(a.get("retry_count", 0)) < self.max_retries
        ]
