from __future__ import annotations

from database.db import Database


class UsageMonitor:
    """Tracks token usage per session and enforces configurable daily budgets."""

    def __init__(self, db: Database, daily_budget: int = 250000) -> None:
        self.db = db
        self.daily_budget = daily_budget

    def record_usage(self, provider: str, model: str, tokens: int) -> None:
        key = "ai_usage_totals"
        totals = self.db.get_setting(key, {"tokens": 0, "calls": 0, "by_provider": {}})
        totals["tokens"] = int(totals.get("tokens", 0)) + max(0, tokens)
        totals["calls"] = int(totals.get("calls", 0)) + 1
        bp = totals.setdefault("by_provider", {})
        bp[provider] = int(bp.get(provider, 0)) + max(0, tokens)
        totals["last_model"] = model
        self.db.set_setting(key, totals)

    def within_budget(self) -> bool:
        totals = self.db.get_setting("ai_usage_totals", {"tokens": 0})
        return int(totals.get("tokens", 0)) < self.daily_budget

    def summary(self) -> dict:
        return self.db.get_setting("ai_usage_totals", {"tokens": 0, "calls": 0, "by_provider": {}})
