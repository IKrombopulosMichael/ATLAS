"""AgentLoop tests — the specialist LLM+tools loop.

Uses a REAL ToolRegistryImpl (with a dummy echo tool) and a REAL Database;
providers/router/memory are local fakes defined here (no cross-seam deps).
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio

from atlas.agents.orchestrator import DEFAULT_MAX_ITERATIONS, AgentLoop
from atlas.agents.prompts import system_prompt
from atlas.contracts import (
    CompletionChunk,
    CompletionRequest,
    CompletionResult,
    PermissionLevel,
    ProviderError,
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
from atlas.core.db import Database
from atlas.tools.registry import ToolRegistryImpl

MODEL = "fake/model-a"


# ---------------------------------------------------------------------------
# fakes (defined locally: no imports of the parallel seams' internals)
# ---------------------------------------------------------------------------

class FakeProviders:
    """Scripted provider: pops one CompletionResult (or raises) per call."""

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.calls: list = []

    async def complete(self, req):
        # snapshot: the loop mutates req.messages across rounds
        self.calls.append(CompletionRequest(
            messages=list(req.messages), model=req.model, tools=req.tools,
            metadata=dict(req.metadata)))
        if not self.script:
            raise AssertionError("provider script exhausted")
        nxt = self.script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    async def stream(self, req):
        yield CompletionChunk(kind="done", model=req.model)


class StubRouter:
    """Records RouteRequests; always answers with the same decision."""

    def __init__(self, model: str = MODEL) -> None:
        self.model = model
        self.requests: list[RouteRequest] = []

    async def route(self, req: RouteRequest) -> RouteDecision:
        self.requests.append(req)
        return RouteDecision(model=self.model, provider="fake",
                             reason="stub route")

    async def report_failure(self, model_id: str, error: str) -> None:
        pass

    async def report_success(self, model_id: str, latency_ms: float) -> None:
        pass


class StubMemory:
    def __init__(self, context: str = "recalled: prior project notes") -> None:
        self.context = context
        self.queries: list[str] = []

    async def context_for(self, query: str, budget_tokens: int = 2000,
                          history: list | None = None) -> str:
        self.queries.append(query)
        return self.context


class EchoTool:
    """Dummy tool: echoes its 'text' argument back (registered on the REAL registry)."""

    spec = ToolSpec(
        name="echo",
        description="Echo the given text back to the caller.",
        input_schema={"type": "object",
                      "properties": {"text": {"type": "string"}},
                      "required": ["text"]},
        permission=PermissionLevel.AUTO,
        timeout_seconds=5.0,
    )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        text = str(arguments.get("text", ""))
        return ToolResult(ok=True, output={"echo": text},
                          artifacts={"echoed": text})


class ExplodeTool:
    """Dummy tool that always raises — registry converts it to ok=False."""

    spec = ToolSpec(
        name="explode",
        description="Always raises.",
        input_schema={"type": "object", "properties": {}},
        permission=PermissionLevel.AUTO,
        timeout_seconds=5.0,
    )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        raise RuntimeError("boom")


def tool_round(name: str = "echo", text: str = "hi", call_id: str = "call_1") -> CompletionResult:
    return CompletionResult(
        content="",
        tool_calls=[ToolCall(id=call_id, name=name, arguments={"text": text})],
        model=MODEL, provider="fake",
        usage=Usage(input_tokens=10, output_tokens=5, reasoning_tokens=1),
    )


def final_round(text: str = "done") -> CompletionResult:
    return CompletionResult(content=text, model=MODEL, provider="fake",
                            usage=Usage(input_tokens=10, output_tokens=5,
                                        reasoning_tokens=1))


def make_task(**kw) -> TaskSpec:
    base = dict(id="task-1", title="Build the thing", objective="Ship the thing.",
                task_type=TaskType.CODING)
    base.update(kw)
    return TaskSpec(**base)


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def env(tmp_path):
    db = await Database(tmp_path / "atlas.db").connect()
    settings = Settings(data_dir=tmp_path, workspace_dir=tmp_path / "ws")
    tools = ToolRegistryImpl(db, settings)
    tools.register(EchoTool())
    yield {
        "db": db, "settings": settings, "tools": tools,
        "router": StubRouter(), "memory": StubMemory(), "providers": None,
    }
    await db.close()


def make_loop(env, providers, **kw) -> AgentLoop:
    return AgentLoop(env["db"], providers, env["router"], env["tools"],
                     env["memory"], env["settings"], **kw)


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------

async def test_more_than_three_tool_rounds(env):
    """The legacy 3-round cap is gone: 4+ rounds must complete."""
    providers = FakeProviders([tool_round("echo", "a", "call_1"),
                               tool_round("echo", "b", "call_2"),
                               tool_round("echo", "c", "call_3"),
                               final_round("all done")])
    loop = make_loop(env, providers)
    result = await loop.run_task(make_task())

    assert result.ok is True
    assert result.output == "all done"
    assert result.artifacts["rounds"] == 4          # > 3 rounds
    assert len(providers.calls) == 4

    # every request after the first carries assistant tool_calls + tool results
    last_messages = providers.calls[-1].messages
    tool_messages = [m for m in last_messages if m.role == "tool"]
    assert len(tool_messages) == 3
    assert [m.tool_call_id for m in tool_messages] == ["call_1", "call_2", "call_3"]
    assert all(m.name == "echo" for m in tool_messages)
    assert json.loads(tool_messages[0].content) == {"echo": "a"}

    # every completion went to the routed model with tool schemas attached
    assert all(c.model == MODEL for c in providers.calls)
    assert all(c.tools for c in providers.calls)

    # the REAL registry executed + audited each echo call
    audit = await env["db"].fetch_all(
        "SELECT * FROM audit_log WHERE tool_name = 'echo' ORDER BY rowid")
    assert len(audit) == 3
    assert all(row["status"] == "ok" for row in audit)
    assert all(row["actor"] == "agent:task-1" for row in audit)

    # usage is summed across rounds, not just the last one
    assert result.usage.input_tokens == 40
    assert result.usage.output_tokens == 20
    assert result.usage.reasoning_tokens == 4


async def test_initial_messages_carry_brief_inputs_and_recall(env):
    providers = FakeProviders([final_round("ok")])
    loop = make_loop(env, providers)
    task = make_task(task_type=TaskType.RESEARCH, inputs={"complexity": "high"})
    result = await loop.run_task(task)

    assert result.ok is True
    messages = providers.calls[0].messages
    assert [m.role for m in messages] == ["system", "user"]
    system_text = messages[0].content
    assert "OPERATING PRINCIPLES" in system_text   # honesty contract present
    assert "echo" in system_text                   # available tool names stated
    assert "Build the thing" in system_text        # task brief present
    user_text = messages[1].content
    assert "Ship the thing." in user_text          # objective
    assert '"complexity": "high"' in user_text     # inputs JSON
    assert "prior project notes" in user_text      # recalled context
    assert env["memory"].queries == ["Build the thing"]


async def test_unknown_tool_fed_back_as_tool_message(env):
    """Unknown tools become tool messages (legacy parity), not crashes."""
    providers = FakeProviders([tool_round("no_such_tool", "x", "call_9"),
                               final_round("recovered")])
    loop = make_loop(env, providers)
    result = await loop.run_task(make_task())

    assert result.ok is True
    assert result.output == "recovered"
    tool_messages = [m for m in providers.calls[-1].messages if m.role == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0].name == "no_such_tool"
    assert tool_messages[0].tool_call_id == "call_9"
    assert "unknown tool" in tool_messages[0].content.lower()

    # the registry audited the refusal
    audit = await env["db"].fetch_all(
        "SELECT * FROM audit_log WHERE tool_name = 'no_such_tool'")
    assert len(audit) == 1
    assert audit[0]["status"] == "error"


async def test_failing_tool_result_fed_back(env):
    """A tool that raises surfaces as error text, and the loop continues."""
    env["tools"].register(ExplodeTool())
    providers = FakeProviders([tool_round("explode", "", "call_x"),
                               final_round("handled")])
    loop = make_loop(env, providers)
    result = await loop.run_task(make_task())

    assert result.ok is True
    tool_messages = [m for m in providers.calls[-1].messages if m.role == "tool"]
    assert "ERROR" in tool_messages[0].content
    assert "boom" in tool_messages[0].content


async def test_handoff_context_truncated_to_2000(env):
    providers = FakeProviders([final_round("x" * 5000)])
    loop = make_loop(env, providers)
    result = await loop.run_task(make_task())

    assert result.ok is True
    assert len(result.handoff_context) == 2000
    assert result.output == "x" * 5000            # full output is preserved


async def test_default_max_iterations_is_25_and_override_works(env):
    loop = make_loop(env, FakeProviders([final_round()]))
    assert loop.max_iterations == DEFAULT_MAX_ITERATIONS == 25

    # an override of 2 must stop a tool-spinning model with an honest error
    providers = FakeProviders([tool_round("echo", "a", "c1"),
                                tool_round("echo", "b", "c2"),
                                tool_round("echo", "c", "c3"),
                                final_round()])
    loop = make_loop(env, providers, max_iterations=2)
    result = await loop.run_task(make_task())

    assert result.ok is False
    assert "max iterations (2)" in result.error
    assert len(providers.calls) == 2


async def test_provider_error_is_reported_not_swallowed(env):
    providers = FakeProviders([ProviderError("fake", "upstream 500")])
    loop = make_loop(env, providers)
    result = await loop.run_task(make_task())

    assert result.ok is False
    assert result.error.startswith("provider error:")
    assert "upstream 500" in result.error


async def test_cancelled_at_round_boundary(env):
    providers = FakeProviders([tool_round(), final_round()])
    loop = make_loop(env, providers, is_cancelled=lambda tid: True)
    result = await loop.run_task(make_task())

    assert result.ok is False
    assert result.error == "cancelled"
    assert providers.calls == []                  # never reached the model


async def test_verification_excludes_implementer_model(env):
    providers = FakeProviders([final_round("verified")])
    loop = make_loop(env, providers)
    task = make_task(task_type=TaskType.VERIFICATION,
                     inputs={"implementer_model": "fake/impl-model"})
    result = await loop.run_task(task)

    assert result.ok is True
    req = env["router"].requests[0]
    assert req.task_type == "verification"
    assert req.exclude == ["fake/impl-model"]      # reviewer != implementer
    assert req.needs_tools is True


async def test_non_verification_task_excludes_nothing(env):
    providers = FakeProviders([final_round("ok")])
    loop = make_loop(env, providers)
    await loop.run_task(make_task(task_type=TaskType.CODING))

    req = env["router"].requests[0]
    assert req.task_type == "coding"
    assert req.exclude == []
    assert req.complexity == "medium"             # inputs default


async def test_routing_failure_returns_error_result(env):
    class DeadRouter(StubRouter):
        async def route(self, req):
            raise RuntimeError("no healthy model")

    env["router"] = DeadRouter()
    providers = FakeProviders([final_round()])
    loop = make_loop(env, providers)
    result = await loop.run_task(make_task())

    assert result.ok is False
    assert "routing failed" in result.error
    assert providers.calls == []


def test_system_prompt_grounding():
    for task_type in TaskType:
        prompt = system_prompt(task_type, ["echo", "fs.read"])
        assert "OPERATING PRINCIPLES" in prompt
        assert "echo" in prompt and "fs.read" in prompt
        assert "verify" in prompt.lower()
    verification = system_prompt(TaskType.VERIFICATION, []).lower()
    assert "independent verification" in verification
    assert "did not do the work" in verification   # does not trust the implementer
    assert "unverified" in verification            # explicit UNVERIFIED verdict
    assert "no tool calls" in system_prompt(TaskType.QA).lower()
    # a tool-less prompt must not imply phantom capabilities
    assert "none" in system_prompt(TaskType.CODING, []).lower()