"""Health + self-inspection routes."""
from __future__ import annotations

import sys
import time
from importlib import metadata

from fastapi import APIRouter

from atlas import __version__
from atlas.api.deps import StateDep

router = APIRouter(tags=["health"])

# Package NAMES only — never values, never env.
_TRACKED_PACKAGES = (
    "fastapi",
    "uvicorn",
    "pydantic",
    "httpx",
    "aiosqlite",
    "websockets",
    "starlette",
    "anyio",
)


def _package_versions() -> dict[str, str]:
    out: dict[str, str] = {}
    for name in _TRACKED_PACKAGES:
        try:
            out[name] = metadata.version(name)
        except metadata.PackageNotFoundError:  # pragma: no cover - optional dep
            continue
    return out


async def _count(state: StateDep, table: str) -> int:
    try:
        row = await state.db.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")
    except Exception:  # pragma: no cover - tables exist post-bootstrap
        return 0
    return row["n"] if row else 0


@router.get("/api/health")
async def health(state: StateDep) -> dict:
    providers = await state.db.fetch_all(
        "SELECT name, status FROM providers ORDER BY name"
    )
    models_count = await _count(state, "models")
    return {
        "status": "ok",
        "version": __version__,
        "providers": [
            {"name": row["name"], "status": row["status"]} for row in providers
        ],
        "models_count": models_count,
    }


@router.get("/api/system/inspect")
async def system_inspect(state: StateDep) -> dict:
    """Self-inspection: versions, provider health, counts. No env values,
    no key material — the response is safe to show anyone."""
    db_path = state.settings.db_path
    try:
        db_size_bytes = db_path.stat().st_size
    except OSError:  # pragma: no cover - db exists post-bootstrap
        db_size_bytes = 0

    provider_rows = await state.db.fetch_all(
        "SELECT name, kind, status, last_check_at FROM providers ORDER BY name"
    )

    registered = []
    lister = getattr(state.providers, "list", None)
    if callable(lister):
        try:
            registered = [
                {
                    "name": getattr(p, "name", "?"),
                    "kind": getattr(getattr(p, "kind", None), "value", "?"),
                }
                for p in lister()
            ]
        except Exception:  # pragma: no cover - registry degradation
            registered = []

    tools_count = 0
    tool_lister = getattr(state.tools, "list_tools", None)
    if callable(tool_lister):
        try:
            tools_count = len(tool_lister())
        except Exception:  # pragma: no cover - registry degradation
            tools_count = 0

    return {
        "status": "ok",
        "uptime_seconds": round(time.time() - state.started_at, 3),
        "python": {
            "version": sys.version.split()[0],
            "implementation": sys.implementation.name,
        },
        "packages": _package_versions(),
        "providers": {
            "registered": registered,
            "health": [
                {
                    "name": row["name"],
                    "kind": row["kind"],
                    "status": row["status"],
                    "last_check_at": row["last_check_at"],
                }
                for row in provider_rows
            ],
        },
        "counts": {
            "models": await _count(state, "models"),
            "tools": tools_count,
            "memories": await _count(state, "memories"),
            "tasks": await _count(state, "tasks"),
            "messages": await _count(state, "messages"),
            "conversations": await _count(state, "conversations"),
            "audit_entries": await _count(state, "audit_log"),
        },
        "database": {"path": str(db_path), "size_bytes": db_size_bytes},
        "secrets_exposed": False,
    }