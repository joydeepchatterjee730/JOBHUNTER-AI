from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


_SECRET_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_\-]{16,})"),
    re.compile(r"(gh[pousr]_[A-Za-z0-9]{16,})"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{12,}", re.IGNORECASE),
    re.compile(
        r"((?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|code[_-]?verifier|password|secret|code)\s*[:=]\s*['\"]?)([^\s'\",&]+)",
        re.IGNORECASE,
    ),
]


def redact_secrets(text: str) -> str:
    """Redact API keys, tokens, and credential patterns from logs or error strings."""
    if not text:
        return text
    out = _SECRET_PATTERNS[0].sub("[REDACTED_OPENAI_KEY]", text)
    out = _SECRET_PATTERNS[1].sub("[REDACTED_GITHUB_TOKEN]", out)
    out = _SECRET_PATTERNS[2].sub(r"\1[REDACTED_TOKEN]", out)
    out = _SECRET_PATTERNS[3].sub(r"\1[REDACTED]", out)
    return out


class SecretVault:
    """Fernet-encrypted local JSON vault for OAuth tokens and local credentials."""

    def __init__(self, vault_path: Path, key_env_var: str = "JOBHUNTER_VAULT_KEY") -> None:
        self.vault_path = Path(vault_path)
        self.key_file = self.vault_path.parent / ".vault.key"
        self.key_env_var = key_env_var

    def _get_or_create_key(self) -> bytes:
        env_key = os.environ.get(self.key_env_var, "").strip()
        if env_key:
            return env_key.encode("utf-8")
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        if self.key_file.exists():
            return self.key_file.read_bytes().strip()
        key = Fernet.generate_key()
        self.key_file.write_bytes(key)
        return key

    def save(self, payload: dict[str, Any]) -> None:
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        fernet = Fernet(self._get_or_create_key())
        raw = json.dumps(payload).encode("utf-8")
        encrypted = fernet.encrypt(raw)
        self.vault_path.write_bytes(encrypted)

    def load(self) -> dict[str, Any] | None:
        if not self.vault_path.exists():
            return None
        try:
            fernet = Fernet(self._get_or_create_key())
            decrypted = fernet.decrypt(self.vault_path.read_bytes())
            data = json.loads(decrypted.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except (InvalidToken, ValueError, OSError):
            return None

    def clear(self) -> None:
        if self.vault_path.exists():
            self.vault_path.unlink()
