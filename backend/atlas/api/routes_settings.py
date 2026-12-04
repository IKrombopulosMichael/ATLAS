"""Settings routes — key/value map persisted in the `settings` table."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from atlas.api.deps import StateDep
from atlas.core.db import from_json, to_json
from atlas.contracts import now_iso

router = APIRouter(tags=["settings"])


async def _load_settings(state: StateDep) -> dict[str, Any]:
    rows = await state.db.fetch_all("SELECT key, value FROM settings ORDER BY key")
    return {row["key"]: from_json(row["value"], None) for row in rows}


async def _merge_settings(state: StateDep, incoming: dict) -> dict[str, Any]:
    for key, value in incoming.items():
        if not isinstance(key, str) or not key:
            continue
        payload = {"value": to_json(value), "updated_at": now_iso()}
        existing = await state.db.fetch_one(
            "SELECT key FROM settings WHERE key = ?", (key,)
        )
        if existing is None:
            await state.db.insert("settings", {"key": key, **payload})
        else:
            await state.db.update("settings", "key", key, payload)
    return await _load_settings(state)


@router.get("/api/settings")
async def settings_get(state: StateDep) -> dict:
    return await _load_settings(state)


@router.patch("/api/settings")
async def settings_patch(body: dict[str, Any], state: StateDep) -> dict:
    """Merge (not replace): keys present overwrite, everything else is kept."""
    merged = await _merge_settings(state, body)
    return merged


__all__ = ["router"]