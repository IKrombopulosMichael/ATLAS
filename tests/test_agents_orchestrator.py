"""OrchestratorImpl tests — decomposition, DAG persistence, wave execution
with path-ownership serialization, cancellation, verification routing.

Real Database + real ToolRegistryImpl; providers/router/memory are local fakes.
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest
import pytest_asyncio

from atlas.agents.orchestrator import build_orchestrator
from atlas.contracts import (
    CompletionChunk,
    CompletionRequest,
    CompletionResult,
    PermissionLevel,
    RouteDecision,
    RouteRequest,
    TaskSpec,
    TaskStatus,
    TaskType,
    ToolCall,
    ToolContext,
    ToolResult,
    ToolSpec,
    Usage,
)
from atlas.core.config import Settings
from atlas.core.db import Database, from_json, to_json
from atlas.tools.registry import ToolRegistryImpl

MODEL = "fake/model-a"


# ---------------------------------------------------------------------------
# fakes
# ---------------------------------------------------------------------------

class ResponderProviders:
    """Provider driven by a responder(req) -> CompletionResult.

    The loop tags every request with metadata {"task_id", "round"}; the
    decomposition completion has empty metadata, so the responder can tell
    them apart.
    """

    def __init__(self, responder) -> None:
        self.responder = responder
        self.calls: list = []

    async def complete(self, req):
        # snapshot: the loop mutates req.messages across rounds
        self.calls.append(CompletionRequest(
            messages=list(req.messages), model=req.model, tools=req.tools,
            metadata=dict(req.metadata)))
        result = self.responder(req)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    async def stream(self, req):
        yield CompletionChunk(kind="done", model=req.model)


class StubRouter:
    def __init__(self, model: str = MODEL) -> None:
        self.model = model
        self.requests: list[RouteRequest] = []

    async def route(self, req: RouteRequest) -> RouteDecision:
        self.requests.append(req)
        return RouteDecision(model=self.model, provider="fake", reason="stub")

    async def report_failure(self, model_id: str, error: str) -> None:
        pass

    async def report_success(self, model_id: str, latency_ms: float) -> None:
        pass


class StubMemory:
    async def context_for(self, query: str, budget_tokens: int = 2000,
                          history: list | None = None) -> str:
        return ""


class EchoTool:
    spec = ToolSpec(
        name="echo",
        description="Echo text back.",
        input_schema={"type": "object",
                      "properties": {"text": {"type": "string"}},
                      "required": ["text"]},
        permission=PermissionLevel.AUTO,
        timeout_seconds=5.0,
    )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=True, output={"echo": str(arguments.get("text", ""))})


def tool_call_result(task_id: str, call_id: str) -> CompletionResult:
    return CompletionResult(
        content="",
        tool_calls=[ToolCall(id=call_id, name="echo",
                             arguments={"text": task_id})],
        model=MODEL, provider="fake",
        usage=Usage(input_tokens=1, output_tokens=1, reasoning_tokens=0),
    )


def final_result(task_id: str) -> CompletionResult:
    return CompletionResult(content=f"final:{task_id}", model=MODEL, provider="fake",
                            usage=Usage(input_tokens=1, output_tokens=1, reasoning_tokens=0))


class ConcurrencyTracker:
    """Counts overlapping task executions via a sleeping responder."""

    def __init__(self, sleep: float = 0.1) -> None:
        self.sleep = sleep
        self.active = 0
        self.max_active = 0
        self.rounds: dict[str, int] = {}

    async def run(self, key: str) -> None:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.rounds[key] = self.rounds.get(key, 0) + 1
        try:
            await asyncio.sleep(self.sleep)
        finally:
            self.active -= 1


def plan_response(tasks: list[dict]) -> CompletionResult:
    return CompletionResult(content=json.dumps({"tasks": tasks}),
                            model=MODEL, provider="fake")


# ---------------------------------------------------------------------------
# fixtures + helpers
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def env(tmp_path):
    db = await Database(tmp_path / "atlas.db").connect()
    settings = Settings(data_dir=tmp_path, workspace_dir=tmp_path / "ws")
    tools = ToolRegistryImpl(db, settings)
    tools.register(EchoTool())
    router = StubRouter()
    providers = ResponderProviders(lambda req: final_result("stub"))
    memory = StubMemory()
    orchestrator = await build_orchestrator(db, providers, router, tools,
                                            memory, settings)
    yield {"db": db, "settings": settings, "tools": tools, "router": router,
           "providers": providers, "memory": memory, "orchestrator": orchestrator,
           "ws": tmp_path / "ws"}
    await db.close()


async def make_task(db, title: str, *, task_type: str = "reasoning",
                    depends_on: list[str] | None = None,
                    paths_owned: list[str] | None = None,
                    inputs: dict | None = None,
                    priority: int = 0) -> str:
    task_id = str(uuid.uuid4())
    stamp = "2026-12-03T00:00:00"
    await db.insert("tasks", {
        "id": task_id, "title": title, "objective": f"do {title}",
        "task_type": task_type,
        "depends_on": to_json(depends_on or []),
        "paths_owned": to_json(paths_owned or []),
        "inputs": to_json(inputs or {}),
        "assigned_model": None, "priority": priority,
        "status": TaskStatus.PENDING.value, "result": None, "error": None,
        "created_at": stamp, "updated_at": stamp,
        "started_at": None, "finished_at": None,
    })
    return task_id


async def task_row(db, task_id: str) -> dict:
    return await db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))


# ---------------------------------------------------------------------------
# decomposition
# ---------------------------------------------------------------------------

async def test_submit_objective_parses_and_persists_dag(env):
    plan = [
        {"title": "Spec", "objective": "Write the spec", "task_type": "reasoning",
         "depends_on": [], "paths_owned": ["docs/spec.md"], "complexity": "high"},
        {"title": "Implement", "objective": "Build it", "task_type": "coding",
         "depends_on": [0], "paths_owned": ["src/app.py"], "complexity": "medium"},
        {"title": "Bogus type", "objective": "Weird type", "task_type": "not_a_type",
         "depends_on": [0, 9], "paths_owned": ["src/app.py"]},
        {"title": "Verify", "objective": "Verify it", "task_type": "verification",
         "depends_on": [1], "paths_owned": [], "complexity": "low",
         "inputs": {"implementer_model": "fake/impl"}},
    ]
    env["providers"].responder = lambda req: plan_response(plan)

    root = await env["orchestrator"].submit_objective("Ship the feature")

    rows = await env["db"].fetch_all("SELECT * FROM tasks ORDER BY rowid")
    assert len(rows) == 4
    assert root == rows[0]["id"]                    # FIRST task is the root

    spec, impl, bogus, verify = (task_from(env, r) for r in rows)
    assert spec.title == "Spec" and spec.status == TaskStatus.PENDING
    assert spec.task_type == TaskType.REASONING
    assert spec.paths_owned == ["docs/spec.md"]
    assert spec.inputs["complexity"] == "high"
    assert spec.depends_on == []

    assert impl.depends_on == [spec.id]             # index 0 remapped to an id
    assert impl.task_type == TaskType.CODING

    # invalid task_type REPAIRED to reasoning; out-of-range dep 9 dropped
    assert bogus.task_type == TaskType.REASONING
    assert bogus.depends_on == [spec.id]

    assert verify.task_type == TaskType.VERIFICATION
    assert verify.depends_on == [impl.id]           # index 1 remapped
    assert verify.inputs["complexity"] == "low"
    assert verify.inputs["implementer_model"] == "fake/impl"
    assert all(r["status"] == "pending" for r in rows)

    # decomposition routed as high-complexity reasoning, exactly one completion
    assert len(env["providers"].calls) == 1
    route = env["router"].requests[0]
    assert route.task_type == "reasoning" and route.complexity == "high"
    # strict JSON-only instruction
    assert "ONLY a JSON object" in env["providers"].calls[0].messages[0].content


async def test_submit_objective_drops_entries_and_remaps_deps(env):
    plan = [
        {"title": "Spec", "objective": "Write the spec", "task_type": "reasoning"},
        {"objective": "", "task_type": "coding"},          # dropped: no objective
        {"title": "Impl", "objective": "Build it", "task_type": "coding",
         "depends_on": [0]},                               # index must remap
    ]
    env["providers"].responder = lambda req: plan_response(plan)

    root = await env["orchestrator"].submit_objective("Ship it")

    tasks = [task_from(env, r) for r in
             await env["db"].fetch_all("SELECT * FROM tasks ORDER BY rowid")]
    assert len(tasks) == 2
    assert tasks[0].id == root
    assert tasks[1].depends_on == [tasks[0].id]           # remapped after the drop
    assert tasks[1].objective == "Build it"


async def test_submit_objective_tolerates_prose_and_code_fence(env):
    payload = plan_response([
        {"title": "Only", "objective": "Do it", "task_type": "writing",
         "depends_on": [], "paths_owned": []},
    ])
    payload.content = ("Sure thing! Here is the plan:\n```json\n"
                       + payload.content + "\n```\nHope that helps.")
    env["providers"].responder = lambda req: payload

    root = await env["orchestrator"].submit_objective("Write the docs")
    row = await task_row(env["db"], root)
    assert row["title"] == "Only"
    assert row["task_type"] == "writing"


async def test_submit_objective_falls_back_when_unparseable(env):
    env["providers"].responder = lambda req: final_result("not json at all")

    root = await env["orchestrator"].submit_objective("Mystery objective")

    row = await task_row(env["db"], root)
    assert row is not None
    assert row["objective"] == "Mystery objective"
    assert row["task_type"] == "reasoning"
    assert row["status"] == "pending"


async def test_submit_objective_falls_back_when_provider_fails(env):
    async def boom(req):
        raise RuntimeError("provider down")

    env["providers"].responder = boom
    root = await env["orchestrator"].submit_objective("Anything")
    row = await task_row(env["db"], root)
    assert row["objective"] == "Anything"


def task_from(env, row) -> TaskSpec:
    from atlas.agents.orchestrator import task_from_row
    return task_from_row(row)


# ---------------------------------------------------------------------------
# run_task
# ---------------------------------------------------------------------------

async def test_run_task_persists_fields_and_agents_row(env):
    task_id = await make_task(env["db"], "Simple", task_type="coding")
    env["providers"].responder = lambda req: final_result(task_id)

    result = await env["orchestrator"].run_task(task_id)

    assert result.ok is True
    assert result.output == f"final:{task_id}"
    assert result.artifacts["model"] == MODEL

    row = await task_row(env["db"], task_id)
    assert row["status"] == "done"
    assert row["started_at"] and row["finished_at"]
    persisted = from_json(row["result"], {})
    assert persisted["output"] == f"final:{task_id}"
    assert persisted["usage"]["output_tokens"] == 1
    assert row["assigned_model"] == MODEL

    agents = await env["db"].fetch_all("SELECT * FROM agents")
    assert len(agents) == 1
    assert agents[0]["agent_type"] == "coding"
    assert agents[0]["status"] == "done"
    assert agents[0]["current_task"] == task_id
    assert agents[0]["model"] == MODEL
    assert agents[0]["finished_at"]


async def test_run_task_blocks_on_unfinished_dependency(env):
    dep = await make_task(env["db"], "Dep")
    task_id = await make_task(env["db"], "Blocked", depends_on=[dep])
    env["providers"].responder = lambda req: final_result("x")

    result = await env["orchestrator"].run_task(task_id)

    assert result.ok is False
    assert result.error.startswith("blocked:")
    assert dep in result.error
    row = await task_row(env["db"], task_id)
    assert row["status"] == "blocked"
    assert env["providers"].calls == []              # never reached the model


async def test_run_task_missing_task(env):
    result = await env["orchestrator"].run_task("nope")
    assert result.ok is False
    assert result.error == "task not found"


async def test_verification_task_routes_with_exclusion(env):
    task_id = await make_task(env["db"], "Verify",
                              task_type="verification",
                              inputs={"implementer_model": "fake/impl-model"})
    env["providers"].responder = lambda req: final_result(task_id)

    result = await env["orchestrator"].run_task(task_id)

    assert result.ok is True
    req = env["router"].requests[0]
    assert req.task_type == "verification"
    assert req.exclude == ["fake/impl-model"]


# ---------------------------------------------------------------------------
# run_all — waves, parallelism, ownership serialization, cancellation
# ---------------------------------------------------------------------------

async def test_run_all_parallelizes_independent_tasks(env):
    root = await make_task(env["db"], "Root")
    left = await make_task(env["db"], "Left", depends_on=[root],
                           paths_owned=["left.py"])
    right = await make_task(env["db"], "Right", depends_on=[root],
                            paths_owned=["right.py"])

    tracker = ConcurrencyTracker(sleep=0.1)

    async def responder(req):
        task_id = req.metadata["task_id"]
        await tracker.run(task_id)
        return final_result(task_id)

    env["providers"].responder = responder
    results = await env["orchestrator"].run_all(root)

    assert len(results) == 3
    assert all(r.ok for r in results)
    by_id = {r.task_id: r for r in results}
    assert by_id[left].output == f"final:{left}"
    assert by_id[right].output == f"final:{right}"
    # independent, non-conflicting tasks overlapped in time
    assert tracker.max_active == 2
    # each task took its own completion round
    assert set(tracker.rounds) == {root, left, right}
    # everything landed as done in the DB
    for task_id in (root, left, right):
        row = await task_row(env["db"], task_id)
        assert row["status"] == "done"


async def test_run_all_serializes_path_owning_conflicts(env):
    root = await make_task(env["db"], "Root")
    # two spellings of the SAME file -> same resolved path -> conflict
    left = await make_task(env["db"], "Left", depends_on=[root],
                           paths_owned=[str(env["ws"] / "shared.py")])
    right = await make_task(env["db"], "Right", depends_on=[root],
                            paths_owned=[str(env["ws"] / "sub" / ".." / "shared.py")])
    # a third task owning an unrelated path still runs in parallel with left
    other = await make_task(env["db"], "Other", depends_on=[root],
                            paths_owned=[str(env["ws"] / "other.py")])

    tracker = ConcurrencyTracker(sleep=0.1)

    async def responder(req):
        task_id = req.metadata["task_id"]
        await tracker.run(task_id)
        return final_result(task_id)

    env["providers"].responder = responder
    results = await env["orchestrator"].run_all(root)

    assert len(results) == 4
    assert all(r.ok for r in results)
    # conflicting owners never overlapped each other, and the disjoint task
    # still overlapped one of them -> parallelism survived the serialization
    assert tracker.max_active == 2
    assert tracker.max_active < 3


async def test_run_all_respects_directory_prefix_ownership(env):
    root = await make_task(env["db"], "Root")
    writer = await make_task(env["db"], "DirWriter", depends_on=[root],
                             paths_owned=[str(env["ws"])])
    reader = await make_task(env["db"], "FileReader", depends_on=[root],
                             paths_owned=[str(env["ws"] / "file.txt")])

    tracker = ConcurrencyTracker(sleep=0.05)

    async def responder(req):
        await tracker.run(req.metadata["task_id"])
        return final_result(req.metadata["task_id"])

    env["providers"].responder = responder
    results = await env["orchestrator"].run_all(root)

    assert all(r.ok for r in results)
    assert tracker.max_active == 1        # dir vs file inside it => serialized


async def test_run_all_marks_dependent_blocked_when_parent_fails(env):
    root = await make_task(env["db"], "Root")
    child = await make_task(env["db"], "Child", depends_on=[root])

    class DeadRouter(StubRouter):
        async def route(self, req):
            raise RuntimeError("no healthy model")

    env["router"] = DeadRouter()
    env["orchestrator"].router = DeadRouter()   # orchestrator holds its own ref
    env["providers"].responder = lambda req: final_result("x")

    results = await env["orchestrator"].run_all(root)

    by_id = {r.task_id: r for r in results}
    assert len(results) == 2
    assert by_id[root].ok is False                 # parent failed on its own
    assert "routing failed" in by_id[root].error
    # dependent is blocked with the precise reason (its dep is not done)
    assert by_id[child].ok is False
    assert by_id[child].error == f"blocked: dependency {root} is failed"
    root_row = await task_row(env["db"], root)
    assert root_row["status"] == "failed"
    child_row = await task_row(env["db"], child)
    assert child_row["status"] == "blocked"


async def test_run_all_unsatisfiable_deps_fail_closed(env):
    first = await make_task(env["db"], "First", depends_on=[])
    second = await make_task(env["db"], "Second", depends_on=[first])
    # make a cycle: first depends on second
    await env["db"].update("tasks", "id", first,
                           {"depends_on": to_json([second])})
    env["providers"].responder = lambda req: final_result("x")

    results = await env["orchestrator"].run_all(first)

    assert len(results) == 2
    assert all(not r.ok for r in results)
    assert all("unsatisfiable" in (r.error or "") for r in results)
    for task_id in (first, second):
        row = await task_row(env["db"], task_id)
        assert row["status"] == "blocked"


# ---------------------------------------------------------------------------
# cancellation
# ---------------------------------------------------------------------------

async def test_cancel_stops_running_task(env):
    task_id = await make_task(env["db"], "Long-running", task_type="coding")
    entered = asyncio.Event()
    gate = asyncio.Event()
    rounds_seen = {"n": 0}

    async def responder(req):
        rounds_seen["n"] += 1
        if req.metadata["round"] == 1:
            entered.set()
            await gate.wait()                 # park mid-run until released
            return tool_call_result(task_id, "c1")
        return final_result(task_id)

    env["providers"].responder = responder
    runner = asyncio.create_task(env["orchestrator"].run_task(task_id))

    await asyncio.wait_for(entered.wait(), timeout=2)
    await env["orchestrator"].cancel(task_id)
    gate.set()

    result = await asyncio.wait_for(runner, timeout=2)

    assert result.ok is False
    assert result.error == "cancelled"
    row = await task_row(env["db"], task_id)
    assert row["status"] == "cancelled"
    agents = await env["db"].fetch_all("SELECT * FROM agents")
    assert agents[0]["status"] == "cancelled"
    # cancelled at the round boundary: the second completion never ran
    assert rounds_seen["n"] == 1


async def test_cancel_before_run_all_skips_task(env):
    root = await make_task(env["db"], "Root")
    doomed = await make_task(env["db"], "Doomed", depends_on=[root])
    fine = await make_task(env["db"], "Fine", depends_on=[root])

    async def responder(req):
        return final_result(req.metadata["task_id"])

    env["providers"].responder = responder
    await env["orchestrator"].cancel(doomed)
    results = await env["orchestrator"].run_all(root)

    by_id = {r.task_id: r for r in results}
    assert by_id[doomed].error == "cancelled"
    assert by_id[doomed].ok is False
    assert by_id[fine].ok is True
    row = await task_row(env["db"], doomed)
    assert row["status"] == "cancelled"


# ---------------------------------------------------------------------------
# list_tasks
# ---------------------------------------------------------------------------

async def test_list_tasks_async_context(env):
    env["providers"].responder = lambda req: plan_response([
        {"title": "A", "objective": "a", "task_type": "reasoning"},
        {"title": "B", "objective": "b", "task_type": "coding",
         "depends_on": [0]},
    ])
    await env["orchestrator"].submit_objective("Two tasks")

    tasks = env["orchestrator"].list_tasks()   # called from INSIDE the loop
    assert [t.title for t in tasks] == ["A", "B"]
    assert tasks[1].depends_on == [tasks[0].id]
    assert tasks[0].status is TaskStatus.PENDING