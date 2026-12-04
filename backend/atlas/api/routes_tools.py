"""Tool registry, audit log and approval routes."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from atlas.api.deps import StateDep, not_found
from atlas.contracts import PermissionLevel

router = APIRouter(tags=["tools", "audit", "approvals"])


class ToolPermissionPatch(BaseModel):
    permission: Literal["auto", "workspace", "sensitive", "denied"]


class ApprovalResolve(BaseModel):
    approved: bool


def _tool_dict(spec: Any) -> dict:
    permission = getattr(spec, "permission", None)
    return {
        "name": getattr(spec, "name", "?"),
        "description": getattr(spec, "description", ""),
        "permission": getattr(permission, "value", permission),
        "input_schema": getattr(spec, "input_schema", {}) or {},
        "output_schema": getattr(spec, "output_schema", None),
        "timeout_seconds": getattr(spec, "timeout_seconds", 60.0),
    }


@router.get("/api/tools")
async def tools_list(state: StateDep) -> list[dict]:
    specs = state.tools.list_tools() if state.tools else []
    return [_tool_dict(spec) for spec in specs or []]


@router.patch("/api/tools/{name}")
async def tools_set_permission(
    name: str, body: ToolPermissionPatch, state: StateDep
) -> dict:
    level = PermissionLevel(body.permission)
    names = {
        getattr(spec, "name", None) for spec in (state.tools.list_tools() or [])
    }
    if name not in names:
        raise not_found("tool", name)
    state.tools.set_permission(name, level)
    specs = state.tools.list_tools() or []
    for spec in specs:
        if getattr(spec, "name", None) == name:
            return _tool_dict(spec)
    raise not_found("tool", name)


@router.get("/api/audit")
async def audit_list(
    state: StateDep,
    limit: int = Query(default=50, ge=1, le=500),
    tool: str | None = None,
    actor: str | None = None,
) -> list[dict]:
    rows = await state.tools.audit_recent(limit=limit) if state.tools else []
    rows = list(rows or [])
    out: list[dict] = []
    for row in rows:
        if tool is not None and row.get("tool_name") != tool:
            continue
        if actor is not None and row.get("actor") != actor:
            continue
        out.append(row)
    return out


@router.get("/api/approvals")
async def approvals_list(state: StateDep) -> list[dict]:
    return state.approvals.pending()


@router.post("/api/approvals/{approval_id}/resolve")
async def approvals_resolve(
    approval_id: str, body: ApprovalResolve, state: StateDep
) -> dict:
    resolved = state.approvals.resolve(approval_id, body.approved)
    if not resolved:
        raise not_found("approval", approval_id)
    return {
        "status": "resolved",
        "approval_id": approval_id,
        "approved": body.approved,
    }


__all__ = ["router"]