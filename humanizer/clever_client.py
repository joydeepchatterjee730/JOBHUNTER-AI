from __future__ import annotations

import os
from typing import Any

import httpx


class CleverOfficialAPIClient:
    """Client activated ONLY when user provides officially documented Clever API URL + key.

    Never guesses endpoints or scrapes cleverhumanizer.ai web UI.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        auth_header: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = (base_url or os.environ.get("CLEVER_API_BASE_URL", "")).strip()
        self.api_key = (api_key or os.environ.get("CLEVER_API_KEY", "")).strip()
        self.auth_header = (auth_header or os.environ.get("CLEVER_API_AUTH_HEADER", "Authorization")).strip()
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def humanize(self, text: str) -> dict[str, Any]:
        if not self.is_configured():
            return {
                "ok": False,
                "status": "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE",
                "error": "No official Clever AI REST API endpoint/key configured.",
            }
        headers = {"Content-Type": "application/json"}
        if self.auth_header.lower() == "authorization":
            headers["Authorization"] = f"Bearer {self.api_key}"
        else:
            headers[self.auth_header] = self.api_key
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(self.base_url, headers=headers, json={"text": text})
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "status": "HUMANIZATION_FAILED",
                    "error": f"Clever API HTTP {resp.status_code}: {resp.text[:250]}",
                }
            data = resp.json()
            out_text = data.get("humanized_text") or data.get("output") or data.get("text")
            if not out_text:
                return {
                    "ok": False,
                    "status": "HUMANIZATION_FAILED",
                    "error": "Clever API response missing output text field.",
                }
            return {"ok": True, "status": "HUMANIZED", "humanized_text": str(out_text)}
