from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class LLMProvider(ABC):
    provider_name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """Return True when authenticated credentials are present."""

    @abstractmethod
    def status(self) -> dict[str, Any]:
        """Return honest auth/model/billing status."""

    @abstractmethod
    def list_models(self) -> list[str]:
        """Discover available models from the authorized provider."""

    @abstractmethod
    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        model: str | None = None,
        temperature: float = 0.2,
    ) -> tuple[str, dict[str, Any]]:
        """Generate text and return (text, usage_metadata)."""
