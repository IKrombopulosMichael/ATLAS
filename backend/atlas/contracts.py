"""ATLAS shared contracts.

FROZEN INTERFACE FILE. Every subsystem imports from here. Do not edit without the
lead architect; downstream code is built against these signatures.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol, runtime_checkable


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


# ---------------------------------------------------------------------------
# Providers / models
# ---------------------------------------------------------------------------

class ProviderKind(str, Enum):
    OPENAI_COMPATIBLE = "openai_compatible"
    ANTHROPIC = "anthropic"


@dataclass(slots=True)
class ModelInfo:
    """One model, discovered or configured. `id` is `"<provider>/<model>"`."""
    id: str
    provider: str
    display_name: str
    context_length: int | None = None
    modalities: list[str] = field(default_factory=lambda: ["text"])
    supports_tools: bool = False
    supports_vision: bool = False
    supports_reasoning: bool = False
    status: str = "unknown"               # unknown | healthy | degraded | down
    latency_ms_ema: float | None = None
    failure_count: int = 0
    source: str = "discovery"             # discovery | config | catalog
    discovered_at: str = field(default_factory=now_iso)
    extra: dict = field(default_factory=dict)


@dataclass(slots=True)
class ProviderStatus:
    provider: str
    kind: ProviderKind
    status: str = "unknown"               # unknown | healthy | degraded | down
    latency_ms: float | None = None
    detail: str = ""
    checked_at: str = field(default_factory=now_iso)


@dataclass(slots=True)
class ChatMessage:
    """Stored/transported message. `content` is str, or a list of OAI content
    parts ({"type": "text"|"image_url", ...})."""
    role: str                              # system | user | assistant | tool
    content: Any = ""
    name: str | None = None
    tool_calls: list[dict] | None = None   # [{"id","name","arguments":{...}}]
    tool_call_id: str | None = None
    model: str | None = None
    provider: str | None = None


@dataclass(slots=True)
class CompletionRequest:
    messages: list[ChatMessage]
    model: str                             # full id "provider/model"
    provider: str | None = None            # None = infer from id
    tools: list[dict] | None = None        # OAI tool schemas
    temperature: float = 0.4
    max_tokens: int | None = None
    reasoning_effort: str | None = None    # low | high | max
    metadata: dict = field(default_factory=dict)


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass(slots=True)
class CompletionChunk:
    """One streaming event."""
    kind: str                              # text | reasoning | tool_call | usage | done | error
    text: str = ""
    tool_call: ToolCall | None = None
    usage: Usage | None = None
    error: str | None = None
    model: str | None = None
    provider: str | None = None


@dataclass(slots=True)
class CompletionResult:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning: str = ""
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    provider: str = ""
    latency_ms: float = 0.0
    finish_reason: str = "stop"


class ProviderError(RuntimeError):
    """Provider/transport failure. Never swallow; raise and let fallback work."""
    def __init__(self, provider: str, message: str, retryable: bool = True,
                 status: int | None = None) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider
        self.retryable = retryable
        self.status = status  # HTTP status when the failure came from a response


@runtime_checkable
class LLMProvider(Protocol):
    """Every provider adapter implements this. Providers own their own HTTP
    session and credential resolution (env var name only, never raw keys)."""
    name: str
    kind: ProviderKind

    async def discover_models(self) -> list[ModelInfo]:
        """Return [] when the provider has no discovery endpoint."""
        ...

    async def health_check(self, model_id: str | None = None) -> ProviderStatus: ...

    async def complete(self, req: CompletionRequest) -> CompletionResult: ...

    def stream(self, req: CompletionRequest) -> AsyncIterator[CompletionChunk]: ...

    def supports(self, capability: str) -> bool:
        """capability in {tools, vision, reasoning}."""
        ...


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class RouteRequest:
    """What the router is asked: pick a model for this work."""
    task_type: str = "chat"                # chat | reasoning | coding | vision | research | summary | classification | verification
    complexity: str = "medium"             # low | medium | high
    needs_tools: bool = True
    needs_vision: bool = False
    needs_reasoning: bool = False
    context_estimate: int = 0
    exclude: list[str] = field(default_factory=list)   # model ids tried already
    preferred_provider: str | None = None
    # User-pinned models (settings 'routing'.preferred_models): earlier = stronger
    preferred_models: list[str] = field(default_factory=list)
    max_latency_ms: int | None = None


@dataclass(slots=True)
class RouteDecision:
    model: str
    provider: str
    reason: str
    policy: str = "default"
    alternatives: list[str] = field(default_factory=list)


@runtime_checkable
class ModelRouter(Protocol):
    async def route(self, req: RouteRequest) -> RouteDecision: ...
    async def report_failure(self, model_id: str, error: str) -> None: ...
    async def report_success(self, model_id: str, latency_ms: float) -> None: ...


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

class PermissionLevel(str, Enum):
    AUTO = "auto"            # read-only; runs freely
    WORKSPACE = "workspace"  # reversible, inside project workspace
    SENSITIVE = "sensitive"  # requires explicit approval + preview
    DENIED = "denied"


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict                       # JSON Schema object
    permission: PermissionLevel
    output_schema: dict | None = None
    timeout_seconds: float = 60.0


@dataclass(slots=True)
class ToolResult:
    ok: bool
    output: Any = None
    error: str | None = None
    artifacts: dict = field(default_factory=dict)   # e.g. {"path": ...}
    duration_ms: float = 0.0


@dataclass(slots=True)
class ToolContext:
    """Execution context handed to every tool call."""
    workspace_root: str
    actor: str                              # user | atlas | <agent id>
    request_id: str
    ask_approval: Callable[[str, dict], Awaitable[bool]] | None = None
    """Preview a sensitive call (description, args); resolve True to allow."""


@runtime_checkable
class Tool(Protocol):
    spec: ToolSpec

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult: ...


@runtime_checkable
class ToolRegistry(Protocol):
    def list_tools(self) -> list[ToolSpec]: ...
    def get(self, name: str) -> Tool | None: ...
    async def execute(self, name: str, arguments: dict, ctx: ToolContext) -> ToolResult:
        """Validates args against the JSON schema, enforces permission level
        (calling ctx.ask_approval for sensitive), executes, writes audit row."""
        ...
    def oai_schemas(self) -> list[dict]:
        """Tool schemas in OpenAI function-calling format."""
        ...


# ---------------------------------------------------------------------------
# Agents / tasks
# ---------------------------------------------------------------------------

class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    BLOCKED = "blocked"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskType(str, Enum):
    REASONING = "reasoning"
    CODING = "coding"
    REVIEW = "review"
    QA = "qa"
    SECURITY = "security"
    RESEARCH = "research"
    WRITING = "writing"
    VERIFICATION = "verification"


@dataclass(slots=True)
class TaskSpec:
    id: str
    title: str
    objective: str
    task_type: TaskType = TaskType.REASONING
    depends_on: list[str] = field(default_factory=list)
    paths_owned: list[str] = field(default_factory=list)   # files/dirs only this task may touch
    inputs: dict = field(default_factory=dict)
    assigned_model: str | None = None
    priority: int = 0                       # higher runs first
    status: TaskStatus = TaskStatus.PENDING
    result: dict = field(default_factory=dict)
    error: str | None = None
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    started_at: str | None = None
    finished_at: str | None = None


@dataclass(slots=True)
class AgentResult:
    task_id: str
    ok: bool
    output: Any = None
    summary: str = ""
    artifacts: dict = field(default_factory=dict)
    handoff_context: str = ""              # condensed state for downstream tasks
    usage: Usage = field(default_factory=Usage)
    error: str | None = None


@dataclass(slots=True)
class AgentContext:
    """Everything a specialist agent may touch during a task."""
    task: TaskSpec
    llm_complete: Callable[[CompletionRequest], Awaitable[CompletionResult]]
    llm_stream: Callable[[CompletionRequest], AsyncIterator[CompletionChunk]]
    tools: ToolRegistry
    recall: Callable[[str, int], Awaitable[list[dict]]]     # memory retrieval
    remember: Callable[[dict], Awaitable[str]]             # store memory
    emit: Callable[[str, dict], None]                      # activity events -> API
    is_cancelled: Callable[[], bool]


@runtime_checkable
class SpecialistAgent(Protocol):
    agent_type: str

    async def run(self, ctx: AgentContext) -> AgentResult: ...


@runtime_checkable
class Orchestrator(Protocol):
    async def submit_objective(self, objective: str, context: dict | None = None) -> str:
        """Decompose into a task DAG; returns the root task id."""
        ...
    async def run_task(self, task_id: str) -> AgentResult: ...     # respects deps + ownership
    def list_tasks(self) -> list[TaskSpec]: ...
    async def cancel(self, task_id: str) -> None: ...


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

class MemoryCategory(str, Enum):
    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROCEDURAL = "procedural"
    PROJECT = "project"


class EpistemicStatus(str, Enum):
    FACT = "fact"
    VERIFIED = "verified"
    SOURCE_ATTRIBUTED = "source_attributed"
    USER_PROVIDED = "user_provided"
    INFERENCE = "inference"
    HYPOTHESIS = "hypothesis"
    SPECULATION = "speculation"
    UNKNOWN = "unknown"


@dataclass(slots=True)
class MemoryItem:
    id: str
    category: MemoryCategory
    content: str
    epistemic_status: EpistemicStatus = EpistemicStatus.UNKNOWN
    source: str | None = None
    confidence: float = 0.5
    tags: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)
    superseded_by: str | None = None
    deleted: bool = False
    extra: dict = field(default_factory=dict)


@runtime_checkable
class MemoryStore(Protocol):
    async def store(self, item: MemoryItem) -> str: ...          # returns id
    async def get(self, memory_id: str) -> MemoryItem | None: ...
    async def search(self, query: str, limit: int = 10,
                     category: MemoryCategory | None = None) -> list[MemoryItem]: ...
    async def update(self, memory_id: str, **fields: Any) -> None: ...
    async def supersede(self, memory_id: str, new_item: MemoryItem) -> str: ...
    async def delete(self, memory_id: str, hard: bool = False) -> None: ...
    async def list_all(self, limit: int = 100,
                       category: MemoryCategory | None = None) -> list[MemoryItem]: ...