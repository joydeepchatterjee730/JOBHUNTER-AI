from __future__ import annotations

from core.config import AppConfig
from database.db import Database


class SourceManager:
    """Syncs configured source metadata and classifications into SQLite."""

    def __init__(self, db: Database, config: AppConfig) -> None:
        self.db = db
        self.config = config

    def sync_registry(self) -> None:
        sources_cfg = (self.config.sources or {}).get("sources") or {}
        for name, meta in sources_cfg.items():
            self.db.register_source(
                source_name=name,
                source_type=str(meta.get("type", "unknown")),
                classification=str(meta.get("classification", "NOT_SUPPORTED")),
                apply_classification=str(meta.get("apply_classification", "NOT_SUPPORTED")),
                enabled=bool(meta.get("enabled", False)),
                config=meta,
            )
