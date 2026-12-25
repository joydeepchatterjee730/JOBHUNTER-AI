from __future__ import annotations

import os
from typing import Any

from ai_engine.providers.base import LLMProvider


class OpenAIAPIProvider(LLMProvider):
    """Official OpenAI API SDK provider (separate pay-as-you-go billing)."""

    provider_name = "openai_api"

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        self.cfg = cfg or {}
        self.env_key = self.cfg.get("env_key", "OPENAI_API_KEY")
        self.model_override = os.environ.get("OPENAI_MODEL_OVERRIDE", "").strip() or None

    def is_available(self) -> bool:
        return bool(self.cfg.get("enabled", True) and os.environ.get(self.env_key, "").strip())

    def status(self) -> dict[str, Any]:
        avail = self.is_available()
        return {
            "provider": self.provider_name,
            "authenticated": avail,
            "status": "CONNECTED" if avail else "CREDENTIALS_MISSING",
            "message": "" if avail else f"Set {self.env_key} in environment or .env to enable OpenAI API.",
            "billing": "Separate pay-as-you-go OpenAI API billing (not included in ChatGPT Plus/Pro).",
        }

    def _client(self) -> Any:
        from openai import OpenAI

        return OpenAI(api_key=os.environ[self.env_key])

    def list_models(self) -> list[str]:
        if not self.is_available():
            return []
        try:
            models = self._client().models.list()
            return sorted(m.id for m in models.data if m.id)
        except Exception:
            return []

    def _pick_model(self, requested: str | None) -> str:
        if requested:
            return requested
        if self.model_override:
            return self.model_override
        available = self.list_models()
        for fam in self.cfg.get("preferred_model_families", ["gpt-4.1", "gpt-4o", "gpt-4o-mini"]):
            for mid in available:
                if mid.startswith(fam):
                    return mid
        if available:
            return available[0]
        raise RuntimeError("Could not discover an accessible OpenAI model. Set OPENAI_MODEL_OVERRIDE.")

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        model: str | None = None,
        temperature: float = 0.2,
    ) -> tuple[str, dict[str, Any]]:
        client = self._client()
        chosen_model = self._pick_model(model)
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        resp = client.chat.completions.create(
            model=chosen_model,
            messages=messages,
            temperature=temperature,
        )
        text = (resp.choices[0].message.content or "").strip()
        usage = resp.usage
        total_tokens = int(usage.total_tokens) if usage and usage.total_tokens else 0
        return text, {"provider": self.provider_name, "model": chosen_model, "tokens": total_tokens}
