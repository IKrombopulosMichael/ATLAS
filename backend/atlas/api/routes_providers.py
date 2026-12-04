"""Provider + model registry routes."""
from __future__ import annotations

import inspect
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel

from atlas.api.deps import StateDep, not_found
from atlas.core.db import from_json
from atlas.contracts import RouteRequest, now_iso

router = APIRouter(tags=["providers", "models"])


class ProviderCreate(BaseModel):
    name: str
    kind: Literal["openai_compatible", "anthropic"]
    base_url: str | None = None
    key_env: str | None = None


async def _provider_row(state: StateDep, name: str) -> dict | None:
    return await state.db.fetch_one(
        "SELECT * FROM providers WHERE name = ?", (name,)
    )


def _provider_dict(row: dict) -> dict:
    return {
        "name": row.get("name"),
        "kind": row.get("kind"),
        "base_url": row.get("base_url"),
        "key_env": row.get("key_env"),  # env var NAME only
        "status": row.get("status", "unknown"),
        "detail": row.get("detail", ""),
        "last_check_at": row.get("last_check_at"),
    }


@router.get("/api/providers")
async def providers_list(state: StateDep) -> list[dict]:
    rows = await state.db.fetch_all("SELECT * FROM providers ORDER BY name")
    return [_provider_dict(row) for row in rows]


@router.post("/api/providers", status_code=201)
async def providers_create(body: ProviderCreate, state: StateDep) -> dict:
    """Persist a provider config (env var NAME only — never a key value)."""
    existing = await _provider_row(state, body.name)
    data = {
        "name": body.name,
        "kind": body.kind,
        "base_url": body.base_url,
        "key_env": body.key_env,
        "status": "unknown",
        "detail": "added via API",
        "last_check_at": None,
    }
    if existing is None:
        await state.db.insert("providers", data)
    else:
        await state.db.update("providers", "name", body.name, data)
    loader = getattr(state.providers, "load", None)
    if callable(loader):
        try:
            result = loader()
            if inspect.isawaitable(result):
                await result
        except Exception:  # pragma: no cover - degraded registry
            pass
    row = await _provider_row(state, body.name)
    return _provider_dict(row or data)


@router.post("/api/providers/{name}/check")
async def providers_check(name: str, state: StateDep) -> dict:
    provider = state.providers.get(name) if state.providers else None
    if provider is None:
        raise not_found("provider", name)
    status = await provider.health_check()
    kind = getattr(getattr(provider, "kind", None), "value", "openai_compatible")
    await state.db.update(
        "providers",
        "name",
        name,
        {
            "status": status.status if hasattr(status, "status") else "unknown",
            "detail": status.detail if hasattr(status, "detail") else "",
            "last_check_at": now_iso(),
        },
    )
    return {
        "provider": getattr(status, "provider", name),
        "kind": kind,
        "status": getattr(status, "status", "unknown"),
        "latency_ms": getattr(status, "latency_ms", None),
        "detail": getattr(status, "detail", ""),
        "checked_at": getattr(status, "checked_at", now_iso()),
    }


def _model_dict(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "provider": row.get("provider"),
        "display_name": row.get("display_name"),
        "context_length": row.get("context_length"),
        "modalities": _parse_json(row.get("modalities"), ["text"]),
        "supports_tools": bool(row.get("supports_tools", 0)),
        "supports_vision": bool(row.get("supports_vision", 0)),
        "supports_reasoning": bool(row.get("supports_reasoning", 0)),
        "status": row.get("status", "unknown"),
        "latency_ms_ema": row.get("latency_ms_ema"),
        "failure_count": row.get("failure_count", 0),
        "source": row.get("source", "discovery"),
        "discovered_at": row.get("discovered_at"),
        "extra": _parse_json(row.get("extra"), {}),
    }


def _parse_json(value: Any, default: Any) -> Any:
    return from_json(value, default)


@router.get("/api/models")
async def models_list(
    state: StateDep,
    provider: str | None = None,
    status: str | None = None,
    q: str | None = None,
) -> list[dict]:
    sql = "SELECT * FROM models WHERE 1=1"
    params: list[Any] = []
    if provider:
        sql += " AND provider = ?"
        params.append(provider)
    if status:
        sql += " AND status = ?"
        params.append(status)
    if q:
        sql += " AND (id LIKE ? OR display_name LIKE ?)"
        like = f"%{q}%"
        params.extend([like, like])
    sql += " ORDER BY provider, id"
    rows = await state.db.fetch_all(sql, tuple(params))
    return [_model_dict(row) for row in rows]


@router.post("/api/models/discover")
async def models_discover(state: StateDep) -> dict:
    counts = await state.providers.discover_all()
    counts = counts or {}
    return {"providers": counts, "total": int(sum(counts.values()))}


class RouteExplainRequest(BaseModel):
    task_type: str = "chat"
    complexity: str = "medium"
    needs_tools: bool = True
    needs_vision: bool = False
    needs_reasoning: bool = False
    context_estimate: int = 0
    exclude: list[str] = []
    preferred_provider: str | None = None
    max_latency_ms: int | None = None


@router.post("/api/route/explain")
async def route_explain(body: RouteExplainRequest, state: StateDep) -> dict:
    request = RouteRequest(
        task_type=body.task_type,
        complexity=body.complexity,
        needs_tools=body.needs_tools,
        needs_vision=body.needs_vision,
        needs_reasoning=body.needs_reasoning,
        context_estimate=body.context_estimate,
        exclude=list(body.exclude),
        preferred_provider=body.preferred_provider,
        max_latency_ms=body.max_latency_ms,
    )
    decision = await state.router.route(request)
    return {
        "model": decision.model,
        "provider": decision.provider,
        "reason": decision.reason,
        "policy": getattr(decision, "policy", "default"),
        "alternatives": list(getattr(decision, "alternatives", [])),
        "why": (
            f"policy={getattr(decision, 'policy', 'default')} "
            f"task_type={body.task_type} complexity={body.complexity}"
        ),
    }


__all__ = ["router"]