"""ATLAS agent loop + orchestrator — the orchestration subsystem.

AgentLoop binds one routed model to the tool registry and runs the
LLM+tools loop until the model answers with no tool calls (no fixed round
cap; the cap is `max_iterations`, default 25 — D2 dropped the legacy 3).

OrchestratorImpl decomposes objectives into a task DAG (one completion),
persists it, and executes it in waves: independent tasks in parallel,
tasks that own overlapping paths serialized, cancellable at any boundary,
verification tasks routed to a different model than the implementer.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any, Callable

from atlas.agents.prompts import decomposition_prompt, system_prompt
from atlas.contracts import (
    AgentResult,
    ChatMessage,
    CompletionRequest,
    Orchestrator,
    RouteRequest,
    TaskSpec,
    TaskStatus,
    TaskType,
    ToolContext,
    ToolResult,
    Usage,
    now_iso,
)
from atlas.core.config import Settings
from atlas.core.db import Database, from_json, to_json
from atlas.core.logging import get_logger
from atlas.memory.store import SqliteMemoryStore
from atlas.providers.registry import ProviderRegistry
from atlas.routing.policy import RoutingEngine
from atlas.tools.registry import ToolRegistryImpl

logger = get_logger("agents")

# Replacement for the legacy 3-round AgentExecutor cap (see D2).
DEFAULT_MAX_ITERATIONS = 25
HANDOFF_CONTEXT_CHARS = 2000
TOOL_OUTPUT_CHARS = 20000
VALID_COMPLEXITIES = ("low", "medium", "high")


# ---------------------------------------------------------------------------
# row <-> TaskSpec
# ---------------------------------------------------------------------------

def task_from_row(row: dict) -> TaskSpec:
    """Rebuild a TaskSpec from a `tasks` table row."""
    return TaskSpec(
        id=row["id"],
        title=row["title"],
        objective=row["objective"],
        task_type=TaskType(row["task_type"]),
        depends_on=list(from_json(row.get("depends_on"), []) or []),
        paths_owned=list(from_json(row.get("paths_owned"), []) or []),
        inputs=dict(from_json(row.get("inputs"), {}) or {}),
        assigned_model=row.get("assigned_model"),
        priority=int(row.get("priority") or 0),
        status=TaskStatus(row["status"]),
        result=dict(from_json(row.get("result"), {}) or {}),
        error=row.get("error"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
    )


# ---------------------------------------------------------------------------
# AgentLoop
# ---------------------------------------------------------------------------

class AgentLoop:
    """One specialist agent: routes a model, runs the LLM+tools loop."""

    def __init__(self, db: Database, providers: ProviderRegistry, router: RoutingEngine,
                 tools: ToolRegistryImpl, memory: SqliteMemoryStore, settings: Settings,
                 max_iterations: int = DEFAULT_MAX_ITERATIONS,
                 is_cancelled: Callable[[str], bool] | None = None) -> None:
        self.db = db
        self.providers = providers
        self.router = router
        self.tools = tools
        self.memory = memory
        self.settings = settings
        self.max_iterations = max(1, int(max_iterations))
        self._is_cancelled = is_cancelled

    # -- cancellation --------------------------------------------------------

    async def _cancelled(self, task: TaskSpec) -> bool:
        """In-memory flag first, then the DB status (both channels)."""
        if self._is_cancelled is not None and self._is_cancelled(task.id):
            return True
        if task.status == TaskStatus.CANCELLED:
            return True
        row = await self.db.fetch_one(
            "SELECT status FROM tasks WHERE id = ?", (task.id,))
        return bool(row) and row["status"] == TaskStatus.CANCELLED.value

    # -- routing -------------------------------------------------------------

    def _route_request(self, task: TaskSpec) -> RouteRequest:
        req = RouteRequest(
            task_type=task.task_type.value,
            complexity=str(task.inputs.get("complexity", "medium")),
            needs_tools=True,
            context_estimate=len(task.objective or "") + len(task.title or ""),
        )
        if task.task_type == TaskType.VERIFICATION:
            # Independent verification: never the implementer's model.
            implementer = task.inputs.get("implementer_model")
            if implementer:
                req.exclude = [str(implementer)]
        return req

    # -- messages ------------------------------------------------------------

    async def _initial_messages(self, task: TaskSpec) -> list[ChatMessage]:
        try:
            specs = self.tools.list_tools() or []
            tool_names = [str(getattr(s, "name", s)) for s in specs]
        except Exception as exc:  # registry not ready — degrade, never crash
            logger.warning("task %s: could not list tools (%s)", task.id, exc)
            tool_names = []

        brief = (
            f"TASK: {task.title}\n"
            f"TYPE: {task.task_type.value}\n"
            f"TASK ID: {task.id}"
        )
        if task.paths_owned:
            brief += "\nPATHS YOU OWN (only these): " + ", ".join(task.paths_owned)
        user_parts = [
            "OBJECTIVE:\n" + task.objective,
            "INPUTS:\n" + json.dumps(task.inputs, ensure_ascii=False, default=str),
        ]
        try:
            recalled = await self.memory.context_for(task.title)
            if recalled:
                user_parts.append("RECALLED CONTEXT:\n" + recalled)
        except Exception as exc:
            logger.warning("task %s: memory recall failed (%s)", task.id, exc)
        return [
            ChatMessage(role="system", content=system_prompt(task.task_type, tool_names) + "\n\n" + brief),
            ChatMessage(role="user", content="\n\n".join(user_parts)),
        ]

    # -- main loop -----------------------------------------------------------

    async def run_task(self, task: TaskSpec) -> AgentResult:
        request_id = str(uuid.uuid4())
        usage = Usage()
        artifacts: dict[str, Any] = {}
        final_text = ""
        rounds = 0
        model = ""

        try:
            decision = await self.router.route(self._route_request(task))
            model = decision.model
            logger.info("task %s (%s) routed to %s — %s",
                        task.id, task.task_type.value, decision.model, decision.reason)
        except Exception as exc:
            return AgentResult(task_id=task.id, ok=False, usage=usage,
                               error=f"routing failed: {exc}")

        messages = await self._initial_messages(task)

        while rounds < self.max_iterations:
            if await self._cancelled(task):
                logger.info("task %s cancelled at round boundary", task.id)
                return AgentResult(task_id=task.id, ok=False, usage=usage,
                                   error="cancelled")
            rounds += 1
            try:
                result = await self.providers.complete(CompletionRequest(
                    messages=messages,
                    model=decision.model,
                    tools=await self._tool_schemas(decision.model),
                    metadata={"task_id": task.id, "round": rounds,
                              "request_id": request_id},
                ))
            except Exception as exc:
                logger.warning("task %s round %d failed: %s", task.id, rounds, exc)
                return AgentResult(task_id=task.id, ok=False, output=final_text or None,
                                   usage=usage, artifacts=artifacts,
                                   error=f"provider error: {exc}")

            usage = _add_usage(usage, result.usage)
            model = result.model or model
            messages.append(ChatMessage(
                role="assistant",
                content=result.content or "",
                tool_calls=[{"id": c.id, "name": c.name, "arguments": c.arguments}
                            for c in (result.tool_calls or [])],
            ))

            if not result.tool_calls:
                final_text = result.content or ""
                logger.info("task %s finished after %d round(s)", task.id, rounds)
                break

            logger.info("task %s round %d: %d tool call(s)",
                        task.id, rounds, len(result.tool_calls))
            for call in result.tool_calls:
                tool_message, call_artifacts = await self._run_tool(task, call, request_id)
                messages.append(tool_message)
                if call_artifacts:
                    artifacts.setdefault("tool_artifacts", []).append(call_artifacts)
        else:
            logger.warning("task %s hit max_iterations=%d", task.id, self.max_iterations)
            return AgentResult(
                task_id=task.id, ok=False, output=final_text or None,
                summary="iteration cap reached before a final answer",
                artifacts={**artifacts, "model": model, "rounds": rounds},
                usage=usage,
                error=f"max iterations ({self.max_iterations}) reached before completion",
            )

        return AgentResult(
            task_id=task.id,
            ok=True,
            output=final_text,
            summary=_summarize(task, final_text, rounds, model),
            artifacts={**artifacts, "model": model, "rounds": rounds,
                       "usage": {"input_tokens": usage.input_tokens,
                                 "output_tokens": usage.output_tokens,
                                 "reasoning_tokens": usage.reasoning_tokens}},
            handoff_context=final_text[:HANDOFF_CONTEXT_CHARS],
            usage=usage,
        )

    async def _tool_schemas(self, model: str) -> list[dict]:
        """Tool schemas for this model — withheld when its endpoint already
        rejected tools (an unsent schema is honest; a refused one degrades)."""
        try:
            schemas = self.tools.oai_schemas() or []
        except Exception as exc:
            logger.warning("could not fetch tool schemas (%s)", exc)
            return []
        try:
            flag = await self.db.model_flag(model, "supports_tools")
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("model_flag lookup failed (%s)", exc)
            flag = None
        if flag is False:
            logger.info("model %s does not support tools; sending none", model)
            return []
        return schemas

    async def _run_tool(self, task: TaskSpec, call, request_id: str):
        """Execute one tool call; ALWAYS produce a role:'tool' message.

        Unknown tools and tool exceptions are fed back to the model as tool
        output (legacy parity) instead of crashing the loop.
        """
        ctx = ToolContext(
            workspace_root=str(self.settings.workspace_root),
            actor=f"agent:{task.id}",
            request_id=str(uuid.uuid4()),
            ask_approval=None,
        )
        try:
            tool_result: ToolResult = await self.tools.execute(
                call.name, call.arguments or {}, ctx)
        except Exception as exc:
            logger.warning("task %s: tool '%s' raised %s", task.id, call.name, exc)
            tool_result = ToolResult(ok=False, error=str(exc))

        if tool_result.ok:
            try:
                text = json.dumps(tool_result.output, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                text = str(tool_result.output)
            text = text[:TOOL_OUTPUT_CHARS] or "ok (no output)"
        else:
            text = f"ERROR: {tool_result.error or 'tool failed'}"[:TOOL_OUTPUT_CHARS]

        message = ChatMessage(role="tool", content=text,
                              name=call.name, tool_call_id=call.id)
        return message, dict(tool_result.artifacts or {})


def _add_usage(total: Usage, delta: Usage | None) -> Usage:
    if delta is None:
        return total
    return Usage(
        input_tokens=total.input_tokens + (delta.input_tokens or 0),
        output_tokens=total.output_tokens + (delta.output_tokens or 0),
        reasoning_tokens=total.reasoning_tokens + (delta.reasoning_tokens or 0),
    )


def _summarize(task: TaskSpec, final_text: str, rounds: int, model: str) -> str:
    first_line = ""
    for line in (final_text or "").splitlines():
        if line.strip():
            first_line = line.strip()
            break
    head = f"[{task.task_type.value}] {model or 'unknown model'} · {rounds} round(s)"
    return (head + " — " + first_line[:280]) if first_line else head


# ---------------------------------------------------------------------------
# objective decomposition (defensive parsing)
# ---------------------------------------------------------------------------

def _json_block(text: str) -> str | None:
    """Locate the first '{' ... last '}' block, ignoring surrounding prose."""
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    return cleaned[start:end + 1]


def _parse_task_plan(content: str) -> list[dict]:
    """Parse the decomposition JSON into validated task dicts.

    Drops or repairs invalid entries instead of crashing: bad task_type ->
    reasoning; out-of-range/self depends_on indexes -> dropped; non-string
    paths -> dropped; unknown complexity -> medium. Indexes in depends_on
    are remapped to the surviving entries' positions.
    """
    block = _json_block(content)
    if block is None:
        return []
    try:
        data = json.loads(block)
    except (TypeError, ValueError) as exc:
        logger.warning("decomposition JSON unparseable: %s", exc)
        return []
    if not isinstance(data, dict):
        return []
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list):
        return []

    kept: list[tuple[int, dict]] = []   # (original index, normalized entry)
    for index, raw in enumerate(raw_tasks):
        if not isinstance(raw, dict):
            logger.warning("dropping decomposition entry %d: not an object", index)
            continue
        objective = str(raw.get("objective") or raw.get("title") or "").strip()
        if not objective:
            logger.warning("dropping decomposition entry %d: no objective", index)
            continue
        title = str(raw.get("title") or objective[:80]).strip()
        try:
            task_type = TaskType(str(raw.get("task_type", "reasoning")).strip().lower())
        except ValueError:
            logger.warning("entry %d: invalid task_type %r -> reasoning",
                           index, raw.get("task_type"))
            task_type = TaskType.REASONING
        paths = [str(p) for p in (raw.get("paths_owned") or [])
                 if isinstance(p, str) and p.strip()]
        complexity = str(raw.get("complexity", "medium")).strip().lower()
        if complexity not in VALID_COMPLEXITIES:
            complexity = "medium"
        inputs = dict(raw.get("inputs") or {})
        inputs.setdefault("complexity", complexity)
        priority = raw.get("priority")
        priority = int(priority) if isinstance(priority, int) else 0
        kept.append((index, {
            "title": title,
            "objective": objective,
            "task_type": task_type,
            "paths_owned": paths,
            "inputs": inputs,
            "priority": priority,
        }))

    position_of = {original: pos for pos, (original, _) in enumerate(kept)}
    entries: list[dict] = []
    for original, entry in kept:
        raw_deps = raw_tasks[original].get("depends_on") or []
        deps: list[int] = []
        if isinstance(raw_deps, list):
            for dep in raw_deps:
                if not isinstance(dep, int) or isinstance(dep, bool):
                    continue
                if dep == original or dep not in position_of:
                    logger.warning("entry %d: dropping invalid depends_on %r",
                                   original, dep)
                    continue
                mapped = position_of[dep]
                if mapped not in deps:
                    deps.append(mapped)
        entry["depends_on"] = deps
        entries.append(entry)
    return entries


# ---------------------------------------------------------------------------
# path ownership
# ---------------------------------------------------------------------------

def _normalize_paths(paths: list[str]) -> set[str]:
    normalized: set[str] = set()
    for path in paths:
        try:
            normalized.add(str(Path(path).resolve()))
        except OSError:            # unresolvable path — treat literally
            normalized.add(str(Path(path)))
    return normalized


def _paths_conflict(a: set[str], b: set[str]) -> bool:
    """True when two resolved path sets overlap, including dir/file prefixes."""
    for left in a:
        for right in b:
            if left == right:
                return True
            if left.startswith(right + "\\") or left.startswith(right + "/"):
                return True
            if right.startswith(left + "\\") or right.startswith(left + "/"):
                return True
    return False


def _batch_by_ownership(tasks: list[TaskSpec]) -> list[list[TaskSpec]]:
    """Partition a wave into serialized chains: two tasks that own overlapping
    paths must share a chain (run one after another); everything else lands in
    independent chains that run concurrently.

    Greedy chain merging: a task joins the first chain it conflicts with; if it
    conflicts with several chains, those chains are merged with it, so a
    conflict can never end up split across concurrent chains.
    """
    ordered = sorted(tasks, key=lambda t: (-t.priority, t.created_at, t.id))
    owned = {t.id: _normalize_paths(list(t.paths_owned)) for t in ordered}
    by_id = {t.id: t for t in ordered}
    chains: list[list[str]] = []          # each chain runs strictly sequentially
    for task in ordered:
        hits = [index for index, chain in enumerate(chains)
                if any(_paths_conflict(owned[task.id], owned[member])
                       for member in chain)]
        if hits:
            first = hits[0]
            merged = chains[first] + [task.id]
            for index in reversed(hits[1:]):
                merged.extend(chains[index])
                del chains[index]
            chains[first] = merged
        else:
            chains.append([task.id])
    return [[by_id[tid] for tid in chain] for chain in chains]


# ---------------------------------------------------------------------------
# OrchestratorImpl
# ---------------------------------------------------------------------------

class OrchestratorImpl(Orchestrator):
    """Decomposes objectives into task DAGs; runs waves; verifies outcomes."""

    def __init__(self, db: Database, providers: ProviderRegistry, router: RoutingEngine,
                 tools: ToolRegistryImpl, memory: SqliteMemoryStore, settings: Settings) -> None:
        self.db = db
        self.providers = providers
        self.router = router
        self.tools = tools
        self.memory = memory
        self.settings = settings
        self._cancelled: set[str] = set()

    # -- cancellation --------------------------------------------------------

    def _is_cancelled(self, task_id: str) -> bool:
        return task_id in self._cancelled

    async def _cancelled_any_channel(self, task_id: str) -> bool:
        if self._is_cancelled(task_id):
            return True
        row = await self.db.fetch_one(
            "SELECT status FROM tasks WHERE id = ?", (task_id,))
        return bool(row) and row["status"] == TaskStatus.CANCELLED.value

    async def cancel(self, task_id: str) -> None:
        """Flag in memory + mark the row; the loop notices at its next boundary."""
        self._cancelled.add(task_id)
        stamp = now_iso()
        await self.db.update("tasks", "id", task_id, {
            "status": TaskStatus.CANCELLED.value,
            "updated_at": stamp,
            "finished_at": stamp,
        })

    # -- listing -------------------------------------------------------------

    def list_tasks(self) -> list[TaskSpec]:
        """All tasks, newest last. Sync by protocol: read through a private
        short-lived sqlite3 connection (WAL allows it) so the call is safe
        from sync code and from inside a running event loop alike."""
        import sqlite3

        try:
            conn = sqlite3.connect(str(self.settings.db_path), timeout=10)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout = 5000")
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY created_at, rowid").fetchall()
            finally:
                conn.close()
        except Exception as exc:   # empty/missing db is "no tasks", not a crash
            logger.warning("list_tasks could not read the db (%s)", exc)
            return []
        return [task_from_row(dict(row)) for row in rows]

    # -- decomposition -------------------------------------------------------

    async def submit_objective(self, objective: str, context: dict | None = None) -> str:
        decision = await self.router.route(RouteRequest(
            task_type="reasoning", complexity="high", needs_tools=False))
        try:
            specs = self.tools.list_tools() or []
            tool_names = [str(getattr(s, "name", s)) for s in specs]
        except Exception:
            tool_names = []
        prompt = decomposition_prompt(objective, context, tool_names)
        try:
            result = await self.providers.complete(CompletionRequest(
                messages=[ChatMessage(role="user", content=prompt)],
                model=decision.model,
            ))
        except Exception as exc:
            logger.warning("decomposition completion failed: %s", exc)
            result = None

        entries = _parse_task_plan(result.content) if result is not None else []
        if not entries:
            # Total parse failure -> one honest fallback task, never a crash.
            logger.warning("decomposition produced no usable tasks; "
                           "falling back to a single reasoning task")
            entries = [{
                "title": objective.strip()[:80] or "objective",
                "objective": objective.strip(),
                "task_type": TaskType.REASONING,
                "paths_owned": [],
                "inputs": {"complexity": "medium"},
                "priority": 0,
                "depends_on": [],
            }]

        stamp = now_iso()
        ids: list[str] = []
        for entry in entries:
            task_id = str(uuid.uuid4())
            ids.append(task_id)
            deps = [ids[dep] for dep in entry["depends_on"]]
            await self.db.insert("tasks", {
                "id": task_id,
                "title": entry["title"],
                "objective": entry["objective"],
                "task_type": entry["task_type"].value,
                "depends_on": to_json(deps),
                "paths_owned": to_json(entry["paths_owned"]),
                "inputs": to_json(entry["inputs"]),
                "assigned_model": None,
                "priority": entry["priority"],
                "status": TaskStatus.PENDING.value,
                "result": None,
                "error": None,
                "created_at": stamp,
                "updated_at": stamp,
                "started_at": None,
                "finished_at": None,
            })
        logger.info("objective decomposed into %d task(s); root=%s", len(ids), ids[0])
        return ids[0]

    # -- single task ---------------------------------------------------------

    async def run_task(self, task_id: str) -> AgentResult:
        row = await self.db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        if row is None:
            return AgentResult(task_id=task_id, ok=False, error="task not found")
        task = task_from_row(row)

        if await self._cancelled_any_channel(task_id):
            await self._mark(task_id, status=TaskStatus.CANCELLED.value,
                             finished=True)
            return AgentResult(task_id=task_id, ok=False, error="cancelled")

        # Dependency gate: any dep not done -> blocked.
        for dep_id in task.depends_on:
            dep = await self.db.fetch_one(
                "SELECT status FROM tasks WHERE id = ?", (dep_id,))
            dep_status = dep["status"] if dep else "missing"
            if dep_status != TaskStatus.DONE.value:
                message = f"blocked: dependency {dep_id} is {dep_status}"
                await self._mark(task_id, status=TaskStatus.BLOCKED.value,
                                 error=message)
                return AgentResult(task_id=task_id, ok=False, error=message)

        agent_id = str(uuid.uuid4())
        await self.db.insert("agents", {
            "id": agent_id,
            "agent_type": task.task_type.value,
            "model": task.assigned_model,
            "status": "running",
            "current_task": task_id,
            "spawned_at": now_iso(),
            "finished_at": None,
        })
        await self._mark(task_id, status=TaskStatus.RUNNING.value,
                         started=True, clear_error=True)

        loop = AgentLoop(self.db, self.providers, self.router, self.tools,
                         self.memory, self.settings,
                         is_cancelled=self._is_cancelled)
        try:
            result = await loop.run_task(task)
        except Exception as exc:   # never let one task kill the wave
            logger.exception("task %s crashed", task_id)
            result = AgentResult(task_id=task_id, ok=False, error=f"agent crash: {exc}")

        if result.error == "cancelled":
            status = TaskStatus.CANCELLED.value
        elif result.ok:
            status = TaskStatus.DONE.value
        else:
            status = TaskStatus.FAILED.value

        model = result.artifacts.get("model")
        stamp = now_iso()
        await self.db.update("tasks", "id", task_id, {
            "status": status,
            "result": to_json({
                "output": result.output,
                "summary": result.summary,
                "artifacts": result.artifacts,
                "usage": {"input_tokens": result.usage.input_tokens,
                          "output_tokens": result.usage.output_tokens,
                          "reasoning_tokens": result.usage.reasoning_tokens},
            }),
            "error": result.error,
            "assigned_model": model,
            "finished_at": stamp,
            "updated_at": stamp,
        })
        await self.db.update("agents", "id", agent_id, {
            "status": "done" if result.ok else ("cancelled" if result.error == "cancelled" else "failed"),
            "model": model,
            "current_task": task_id,
            "finished_at": stamp,
        })
        return result

    async def _mark(self, task_id: str, *, status: str, started: bool = False,
                    finished: bool = False, error: str | None = None,
                    clear_error: bool = False) -> None:
        data: dict[str, Any] = {"status": status, "updated_at": now_iso()}
        if started:
            data["started_at"] = now_iso()
        if finished:
            data["finished_at"] = now_iso()
        if error is not None:
            data["error"] = error
        if clear_error:
            data["error"] = None
        await self.db.update("tasks", "id", task_id, data)

    # -- whole DAG -----------------------------------------------------------

    async def _collect_dag(self, root_id: str) -> dict[str, TaskSpec]:
        """Root plus transitive dependencies and dependents."""
        rows = await self.db.fetch_all("SELECT * FROM tasks")
        by_id = {row["id"]: task_from_row(row) for row in rows}
        if root_id not in by_id:
            return {}
        seen: set[str] = set()
        stack = [root_id]
        while stack:
            current = stack.pop()
            if current in seen or current not in by_id:
                continue
            seen.add(current)
            stack.extend(by_id[current].depends_on)
            stack.extend(t.id for t in by_id.values()
                         if current in t.depends_on)
        return {tid: by_id[tid] for tid in seen}

    async def run_all(self, root_id: str) -> list[AgentResult]:
        """Execute the whole DAG under root_id: waves of independent tasks in
        parallel (serializing path-owning conflicts), respecting cancellation."""
        dag = await self._collect_dag(root_id)
        if not dag:
            return [AgentResult(task_id=root_id, ok=False, error="task not found")]

        results: list[AgentResult] = []
        executed: set[str] = set()
        remaining: set[str] = set(dag)

        while remaining:
            runnable = [
                dag[tid] for tid in sorted(remaining)
                if all(dep in executed for dep in dag[tid].depends_on)
            ]
            if not runnable:
                # Cycles or unsatisfiable deps: fail closed, never hang.
                for tid in sorted(remaining):
                    message = "blocked: unsatisfiable dependencies"
                    await self._mark(tid, status=TaskStatus.BLOCKED.value,
                                     error=message, finished=True)
                    results.append(AgentResult(task_id=tid, ok=False, error=message))
                break

            # Cancellation re-check (in-memory set + DB status) before each task.
            wave: list[TaskSpec] = []
            for task in runnable:
                if await self._cancelled_any_channel(task.id):
                    await self._mark(task.id, status=TaskStatus.CANCELLED.value,
                                     finished=True)
                    results.append(AgentResult(task_id=task.id, ok=False,
                                               error="cancelled"))
                    executed.add(task.id)
                    remaining.discard(task.id)
                else:
                    wave.append(task)

            if wave:
                batches = _batch_by_ownership(wave)
                logger.info("wave: %d task(s) in %d ownership batch(es)",
                            len(wave), len(batches))
                batch_results = await asyncio.gather(
                    *(self._run_batch(batch) for batch in batches))
                for batch in batch_results:
                    for result in batch:
                        results.append(result)
                        executed.add(result.task_id)
                        remaining.discard(result.task_id)

        return results

    async def _run_batch(self, batch: list[TaskSpec]) -> list[AgentResult]:
        """Run one ownership batch strictly sequentially."""
        out: list[AgentResult] = []
        for task in batch:
            out.append(await self.run_task(task.id))
        return out


async def build_orchestrator(db: Database, providers: ProviderRegistry, router: RoutingEngine,
                             tools: ToolRegistryImpl, memory: SqliteMemoryStore,
                             settings: Settings) -> OrchestratorImpl:
    return OrchestratorImpl(db, providers, router, tools, memory, settings)


# ---------------------------------------------------------------------------
# (no sync bridge needed: list_tasks reads through its own sqlite3 connection)
# ---------------------------------------------------------------------------