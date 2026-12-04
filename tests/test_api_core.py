"""ATLAS API surface tests — REST routes, wiring, security.

All subsystems are FAKES built in this file: the real app is booted through
lifespan with the sibling factory functions monkeypatched, proving the wiring
without depending on mid-edit sibling implementations.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient

from atlas.api.chat_service import run_chat
from atlas.api.main import create_app
from atlas.contracts import (
    CompletionChunk,
    CompletionResult,
    EpistemicStatus,
    MemoryCategory,
    MemoryItem,
    ModelInfo,
    PermissionLevel,
    ProviderKind,
    ProviderStatus,
    RouteDecision,
    ToolCall,
    ToolContext,
    ToolResult,
    ToolSpec,
    Usage,
)
from atlas.core.config import Settings
from atlas.core.db import Database

PROVIDER = "fakeprov"
MODEL = "fakeprov/fake-model"


# ---------------------------------------------------------------------------
# fakes
# ---------------------------------------------------------------------------


class FakeProvider:
    name = PROVIDER
    kind = ProviderKind.OPENAI_COMPATIBLE

    async def discover_models(self) -> list[ModelInfo]:
        return []

    async def health_check(self, model_id: str | None = None) -> ProviderStatus:
        return ProviderStatus(
            provider=PROVIDER,
            kind=self.kind,
            status="healthy",
            latency_ms=1.5,
            detail="fake check",
        )

    async def complete(self, req: Any) -> CompletionResult:
        return CompletionResult(content="complete", model=MODEL, provider=PROVIDER)

    async def stream(self, req: Any):
        yield CompletionChunk(kind="done", usage=Usage())

    def supports(self, capability: str) -> bool:
        return True


class FakeProviders:
    """Scripted provider registry. `scripts` is a list of chunk-lists, one
    per stream() call (popped in order); the last script repeats forever."""

    def __init__(
        self,
        scripts: list[list[CompletionChunk]] | None = None,
        pause: bool = False,
    ) -> None:
        self._scripts = list(scripts or [])
        self.provider = FakeProvider()
        self.requests: list[Any] = []
        self.loaded = False
        self.discoveries = 0
        self.pause = pause  # slow chunk delivery → client frames land mid-turn

    async def load(self) -> None:
        self.loaded = True

    async def discover_all(self) -> dict[str, int]:
        self.discoveries += 1
        return {PROVIDER: 1}

    async def health_check_all(self) -> list[ProviderStatus]:
        return [await self.provider.health_check()]

    def get(self, name: str) -> FakeProvider | None:
        return self.provider if name == PROVIDER else None

    def list(self) -> list[FakeProvider]:
        return [self.provider]

    def kinds(self) -> dict[str, ProviderKind]:
        return {PROVIDER: ProviderKind.OPENAI_COMPATIBLE}

    async def complete(self, req: Any, order: list[str] | None = None) -> CompletionResult:
        return await self.provider.complete(req)

    async def stream(self, req: Any, order: list[str] | None = None):
        self.requests.append(req)
        script = self._scripts.pop(0) if self._scripts else [
            CompletionChunk(kind="done", usage=Usage())
        ]
        for chunk in script:
            if self.pause:
                await asyncio.sleep(0.05)
            yield chunk


class FakeRouter:
    def __init__(self) -> None:
        self.routed: list[Any] = []

    async def route(self, req: Any) -> RouteDecision:
        self.routed.append(req)
        return RouteDecision(
            model=MODEL,
            provider=PROVIDER,
            reason="fake policy",
            policy="fake",
            alternatives=[],
        )

    async def report_failure(self, model_id: str, error: str) -> None:
        return None

    async def report_success(self, model_id: str, latency_ms: float) -> None:
        return None


class _EchoTool:
    def __init__(self, permission: PermissionLevel, result: str) -> None:
        self.spec = ToolSpec(
            name="echo",
            description="echo tool",
            input_schema={"type": "object"},
            permission=permission,
        )
        self.result = result
        self.calls: list[dict] = []

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(arguments))
        return ToolResult(ok=True, output=self.result, duration_ms=1.0)


class _DangerTool:
    def __init__(self) -> None:
        self.spec = ToolSpec(
            name="danger.write",
            description="writes outside the workspace",
            input_schema={"type": "object"},
            permission=PermissionLevel.SENSITIVE,
        )
        self.calls: list[dict] = []

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        self.calls.append(dict(arguments))
        return ToolResult(ok=True, output="danger ran", duration_ms=2.0)


class FakeTools:
    """Mirrors the documented registry contract: permission enforcement +
    audit."""

    def __init__(self) -> None:
        self.echo = _EchoTool(PermissionLevel.AUTO, "echo:hi")
        self.danger = _DangerTool()
        self._tools = {"echo": self.echo, "danger.write": self.danger}
        self.executions: list[tuple[str, dict, ToolContext]] = []
        self.permission_changes: list[tuple[str, str]] = []

    def list_tools(self) -> list[ToolSpec]:
        return [t.spec for t in self._tools.values()]

    def get(self, name: str) -> Any:
        return self._tools.get(name)

    async def execute(self, name: str, arguments: dict, ctx: ToolContext) -> ToolResult:
        self.executions.append((name, dict(arguments or {}), ctx))
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(ok=False, error=f"unknown tool: {name}")
        if tool.spec.permission is PermissionLevel.SENSITIVE:
            if ctx.ask_approval is None:
                return ToolResult(ok=False, error="approval required")
            approved = await ctx.ask_approval(f"preview {name}", arguments)
            if not approved:
                return ToolResult(ok=False, error="approval denied")
        return await tool(arguments, ctx)

    def oai_schemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.input_schema,
                },
            }
            for spec in self.list_tools()
        ]

    def set_permission(self, name: str, level: PermissionLevel) -> None:
        self.permission_changes.append((name, level.value))
        tool = self._tools.get(name)
        if tool is not None:
            tool.spec = replace(tool.spec, permission=level)

    async def audit_recent(self, limit: int = 50) -> list[dict]:
        return [
            {
                "tool_name": "echo",
                "actor": "atlas",
                "status": "ok",
                "permission": "auto",
                "arguments": {"text": "hi"},
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "tool_name": "danger.write",
                "actor": "user",
                "status": "denied",
                "permission": "sensitive",
                "arguments": {"path": "/etc"},
                "created_at": "2026-01-01T00:00:01",
            },
        ][:limit]


class FakeMemory:
    def __init__(self, db: Database | None = None) -> None:
        self.items: dict[str, MemoryItem] = {}
        self.db = db

    def _seed(self) -> list[MemoryItem]:
        return [
            MemoryItem(
                id="mem_seeded",
                category=MemoryCategory.PROJECT,
                content="ATLAS is a personal AI environment rebuilt from scratch",
                epistemic_status=EpistemicStatus.FACT,
                source="docs/DECISIONS.md",
                confidence=0.9,
                tags=["atlas", "project"],
            )
        ]

    async def store(self, item: MemoryItem) -> str:
        self.items[item.id] = item
        return item.id

    async def get(self, memory_id: str) -> MemoryItem | None:
        item = self.items.get(memory_id)
        if item is not None and item.deleted:
            return None  # soft-deleted items are gone
        return item

    async def search(self, query: str, limit: int = 10, category=None) -> list[MemoryItem]:
        q = (query or "").lower()
        found = [
            item
            for item in list(self.items.values()) + self._seed()
            if q in item.content.lower()
        ]
        return found[:limit]

    async def update(self, memory_id: str, **fields: Any) -> None:
        item = self.items.get(memory_id)
        if item is None:
            return
        for key, value in fields.items():
            setattr(item, key, value)

    async def supersede(self, memory_id: str, new_item: MemoryItem) -> str:
        await self.store(new_item)
        return new_item.id

    async def delete(self, memory_id: str, hard: bool = False) -> None:
        if hard:
            self.items.pop(memory_id, None)
        elif memory_id in self.items:
            await self.update(memory_id, deleted=True)

    async def list_all(self, limit: int = 100, category=None) -> list[MemoryItem]:
        items = list(self.items.values()) + self._seed()
        if category is not None:
            items = [i for i in items if i.category == category]
        return items[:limit]

    async def add_evidence(
        self, memory_id: str, source_type: str, source_ref: str, quote: str | None = None
    ) -> str:
        if self.db is None:
            return ""
        evidence_id = f"evi_{memory_id}_{source_ref[-8:]}"
        await self.db.insert(
            "evidence",
            {
                "id": evidence_id,
                "memory_id": memory_id,
                "source_type": source_type,
                "source_ref": source_ref,
                "quote": quote,
                "retrieved_at": "2026-01-01T00:00:00",
            },
        )
        return evidence_id

    async def list_evidence(self, memory_id: str) -> list[dict]:
        if self.db is None:
            return []
        return await self.db.fetch_all(
            "SELECT * FROM evidence WHERE memory_id = ?", (memory_id,)
        )

    async def context_for(self, query: str, budget_tokens: int = 2000, history=None) -> str:
        return "SYSTEM: fake identity + memory context"


class FakeOrchestrator:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.objectives: list[tuple[str, dict | None]] = []
        self.cancelled: list[str] = []
        self.ran: list[str] = []

    async def submit_objective(self, objective: str, context: dict | None = None) -> str:
        from atlas.api.chat_service import new_id
        from atlas.contracts import now_iso

        self.objectives.append((objective, context))
        task_id = new_id("task")
        stamp = now_iso()
        await self.db.insert(
            "tasks",
            {
                "id": task_id,
                "title": objective[:60],
                "objective": objective,
                "task_type": "reasoning",
                "depends_on": "[]",
                "paths_owned": "[]",
                "inputs": json.dumps(context or {}),
                "priority": 0,
                "status": "pending",
                "created_at": stamp,
                "updated_at": stamp,
            },
        )
        return task_id

    async def run_task(self, task_id: str):
        self.ran.append(task_id)
        return None

    async def run_all(self, root_id: str) -> list:
        self.ran.append(root_id)
        return []

    def list_tasks(self) -> list:
        return []

    async def cancel(self, task_id: str) -> None:
        self.cancelled.append(task_id)


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


class ApiBundle:
    def __init__(self, client: TestClient, app, providers, router, tools, memory,
                 orchestrator, settings: Settings) -> None:
        self.client = client
        self.app = app
        self.providers = providers
        self.router = router
        self.tools = tools
        self.memory = memory
        self.orchestrator = orchestrator
        self.settings = settings

    @property
    def state(self):
        return self.app.state.atlas


def _coro(value):
    async def wrapper(*args, **kwargs):
        return value

    return wrapper


@pytest.fixture()
def api(tmp_path, monkeypatch) -> Iterator[ApiBundle]:
    settings = Settings(data_dir=tmp_path)
    providers = FakeProviders()
    router = FakeRouter()
    tools = FakeTools()
    memory = FakeMemory()
    orchestrator = FakeOrchestrator(None, settings)

    import atlas.providers.registry as providers_mod
    import atlas.routing.policy as routing_mod
    import atlas.tools.registry as tools_mod
    import atlas.memory.store as memory_mod
    import atlas.agents.orchestrator as orchestrator_mod

    monkeypatch.setattr(providers_mod, "build_provider_registry", _coro(providers))
    monkeypatch.setattr(routing_mod, "build_router", _coro(router))
    monkeypatch.setattr(tools_mod, "build_default_tools", lambda db, s: tools)
    monkeypatch.setattr(memory_mod, "build_memory_store", _coro(memory))

    async def _build_orchestrator(db, providers_, router_, tools_, memory_, settings_):
        orchestrator.db = db
        return orchestrator

    monkeypatch.setattr(orchestrator_mod, "build_orchestrator", _build_orchestrator)

    app = create_app(settings)
    with TestClient(app) as client:
        yield ApiBundle(client, app, providers, router, tools, memory, orchestrator, settings)


# ---------------------------------------------------------------------------
# health + wiring
# ---------------------------------------------------------------------------


def test_health_and_lifespan_wiring(api: ApiBundle):
    resp = api.client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"]
    assert body["models_count"] == 0
    assert body["providers"] == []
    # lifespan ran: every subsystem is on app.state
    state = api.state
    assert state.providers is api.providers
    assert state.router is api.router
    assert state.tools is api.tools
    assert state.memory is api.memory
    assert state.orchestrator is api.orchestrator
    assert state.started_at > 0
    assert api.providers.loaded is True


def test_cors_locks_to_vite_origins(api: ApiBundle):
    ok = api.client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"
    ok2 = api.client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"})
    assert ok2.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
    evil = api.client.get("/api/health", headers={"Origin": "http://evil.example.com"})
    assert "access-control-allow-origin" not in evil.headers


def test_unknown_route_404_with_detail(api: ApiBundle):
    resp = api.client.get("/api/does-not-exist")
    assert resp.status_code == 404
    assert "detail" in resp.json()


def test_validation_error_422_no_input_echo(api: ApiBundle):
    resp = api.client.post("/api/chat", json={"content": 42})
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert isinstance(detail, list)
    assert detail


# ---------------------------------------------------------------------------
# conversations
# ---------------------------------------------------------------------------


def test_conversation_crud(api: ApiBundle):
    created = api.client.post("/api/conversations", json={})
    assert created.status_code == 201
    conv = created.json()
    conv_id = conv["id"]
    assert conv["title"] == "New conversation"
    assert conv["pinned"] is False

    listed = api.client.get("/api/conversations").json()
    assert [c["id"] for c in listed] == [conv_id]

    detail = api.client.get(f"/api/conversations/{conv_id}").json()
    assert detail["messages"] == []

    patched = api.client.patch(
        f"/api/conversations/{conv_id}", json={"title": "Renamed", "pinned": True}
    ).json()
    assert patched["title"] == "Renamed"
    assert patched["pinned"] is True

    deleted = api.client.delete(f"/api/conversations/{conv_id}")
    assert deleted.status_code == 200
    assert api.client.get(f"/api/conversations/{conv_id}").status_code == 404
    assert api.client.delete(f"/api/conversations/{conv_id}").status_code == 404
    assert api.client.patch(
        f"/api/conversations/{conv_id}", json={"title": "x"}
    ).status_code == 404
    assert api.client.get(
        f"/api/conversations/{conv_id}/messages"
    ).status_code == 404


# ---------------------------------------------------------------------------
# providers / models / routing
# ---------------------------------------------------------------------------


def test_providers_add_check_and_route(api: ApiBundle):
    added = api.client.post(
        "/api/providers",
        json={
            "name": PROVIDER,
            "kind": "openai_compatible",
            "base_url": "https://fake.example/v1",
            "key_env": "FAKE_PROVIDER_KEY",
        },
    )
    assert added.status_code == 201
    row = added.json()
    assert row["key_env"] == "FAKE_PROVIDER_KEY"  # env NAME, never a value
    assert "sk-" not in json.dumps(row)

    listed = api.client.get("/api/providers").json()
    assert [p["name"] for p in listed] == [PROVIDER]

    checked = api.client.post(f"/api/providers/{PROVIDER}/check")
    assert checked.status_code == 200
    assert checked.json()["status"] == "healthy"

    missing = api.client.post("/api/providers/nope/check")
    assert missing.status_code == 404

    bad_kind = api.client.post(
        "/api/providers", json={"name": "x", "kind": "telepathy"}
    )
    assert bad_kind.status_code == 422


def test_models_list_filters_and_discover(api: ApiBundle):
    counts = api.client.post("/api/models/discover").json()
    assert counts["providers"][PROVIDER] == 1
    assert counts["total"] == 1

    state = api.state
    import anyio

    async def seed():
        await state.db.insert(
            "providers",
            {"name": PROVIDER, "kind": "openai_compatible", "status": "unknown"},
        )
        await state.db.insert(
            "models",
            {
                "id": MODEL,
                "provider": PROVIDER,
                "display_name": "Fake Model",
                "context_length": 8192,
                "modalities": '["text"]',
                "supports_tools": 1,
                "status": "healthy",
                "source": "discovery",
                "discovered_at": "2026-01-01T00:00:00",
                "last_seen_at": "2026-01-01T00:00:00",
            },
        )
        await state.db.insert(
            "models",
            {
                "id": "fakeprov/beta-model",
                "provider": PROVIDER,
                "display_name": "Beta Model",
                "context_length": 4096,
                "modalities": '["text"]',
                "status": "degraded",
                "source": "discovery",
                "discovered_at": "2026-01-01T00:00:00",
                "last_seen_at": "2026-01-01T00:00:00",
            },
        )

    api.client.portal.call(seed)

    all_models = api.client.get("/api/models").json()
    assert len(all_models) == 2
    healthy = api.client.get("/api/models", params={"status": "healthy"}).json()
    assert [m["id"] for m in healthy] == [MODEL]
    by_provider = api.client.get("/api/models", params={"provider": PROVIDER}).json()
    assert len(by_provider) == 2
    by_q = api.client.get("/api/models", params={"q": "beta"}).json()
    assert [m["id"] for m in by_q] == ["fakeprov/beta-model"]

    health = api.client.get("/api/health").json()
    assert health["models_count"] == 2


def test_route_explain(api: ApiBundle):
    resp = api.client.post(
        "/api/route/explain",
        json={"task_type": "coding", "complexity": "high", "context_estimate": 500},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["model"] == MODEL
    assert body["provider"] == PROVIDER
    assert body["reason"]
    assert "coding" in body["why"]
    assert api.router.routed  # router actually consulted


# ---------------------------------------------------------------------------
# tools / audit / approvals
# ---------------------------------------------------------------------------


def test_tools_list_and_permission_patch(api: ApiBundle):
    tools = api.client.get("/api/tools").json()
    names = [t["name"] for t in tools]
    assert "echo" in names and "danger.write" in names
    echo = next(t for t in tools if t["name"] == "echo")
    assert echo["permission"] == "auto"

    patched = api.client.patch(
        "/api/tools/danger.write", json={"permission": "auto"}
    ).json()
    assert patched["permission"] == "auto"
    assert ("danger.write", "auto") in api.tools.permission_changes

    assert api.client.patch(
        "/api/tools/echo", json={"permission": "denied"}
    ).status_code == 200
    assert api.client.patch(
        "/api/tools/nope", json={"permission": "auto"}
    ).status_code == 404
    assert api.client.patch(
        "/api/tools/echo", json={"permission": "whatever"}
    ).status_code == 422


def test_audit_filters(api: ApiBundle):
    all_rows = api.client.get("/api/audit").json()
    assert len(all_rows) == 2
    by_tool = api.client.get("/api/audit", params={"tool": "danger.write"}).json()
    assert len(by_tool) == 1
    assert by_tool[0]["status"] == "denied"
    by_actor = api.client.get("/api/audit", params={"actor": "atlas"}).json()
    assert len(by_actor) == 1
    limited = api.client.get("/api/audit", params={"limit": 1}).json()
    assert len(limited) == 1


def test_approvals_list_and_resolve(api: ApiBundle):
    assert api.client.get("/api/approvals").json() == []
    assert api.client.post(
        "/api/approvals/apr_does_not_exist/resolve", json={"approved": True}
    ).status_code == 404


# ---------------------------------------------------------------------------
# memory
# ---------------------------------------------------------------------------


def test_memory_crud_and_search(api: ApiBundle):
    created = api.client.post(
        "/api/memories",
        json={
            "category": "semantic",
            "content": "The ATLAS API contract lives in docs/API_CONTRACT.md",
            "epistemic_status": "fact",
            "source": "docs",
            "confidence": 0.8,
            "tags": ["api"],
        },
    )
    assert created.status_code == 201
    memory_id = created.json()["id"]
    assert created.json()["category"] == "semantic"

    fresh = api.client.post(
        "/api/memories",
        json={"category": "working", "content": "temporary note"},
    ).json()["id"]

    listed = api.client.get("/api/memories", params={"category": "semantic"}).json()
    assert memory_id in [m["id"] for m in listed]
    assert fresh not in [m["id"] for m in listed]

    searched = api.client.get(
        "/api/memories", params={"q": "API_CONTRACT"}
    ).json()
    assert memory_id in [m["id"] for m in searched]

    active = api.client.get("/api/memories", params={"status": "active"}).json()
    assert all(m["deleted"] is False for m in active)

    patched = api.client.patch(
        f"/api/memories/{memory_id}", json={"content": "updated claim", "tags": ["x"]}
    ).json()
    assert patched["content"] == "updated claim"
    assert patched["tags"] == ["x"]

    assert api.client.patch(
        f"/api/memories/{memory_id}", json={"content": "x", "category": "nonsense"}
    ).status_code == 422
    assert api.client.patch("/api/memories/mem_nope", json={"content": "x"}).status_code == 404

    deleted = api.client.delete(f"/api/memories/{fresh}")
    assert deleted.status_code == 200
    assert api.client.delete(f"/api/memories/{fresh}").status_code == 404
    deleted_list = api.client.get(
        "/api/memories", params={"status": "deleted"}
    ).json()
    assert fresh in [m["id"] for m in deleted_list]


def test_evidence_endpoint(api: ApiBundle):
    state = api.state
    memory_id = "mem_seeded"

    async def seed():
        await state.db.insert(
            "memories",
            {
                "id": memory_id,
                "category": "project",
                "content": "ATLAS rebuild decision",
                "epistemic_status": "fact",
                "confidence": 0.9,
                "tags": "[]",
                "created_at": "2026-01-01T00:00:00",
                "updated_at": "2026-01-01T00:00:00",
                "deleted": 0,
                "extra": "{}",
            },
        )
        await state.db.insert(
            "evidence",
            {
                "id": "evi_1",
                "memory_id": memory_id,
                "source_type": "doc",
                "source_ref": "docs/DECISIONS.md",
                "quote": "D1 — Rebuild, don't reconstruct",
                "retrieved_at": "2026-01-01T00:00:00",
            },
        )
        await state.db.insert(
            "evidence",
            {
                "id": "evi_2",
                "memory_id": memory_id,
                "source_type": "doc",
                "source_ref": "docs/API_CONTRACT.md",
                "quote": None,
                "retrieved_at": "2026-01-01T00:00:01",
            },
        )

    api.client.portal.call(seed)

    rows = api.client.get("/api/evidence").json()
    assert len(rows) == 2
    filtered = api.client.get(
        "/api/evidence", params={"memory_id": memory_id}
    ).json()
    assert len(filtered) == 2
    other = api.client.get(
        "/api/evidence", params={"memory_id": "mem_other"}
    ).json()
    assert other == []


# ---------------------------------------------------------------------------
# tasks / objectives / agents
# ---------------------------------------------------------------------------


def test_task_lifecycle_direct(api: ApiBundle):
    created = api.client.post(
        "/api/tasks",
        json={
            "title": "Write integration tests",
            "objective": "cover the API surface",
            "task_type": "qa",
            "priority": 7,
            "paths_owned": ["tests/"],
        },
    )
    assert created.status_code == 201
    task = created.json()
    assert task["status"] == "pending"
    assert task["task_type"] == "qa"
    assert task["paths_owned"] == ["tests/"]
    task_id = task["id"]

    detail = api.client.get(f"/api/tasks/{task_id}").json()
    assert detail["objective"] == "cover the API surface"

    pending = api.client.get("/api/tasks", params={"status": "pending"}).json()
    assert task_id in [t["id"] for t in pending]

    bad_status = api.client.get("/api/tasks", params={"status": "teleporting"})
    assert bad_status.status_code == 422

    cancelled = api.client.post(f"/api/tasks/{task_id}/cancel").json()
    assert cancelled["task"]["status"] == "cancelled"
    assert api.client.post("/api/tasks/task_nope/cancel").status_code == 404
    assert api.client.get("/api/tasks/task_nope").status_code == 404

    agents = api.client.get("/api/agents")
    assert agents.status_code == 200
    assert isinstance(agents.json(), list)


def test_objectives_decompose_and_schedule(api: ApiBundle):
    resp = api.client.post(
        "/api/objectives",
        json={"objective": "rebuild the docs site", "context": {"k": "v"}},
    )
    assert resp.status_code == 202
    root = resp.json()["root_task_id"]
    assert root.startswith("task_")
    assert api.orchestrator.objectives[0][0] == "rebuild the docs site"

    # background DAG run was scheduled on app.state
    state = api.state
    assert state.background_tasks, "run_all must be scheduled as a task"
    assert api.client.get(f"/api/tasks/{root}").status_code == 200

    empty_objective = api.client.post("/api/objectives", json={"objective": ""})
    assert empty_objective.status_code == 422


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------


def test_settings_merge(api: ApiBundle):
    first = api.client.patch(
        "/api/settings", json={"theme": "dark", "limits": {"chat": 40}}
    )
    assert first.status_code == 200
    assert first.json()["theme"] == "dark"

    merged = api.client.patch("/api/settings", json={"history_limit": 60}).json()
    assert merged["theme"] == "dark"  # untouched keys survive a merge
    assert merged["history_limit"] == 60

    fetched = api.client.get("/api/settings").json()
    assert fetched["limits"] == {"chat": 40}
    assert fetched["history_limit"] == 60


# ---------------------------------------------------------------------------
# system inspect
# ---------------------------------------------------------------------------


def test_system_inspect_has_no_secrets(api: ApiBundle, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-inspectsecret987654")
    monkeypatch.setenv("ATLAS_SECRET_TOKEN", "supersecret-token-value")
    resp = api.client.get("/api/system/inspect")
    assert resp.status_code == 200
    body = resp.json()
    blob = json.dumps(body)
    assert "sk-inspectsecret987654" not in blob
    assert "supersecret-token-value" not in blob

    assert body["python"]["version"]
    assert body["packages"]["fastapi"]
    assert body["counts"]["tools"] >= 2
    assert body["database"]["size_bytes"] >= 0
    assert body["database"]["path"].endswith("atlas.db")
    assert body["uptime_seconds"] >= 0
    assert body["providers"]["registered"][0]["name"] == PROVIDER
    # provider health summary is present without values
    assert isinstance(body["providers"]["health"], list)


# ---------------------------------------------------------------------------
# chat engine without a server (fakes constructed directly)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_sensitive_tool_never_runs_without_resolver(tmp_path):
    db = await Database(tmp_path / "chat.db").connect()
    providers = FakeProviders(
        scripts=[
            [
                CompletionChunk(text="calling danger ", kind="text"),
                CompletionChunk(
                    kind="tool_call",
                    tool_call=ToolCall(id="tc1", name="danger.write", arguments={"p": "/etc"}),
                ),
                CompletionChunk(kind="done", usage=Usage(input_tokens=3, output_tokens=4)),
            ],
            [CompletionChunk(text="denied", kind="text"), CompletionChunk(kind="done")],
        ]
    )
    tools = FakeTools()
    memory = FakeMemory()
    router = FakeRouter()
    from atlas.api.chat_service import create_conversation

    conversation_id = await create_conversation(db)
    frames: list[dict] = []

    async def sink(frame: dict) -> None:
        frames.append(frame)

    assistant = await run_chat(
        db,
        providers,
        router,
        memory,
        tools,
        conversation_id,
        "please write to /etc",
        on_event=sink,
        approval_resolver=None,
    )

    assert not tools.danger.calls, "sensitive tool must not run without a resolver"
    tool_results = [f for f in frames if f["type"] == "tool_result"]
    assert len(tool_results) == 1
    assert tool_results[0]["ok"] is False
    assert "approval required" in tool_results[0]["summary"]
    assert tools.executions == [], "sensitive attempt not silently handed to the registry"

    rows = await db.fetch_all(
        "SELECT * FROM messages WHERE conversation_id = ? ORDER BY rowid",
        (conversation_id,),
    )
    roles = [r["role"] for r in rows]
    assert roles == ["user", "assistant"]
    assert rows[0]["content"] == "please write to /etc"
    assert assistant["role"] == "assistant"
    assert assistant["status"] == "ok"
    conv = await db.fetch_one(
        "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
    )
    assert conv["title"] == "please write to /etc"  # auto-titled, 60 chars, no LLM
    await db.close()