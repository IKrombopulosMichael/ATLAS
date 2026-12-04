"""Task + objective + agent routes."""
from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from atlas.api.chat_service import new_id
from atlas.api.deps import StateDep, not_found
from atlas.core.db import to_json
from atlas.core.logging import get_logger
from atlas.contracts import TaskStatus, TaskType, now_iso

log = get_logger("api.routes_agents")

router = APIRouter(tags=["agents", "tasks"])

TaskStatusFilter = Literal[
    "pending", "running", "blocked", "done", "failed", "cancelled"
]


class TaskCreate(BaseModel):
    title: str = Field(min_length=1)
    objective: str = ""
    task_type: str = "reasoning"
    depends_on: list[str] = Field(default_factory=list)
    paths_owned: list[str] = Field(default_factory=list)
    inputs: dict = Field(default_factory=dict)
    assigned_model: str | None = None
    priority: int = 0


class ObjectiveCreate(BaseModel):
    objective: str = Field(min_length=1)
    context: dict | None = None


def _json(value: Any, default: Any) -> Any:
    from atlas.core.db import from_json

    return from_json(value, default)


def _task_dict(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "title": row.get("title"),
        "objective": row.get("objective", ""),
        "task_type": row.get("task_type", "reasoning"),
        "depends_on": _json(row.get("depends_on"), []),
        "paths_owned": _json(row.get("paths_owned"), []),
        "inputs": _json(row.get("inputs"), {}),
        "assigned_model": row.get("assigned_model"),
        "priority": row.get("priority", 0),
        "status": row.get("status", "pending"),
        "result": _json(row.get("result"), None),
        "error": row.get("error"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
    }


async def _task_row(state: StateDep, task_id: str) -> dict | None:
    return await state.db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))


@router.get("/api/tasks")
async def tasks_list(
    state: StateDep, status: TaskStatusFilter | None = None
) -> list[dict]:
    if status:
        rows = await state.db.fetch_all(
            "SELECT * FROM tasks WHERE status = ? "
            "ORDER BY priority DESC, created_at DESC",
            (status,),
        )
    else:
        rows = await state.db.fetch_all(
            "SELECT * FROM tasks ORDER BY priority DESC, created_at DESC"
        )
    return [_task_dict(row) for row in rows]


@router.post("/api/tasks", status_code=201)
async def tasks_create(body: TaskCreate, state: StateDep) -> dict:
    task_id = new_id("task")
    stamp = now_iso()
    try:
        task_type = TaskType(body.task_type).value
    except ValueError:
        task_type = TaskType.REASONING.value
    await state.db.insert(
        "tasks",
        {
            "id": task_id,
            "title": body.title,
            "objective": body.objective or body.title,
            "task_type": task_type,
            "depends_on": to_json(body.depends_on),
            "paths_owned": to_json(body.paths_owned),
            "inputs": to_json(body.inputs),
            "assigned_model": body.assigned_model,
            "priority": body.priority,
            "status": TaskStatus.PENDING.value,
            "created_at": stamp,
            "updated_at": stamp,
        },
    )
    row = await _task_row(state, task_id)
    return _task_dict(row or {})


@router.get("/api/tasks/{task_id}")
async def tasks_detail(task_id: str, state: StateDep) -> dict:
    row = await _task_row(state, task_id)
    if row is None:
        raise not_found("task", task_id)
    return _task_dict(row)


@router.post("/api/tasks/{task_id}/cancel")
async def tasks_cancel(task_id: str, state: StateDep) -> dict:
    row = await _task_row(state, task_id)
    if row is None:
        raise not_found("task", task_id)
    try:
        await state.orchestrator.cancel(task_id)
    except Exception as exc:  # orchestrator may not know this task
        log.warning("orchestrator.cancel failed for %s: %s", task_id, exc)
    row = await _task_row(state, task_id)
    # if the orchestrator left it queued/running, mark it cancelled here
    if row is not None and row.get("status") in (
        TaskStatus.PENDING.value,
        TaskStatus.RUNNING.value,
        TaskStatus.BLOCKED.value,
    ):
        await state.db.update(
            "tasks",
            "id",
            task_id,
            {"status": TaskStatus.CANCELLED.value, "updated_at": now_iso()},
        )
        row = await _task_row(state, task_id)
    return {"status": "cancel requested", "task": _task_dict(row or {})}


@router.post("/api/objectives", status_code=202)
async def objectives_create(body: ObjectiveCreate, state: StateDep) -> dict:
    """Decompose an objective; run the whole DAG in the background."""
    root_task_id = await state.orchestrator.submit_objective(
        body.objective, body.context
    )
    run_all = getattr(state.orchestrator, "run_all", None)
    if callable(run_all):
        task = asyncio.create_task(_run_dag(state, run_all, root_task_id))
        state.background_tasks.append(task)
    return {"root_task_id": root_task_id}


async def _run_dag(state: StateDep, run_all: Any, root_task_id: str) -> None:
    try:
        await run_all(root_task_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.error("DAG run failed (%s): %s", root_task_id, exc)


@router.get("/api/agents")
async def agents_list(state: StateDep) -> list[dict]:
    rows = await state.db.fetch_all("SELECT * FROM agents ORDER BY spawned_at DESC")
    return [
        {
            "id": row.get("id"),
            "agent_type": row.get("agent_type"),
            "model": row.get("model"),
            "status": row.get("status", "idle"),
            "current_task": row.get("current_task"),
            "spawned_at": row.get("spawned_at"),
            "finished_at": row.get("finished_at"),
        }
        for row in rows
    ]


__all__ = ["router"]