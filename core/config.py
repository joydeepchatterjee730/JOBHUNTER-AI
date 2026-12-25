from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None  # type: ignore[assignment]


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def ensure_directories(root: Path | None = None) -> None:
    base = root or PROJECT_ROOT
    dirs = [
        base / "config",
        base / "docs",
        base / "profile",
        base / "database" / "migrations",
        base / "database" / "backups",
        base / "database" / "vault",
        base / "tracker",
        base / "output" / "tailored_resumes",
        base / "output" / "cover_letters",
        base / "output" / "confirmations",
        base / "output" / "reports",
        base / "output" / "clever_queue",
        base / "logs",
    ]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def save_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True)


@dataclass
class AppConfig:
    root: Path = PROJECT_ROOT
    job_roles: dict[str, Any] = field(default_factory=dict)
    preferences: dict[str, Any] = field(default_factory=dict)
    sources: dict[str, Any] = field(default_factory=dict)
    model_config: dict[str, Any] = field(default_factory=dict)
    application_policy: dict[str, Any] = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.root / "database" / "jobs.db"

    @property
    def tracker_path(self) -> Path:
        return self.root / "tracker" / "Job_Application_Tracker.xlsx"

    @property
    def profile_path(self) -> Path:
        return self.root / "profile" / "master_profile.json"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def tailored_resumes_dir(self) -> Path:
        return self.root / "output" / "tailored_resumes"

    @property
    def cover_letters_dir(self) -> Path:
        return self.root / "output" / "cover_letters"

    @property
    def confirmations_dir(self) -> Path:
        return self.root / "output" / "confirmations"

    @property
    def clever_queue_dir(self) -> Path:
        return self.root / "output" / "clever_queue"

    @property
    def reports_dir(self) -> Path:
        return self.root / "output" / "reports"

    @property
    def vault_path(self) -> Path:
        rel = os.environ.get("SIWC_TOKEN_VAULT_PATH", "database/vault/siwc_tokens.enc")
        p = Path(rel)
        return p if p.is_absolute() else self.root / p


def load_config(root: Path | None = None) -> AppConfig:
    base = Path(root) if root else PROJECT_ROOT
    if load_dotenv is not None:
        env_file = base / ".env"
        if env_file.exists():
            load_dotenv(env_file, override=False)
    cfg_dir = base / "config"
    return AppConfig(
        root=base,
        job_roles=load_yaml(cfg_dir / "job_roles.yaml"),
        preferences=load_yaml(cfg_dir / "preferences.yaml"),
        sources=load_yaml(cfg_dir / "sources.yaml"),
        model_config=load_yaml(cfg_dir / "model_config.yaml"),
        application_policy=load_yaml(cfg_dir / "application_policy.yaml"),
    )
