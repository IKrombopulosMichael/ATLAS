"""ATLAS configuration — environment-driven, no secrets in code.

Secrets NEVER live in ATLAS source or DB. Providers reference env var NAMES;
this module resolves them at runtime from os.environ (loaded from .env by
python-dotenv when present).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # python-dotenv optional at import time
    pass

# Repo root = <repo>/backend/atlas/core/config.py -> parents[3]
_REPO_ROOT = Path(__file__).resolve().parents[3]

# Known provider credential env vars (NAMES only).
PROVIDER_KEY_ENV_VARS: dict[str, tuple[str, ...]] = {
    "openrouter": ("OPENROUTER_API_KEY", "OPENAI_API_KEY"),
    "nvidia": ("NVIDIA_API_KEY",),
    "nous": ("NOUS_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "deepseek": ("DEEPSEEK_API_KEY",),
    "xai": ("XAI_API_KEY",),
    "zai": ("GLM_API_KEY", "ZAI_API_KEY"),
    "kimi-coding": ("KIMI_API_KEY",),
    "minimax": ("MINIMAX_API_KEY",),
    "huggingface": ("HF_TOKEN",),
    "ollama": (),
    "openai": ("OPENAI_API_KEY",),
}


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    repo_root: Path = _REPO_ROOT
    data_dir: Path = field(
        default_factory=lambda: Path(env("ATLAS_DATA_DIR", str(_REPO_ROOT / "data")))
    )
    host: str = field(default_factory=lambda: env("ATLAS_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(env("ATLAS_PORT", "8000")))
    log_level: str = field(default_factory=lambda: env("ATLAS_LOG_LEVEL", "INFO"))
    workspace_dir: Path | None = None
    seed_providers: tuple[str, ...] = ("nvidia", "openrouter", "nous", "anthropic")
    history_limit_default: int = 40

    @property
    def db_path(self) -> Path:
        return self.data_dir / "atlas.db"

    @property
    def workspace_root(self) -> Path:
        return self.workspace_dir or (self.data_dir / "workspace")

    def provider_key_env(self, provider: str) -> tuple[str, ...]:
        return PROVIDER_KEY_ENV_VARS.get(provider, ())

    def resolve_provider_key(self, provider: str) -> str | None:
        """Return the API key VALUE for internal use only (never logged/stored)."""
        for name in self.provider_key_env(provider):
            value = os.environ.get(name)
            if value:
                return value
        return None

    @property
    def configured_providers(self) -> list[str]:
        return [
            name
            for name in PROVIDER_KEY_ENV_VARS
            if self.resolve_provider_key(name) is not None
        ]


def get_settings() -> Settings:
    return Settings()