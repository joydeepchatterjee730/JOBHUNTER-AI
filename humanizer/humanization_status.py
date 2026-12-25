from __future__ import annotations

import os
from typing import Any

from core.statuses import HumanizationStatus


def detect_clever_integration_status() -> dict[str, Any]:
    """Honestly report Clever AI Humanizer capability without inventing endpoints."""
    api_url = os.environ.get("CLEVER_API_BASE_URL", "").strip()
    api_key = os.environ.get("CLEVER_API_KEY", "").strip()
    widget_path = os.environ.get("CLEVER_WIDGET_SNIPPET_PATH", "").strip()

    if api_url and api_key:
        return {
            "mode": "clever_official_api",
            "status": "CONFIGURED_UNVERIFIED",
            "api_configured": True,
            "widget_configured": bool(widget_path),
            "message": "Official Clever API env vars configured; live handshake required before claiming CONNECTED.",
        }
    if widget_path:
        return {
            "mode": "clever_widget_manual",
            "status": HumanizationStatus.WAITING_FOR_CLEVER.value,
            "api_configured": False,
            "widget_configured": True,
            "message": (
                "Official Clever widget snippet configured for human-in-the-loop use. "
                "Programmatic backend API unavailable."
            ),
        }
    return {
        "mode": "manual_queue",
        "status": HumanizationStatus.CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE.value,
        "api_configured": False,
        "widget_configured": False,
        "message": (
            "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE: https://cleverhumanizer.ai/api "
            "does not publish an open documented REST JSON API. Pending items are queued in "
            "output/clever_queue/ for official web/widget processing and import back. "
            "No internal LLM rewrite is substituted."
        ),
    }
