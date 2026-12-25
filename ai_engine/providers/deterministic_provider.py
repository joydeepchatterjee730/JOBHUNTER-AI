from __future__ import annotations

from typing import Any

from ai_engine.providers.base import LLMProvider


class DeterministicFallbackProvider(LLMProvider):
    """Transparent deterministic fallback used ONLY when no OpenAI credentials are configured.

    Never claims to be an OpenAI model or Clever AI Humanizer.
    """

    provider_name = "deterministic_fallback"

    def is_available(self) -> bool:
        return True

    def status(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "authenticated": False,
            "status": "ACTIVE_OFFLINE_FALLBACK",
            "message": "No OpenAI credentials configured; using deterministic Python templates only.",
            "billing": "Free (local deterministic Python logic).",
        }

    def list_models(self) -> list[str]:
        return ["deterministic-template-v1"]

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        model: str | None = None,
        temperature: float = 0.2,
    ) -> tuple[str, dict[str, Any]]:
        return prompt.strip(), {
            "provider": self.provider_name,
            "model": "deterministic-template-v1",
            "tokens": 0,
        }
