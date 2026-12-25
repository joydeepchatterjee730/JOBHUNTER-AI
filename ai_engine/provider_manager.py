from __future__ import annotations

from typing import Any

from ai_engine.providers.base import LLMProvider
from ai_engine.providers.deterministic_provider import DeterministicFallbackProvider
from ai_engine.providers.openai_api_provider import OpenAIAPIProvider
from ai_engine.providers.siwc_provider import SIWCProvider
from core.config import AppConfig


class ProviderManager:
    """Selects the highest-priority authorized AI provider without inventing credentials or models."""

    def __init__(self, config: AppConfig) -> None:
        mc = config.model_config or {}
        self.providers: dict[str, LLMProvider] = {
            "siwc": SIWCProvider(config.vault_path, mc.get("siwc", {}), logs_dir=config.logs_dir),
            "openai_api": OpenAIAPIProvider(mc.get("openai_api", {})),
            "deterministic_fallback": DeterministicFallbackProvider(),
        }
        self.priority: list[str] = mc.get("provider_priority", ["siwc", "openai_api", "deterministic_fallback"])

    def get_active_provider(self) -> LLMProvider:
        for name in self.priority:
            provider = self.providers.get(name)
            if provider and provider.is_available():
                return provider
        return self.providers["deterministic_fallback"]

    def get_all_statuses(self) -> dict[str, dict[str, Any]]:
        return {name: p.status() for name, p in self.providers.items()}
