"""Memory + evidence routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from atlas.api.chat_service import new_id
from atlas.api.deps import StateDep, not_found
from atlas.core.logging import get_logger
from atlas.contracts import (
    EpistemicStatus,
    MemoryCategory,
    MemoryItem,
    now_iso,
)

log = get_logger("api.routes_memory")

router = APIRouter(tags=["memory"])


class MemoryCreate(BaseModel):
    category: str = "semantic"
    content: str = Field(min_length=1)
    epistemic_status: str = "unknown"
    source: str | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    tags: list[str] = Field(default_factory=list)
    extra: dict = Field(default_factory=dict)


class MemoryPatch(BaseModel):
    content: str | None = None
    category: str | None = None
    epistemic_status: str | None = None
    source: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    tags: list[str] | None = None
    extra: dict | None = None


def _category_or_none(value: str | None) -> MemoryCategory | None:
    if value is None:
        return None
    try:
        return MemoryCategory(value)
    except ValueError:
        return None


def _enum_value(value: Any) -> Any:
    return getattr(value, "value", value)


def _item_dict(item: Any) -> dict:
    return {
        "id": getattr(item, "id", None),
        "category": _enum_value(getattr(item, "category", None)),
        "content": getattr(item, "content", ""),
        "epistemic_status": _enum_value(
            getattr(item, "epistemic_status", None)
        ),
        "source": getattr(item, "source", None),
        "confidence": getattr(item, "confidence", 0.5),
        "tags": list(getattr(item, "tags", []) or []),
        "created_at": getattr(item, "created_at", None),
        "updated_at": getattr(item, "updated_at", None),
        "superseded_by": getattr(item, "superseded_by", None),
        "deleted": bool(getattr(item, "deleted", False)),
        "extra": getattr(item, "extra", {}) or {},
    }


async def _list_items(state: StateDep, limit: int, category: MemoryCategory | None) -> list[Any]:
    store = state.memory
    try:
        items = await store.list_all(limit=limit, category=category)
    except TypeError:  # tolerate stores with a narrower signature
        items = await store.list_all(limit=limit)
    except Exception as exc:  # pragma: no cover - degraded store
        log.warning("memory.list_all failed: %s", exc)
        items = []
    return list(items or [])


@router.get("/api/memories")
async def memories_list(
    state: StateDep,
    category: str | None = None,
    status: str | None = None,
    q: str | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
) -> list[dict]:
    cat = _category_or_none(category)
    items = await _list_items(state, limit, cat)

    if q:
        # retrieval path: FTS/search first, then filter consistently
        searched = await state.memory.search(q, limit=limit)
        by_id = {getattr(i, "id", None): i for i in items}
        for item in searched or []:
            by_id.setdefault(getattr(item, "id", None), item)
        items = list(by_id.values())

    out: list[dict] = []
    for item in items:
        if cat is not None and _enum_value(getattr(item, "category", None)) != cat.value:
            continue
        deleted = bool(getattr(item, "deleted", False))
        if status == "deleted" and not deleted:
            continue
        if status in (None, "active") and deleted:
            continue
        if status not in (None, "active", "deleted"):
            if _enum_value(getattr(item, "epistemic_status", None)) != status:
                continue
        out.append(_item_dict(item))
    out.sort(key=lambda d: str(d.get("created_at") or ""), reverse=True)
    return out[:limit]


@router.post("/api/memories", status_code=201)
async def memories_create(body: MemoryCreate, state: StateDep) -> dict:
    item = MemoryItem(
        id=new_id("mem"),
        category=_category_or_none(body.category) or MemoryCategory.SEMANTIC,
        content=body.content,
        epistemic_status=_status_or_default(body.epistemic_status),
        source=body.source,
        confidence=body.confidence,
        tags=list(body.tags),
        extra=dict(body.extra),
    )
    await state.memory.store(item)
    return _item_dict(item)


@router.patch("/api/memories/{memory_id}")
async def memories_patch(
    memory_id: str, body: MemoryPatch, state: StateDep
) -> dict:
    item = await state.memory.get(memory_id)
    if item is None:
        raise not_found("memory", memory_id)
    fields: dict[str, Any] = {}
    if body.content is not None:
        fields["content"] = body.content
    if body.category is not None:
        cat = _category_or_none(body.category)
        if cat is None:
            raise HTTPException(
                status_code=422, detail=f"unknown category: {body.category}"
            )
        fields["category"] = cat
    if body.epistemic_status is not None:
        fields["epistemic_status"] = _status_or_default(body.epistemic_status)
    if body.source is not None:
        fields["source"] = body.source
    if body.confidence is not None:
        fields["confidence"] = body.confidence
    if body.tags is not None:
        fields["tags"] = list(body.tags)
    if body.extra is not None:
        fields["extra"] = dict(body.extra)
    if fields:
        fields["updated_at"] = now_iso()
        await state.memory.update(memory_id, **fields)
    item = await state.memory.get(memory_id)
    if item is None:
        raise not_found("memory", memory_id)
    return _item_dict(item)


@router.delete("/api/memories/{memory_id}")
async def memories_delete(memory_id: str, state: StateDep) -> dict:
    item = await state.memory.get(memory_id)
    if item is None:
        raise not_found("memory", memory_id)
    await state.memory.delete(memory_id)
    return {"status": "deleted", "id": memory_id}


@router.get("/api/evidence")
async def evidence_list(
    state: StateDep, memory_id: str | None = None
) -> list[dict]:
    sql = "SELECT * FROM evidence"
    params: tuple = ()
    if memory_id:
        sql += " WHERE memory_id = ?"
        params = (memory_id,)
    sql += " ORDER BY retrieved_at DESC, id DESC"
    rows = await state.db.fetch_all(sql, params)
    return [
        {
            "id": row.get("id"),
            "memory_id": row.get("memory_id"),
            "source_type": row.get("source_type"),
            "source_ref": row.get("source_ref"),
            "quote": row.get("quote"),
            "retrieved_at": row.get("retrieved_at"),
        }
        for row in rows
    ]


def _status_or_default(value: str | None) -> EpistemicStatus:
    if value is None:
        return EpistemicStatus.UNKNOWN
    try:
        return EpistemicStatus(value)
    except ValueError:
        return EpistemicStatus.UNKNOWN


__all__ = ["router"]