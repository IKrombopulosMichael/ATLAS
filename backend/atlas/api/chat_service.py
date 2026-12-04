"""ATLAS chat engine — one honest loop used by REST chat and the WS stream.

`run_chat` is the heart: persist the user message, assemble context (memory
system block + recent history), route, stream, execute tools through the
permission-checked registry, persist the assistant message. It maps provider
chunks onto the WS frame vocabulary from docs/API_CONTRACT.md through
`on_event`, so REST and WebSocket share exactly one code path.

Security rules baked in here:
  * a SENSITIVE tool with no approval_resolver is NEVER executed — it comes
    back as a failed tool_result ("approval required");
  * errors that reach a client go through scrub_secrets (deps).
"""
from __future__ import annotations

import inspect
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from atlas.api.deps import scrub_secrets
from atlas.contracts import (
    ChatMessage,
    CompletionRequest,
    PermissionLevel,
    RouteRequest,
    ToolContext,
    ToolResult,
    Usage,
    now_iso,
)
from atlas.core.db import Database, from_json, to_json
from atlas.core.logging import get_logger

log = get_logger("api.chat")

DEFAULT_HISTORY_LIMIT = 40
APPROVAL_TIMEOUT_SECONDS = 120.0

EventSink = Callable[[dict], Any]
# (tool, preview, arguments) -> approved ; see routes_chat for the WS impl
ApprovalResolver = Callable[[str, str, dict], Awaitable[bool]]


class ConversationNotFound(Exception):
    def __init__(self, conversation_id: str) -> None:
        super().__init__(conversation_id)
        self.conversation_id = conversation_id


class ChatError(RuntimeError):
    """A chat turn failed. `frame_sent` records that the `error` frame was
    already emitted, so the WS layer must not duplicate it."""

    def __init__(self, message: str, frame_sent: bool = True) -> None:
        super().__init__(message)
        self.frame_sent = frame_sent


# ---------------------------------------------------------------------------
# id + row helpers
# ---------------------------------------------------------------------------


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def auto_title(text: str, limit: int = 60) -> str:
    clean = " ".join(str(text).split())
    return clean[:limit] if clean else "New conversation"


def message_dict(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "conversation_id": row.get("conversation_id"),
        "role": row.get("role"),
        "content": row.get("content", ""),
        "name": row.get("name"),
        "tool_calls": from_json(row.get("tool_calls"), []),
        "tool_call_id": row.get("tool_call_id"),
        "model": row.get("model"),
        "provider": row.get("provider"),
        "reasoning": row.get("reasoning"),
        "tokens_in": row.get("tokens_in", 0),
        "tokens_out": row.get("tokens_out", 0),
        "latency_ms": row.get("latency_ms"),
        "status": row.get("status", "ok"),
        "error": row.get("error"),
        "created_at": row.get("created_at"),
    }


def conversation_dict(row: dict, message_count: int = 0) -> dict:
    return {
        "id": row.get("id"),
        "title": row.get("title", "New conversation"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "pinned": bool(row.get("pinned", 0)),
        "metadata": from_json(row.get("metadata"), {}),
        "message_count": message_count,
    }


def row_to_chat_message(row: dict) -> ChatMessage:
    tool_calls = from_json(row.get("tool_calls"), None)
    return ChatMessage(
        role=row.get("role", "user"),
        content=row.get("content", "") or "",
        name=row.get("name"),
        tool_calls=tool_calls or None,
        tool_call_id=row.get("tool_call_id"),
        model=row.get("model"),
        provider=row.get("provider"),
    )


# ---------------------------------------------------------------------------
# conversation + message storage (owned by api/)
# ---------------------------------------------------------------------------


async def create_conversation(
    db: Database, title: str = "New conversation", metadata: dict | None = None
) -> str:
    conversation_id = new_id("conv")
    stamp = now_iso()
    await db.insert(
        "conversations",
        {
            "id": conversation_id,
            "title": title,
            "created_at": stamp,
            "updated_at": stamp,
            "pinned": 0,
            "metadata": to_json(metadata or {}),
        },
    )
    return conversation_id


async def get_conversation(db: Database, conversation_id: str) -> dict | None:
    return await db.fetch_one(
        "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
    )


async def list_conversations(db: Database) -> list[dict]:
    rows = await db.fetch_all(
        "SELECT * FROM conversations ORDER BY pinned DESC, updated_at DESC, created_at DESC"
    )
    out: list[dict] = []
    for row in rows:
        count_row = await db.fetch_one(
            "SELECT COUNT(*) AS n FROM messages WHERE conversation_id = ?",
            (row["id"],),
        )
        out.append(conversation_dict(row, count_row["n"] if count_row else 0))
    return out


async def update_conversation(db: Database, conversation_id: str, **fields: Any) -> int:
    fields["updated_at"] = now_iso()
    return await db.update("conversations", "id", conversation_id, fields)


async def delete_conversation(db: Database, conversation_id: str) -> int:
    return await db.delete("conversations", "id", conversation_id)


async def insert_message(
    db: Database,
    conversation_id: str,
    role: str,
    content: str,
    **fields: Any,
) -> str:
    row: dict[str, Any] = {
        "id": new_id("msg"),
        "conversation_id": conversation_id,
        "role": role,
        "content": content if isinstance(content, str) else to_json(content),
        "created_at": now_iso(),
    }
    if "tool_calls" in fields:
        value = fields.pop("tool_calls")
        row["tool_calls"] = to_json(value) if value is not None else None
    row.update(fields)
    columns = {
        "name",
        "tool_call_id",
        "model",
        "provider",
        "reasoning",
        "tokens_in",
        "tokens_out",
        "latency_ms",
        "status",
        "error",
    }
    for key in list(row):
        if key not in columns and key not in {
            "id",
            "conversation_id",
            "role",
            "content",
            "created_at",
            "tool_calls",
        }:
            row.pop(key)
    message_id = row["id"]
    await db.insert("messages", row)
    return message_id


async def get_messages(
    db: Database, conversation_id: str, limit: int | None = None
) -> list[dict]:
    """Chronological message rows; `limit` keeps the most recent N."""
    if limit is None:
        rows = await db.fetch_all(
            "SELECT * FROM messages WHERE conversation_id = ? "
            "ORDER BY created_at ASC, rowid ASC",
            (conversation_id,),
        )
        return rows
    rows = await db.fetch_all(
        "SELECT * FROM messages WHERE conversation_id = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (conversation_id, limit),
    )
    return list(reversed(rows))


# ---------------------------------------------------------------------------
# tool execution
# ---------------------------------------------------------------------------


def tool_permission(tools: Any, name: str) -> str:
    tool = None
    getter = getattr(tools, "get", None)
    if callable(getter):
        tool = maybe_await_sync(getter, name)
    spec = getattr(tool, "spec", tool)
    permission = getattr(spec, "permission", None)
    if isinstance(permission, PermissionLevel):
        return permission.value
    if isinstance(permission, str):
        return permission
    return "unknown"


def maybe_await_sync(getter: Any, name: str) -> Any:
    """`tools.get` is sync per protocol; tolerate an async one."""
    value = getter(name)
    if inspect.isawaitable(value):  # pragma: no cover - defensive
        log.warning("tools.get for %s returned an awaitable; ignoring", name)
        return None
    return value


def tool_result_summary(result: ToolResult) -> str:
    if not result.ok:
        return result.error or "tool failed"
    output = result.output
    if output is None:
        return "ok"
    text = output if isinstance(output, str) else to_json(output)
    return text[:500]


async def execute_tool_call(
    tools: Any,
    tool_call: Any,
    approval_resolver: ApprovalResolver | None,
    workspace_root: Path | None,
) -> ToolResult:
    """Permission gate + execution. Sensitive without resolver => never runs."""
    name = tool_call.name
    arguments = tool_call.arguments if isinstance(tool_call.arguments, dict) else {}
    permission = tool_permission(tools, name)

    if permission == PermissionLevel.SENSITIVE.value and approval_resolver is None:
        # never silently run: the caller emits the tool_result frame
        return ToolResult(ok=False, error="approval required")

    resolver: Callable[[str, dict], Awaitable[bool]] | None = None
    if approval_resolver is not None:
        bound_name = name

        async def ask_approval(preview: str, args: dict, _name: str = bound_name) -> bool:
            return await approval_resolver(_name, preview, args or {})

        resolver = ask_approval

    ctx = ToolContext(
        workspace_root=str(workspace_root or Path.cwd()),
        actor="atlas",
        request_id=new_id("req"),
        ask_approval=resolver,
    )
    try:
        return await tools.execute(name, arguments, ctx)
    except Exception as exc:  # a tool blowing up must not kill the turn
        log.warning("tool %s failed: %s", name, exc)
        return ToolResult(ok=False, error=scrub_secrets(exc))


# ---------------------------------------------------------------------------
# the chat loop
# ---------------------------------------------------------------------------


async def _emit(on_event: EventSink | None, frame: dict) -> None:
    if on_event is None:
        return
    result = on_event(frame)
    if inspect.isawaitable(result):
        await result


def estimate_tokens(messages: list[ChatMessage]) -> int:
    total = 0
    for message in messages:
        content = message.content
        if isinstance(content, str):
            total += len(content) // 4
        else:
            total += len(to_json(content)) // 4
    return total + 8


async def open_stream(providers: Any, request: CompletionRequest) -> Any:
    """`providers.stream` may be an async-generator function or a coroutine
    returning an async iterator — normalize both."""
    result = providers.stream(request)
    if inspect.isawaitable(result):
        result = await result
    return result


async def run_chat(
    db: Database,
    providers: Any,
    router: Any,
    memory: Any,
    tools: Any,
    conversation_id: str | None,
    user_content: str,
    attachments: list | None = None,
    on_event: EventSink | None = None,
    approval_resolver: ApprovalResolver | None = None,
    cancel_event: Any = None,
    history_limit: int = DEFAULT_HISTORY_LIMIT,
    workspace_root: Path | None = None,
) -> dict:
    """Stream one chat turn end-to-end; returns the assistant message dict."""
    started = time.time()

    if conversation_id:
        conversation = await get_conversation(db, conversation_id)
        if conversation is None:
            raise ConversationNotFound(conversation_id)
        conv_id = conversation_id
    else:
        conv_id = await create_conversation(db)
    conversation = await get_conversation(db, conv_id) or {}

    user_text = user_content if isinstance(user_content, str) else str(user_content)
    await insert_message(db, conv_id, "user", user_text)

    # auto-title from the first user message, no LLM call
    if conversation.get("title", "New conversation") == "New conversation":
        await update_conversation(db, conv_id, title=auto_title(user_text))
    else:
        await update_conversation(db, conv_id)

    history = await get_messages(db, conv_id, limit=history_limit)
    llm_messages: list[ChatMessage] = [
        row_to_chat_message(row) for row in history if row.get("role") != "system"
    ]

    try:
        system_block = await memory.context_for(user_text)
    except Exception as exc:  # memory problems degrade, they don't kill the turn
        log.warning("memory.context_for failed: %s", exc)
        system_block = ""
    if system_block:
        llm_messages.insert(0, ChatMessage(role="system", content=system_block))

    decision = None
    message_id = new_id("msg")
    text_parts: list[str] = []
    all_text_parts: list[str] = []  # whole turn, for the persisted message
    reasoning_parts: list[str] = []
    executed_tool_calls: list[dict] = []
    usage = Usage()
    finish_reason = "stop"
    cancelled = False
    turn_error: str | None = None
    turn_tool_calls: list[dict] = []

    try:
        decision = await router.route(
            RouteRequest(
                task_type="chat", context_estimate=estimate_tokens(llm_messages)
            )
        )
        try:
            tool_schemas = tools.oai_schemas() if tools is not None else []
        except Exception as exc:
            log.warning("tools.oai_schemas failed: %s", exc)
            tool_schemas = []
        # Never offer tools to a model whose endpoint already rejected them:
        # an unsent tool schema is honest; a refused one degrades the turn.
        try:
            tools_flag = await db.model_flag(decision.model, "supports_tools")
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("model_flag lookup failed: %s", exc)
            tools_flag = None
        if tools_flag is False:
            log.info("model %s does not support tools; sending none", decision.model)
            tool_schemas = []

        await _emit(
            on_event,
            {"type": "start", "model": decision.model, "message_id": message_id},
        )

        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                finish_reason = "cancelled"
                break

            request = CompletionRequest(
                messages=list(llm_messages),
                model=decision.model,
                provider=decision.provider,
                tools=tool_schemas or None,
            )
            round_tool_calls: list[Any] = []
            stream = await open_stream(providers, request)
            async for chunk in stream:
                kind = getattr(chunk, "kind", None)
                if kind == "text":
                    text_parts.append(chunk.text or "")
                    all_text_parts.append(chunk.text or "")
                    await _emit(on_event, {"type": "delta", "text": chunk.text or ""})
                elif kind == "reasoning":
                    reasoning_parts.append(chunk.text or "")
                    await _emit(
                        on_event, {"type": "reasoning", "text": chunk.text or ""}
                    )
                elif kind == "tool_call" and chunk.tool_call is not None:
                    tc = chunk.tool_call
                    round_tool_calls.append(tc)
                    turn_tool_calls.append(
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                    )
                    await _emit(
                        on_event,
                        {
                            "type": "tool_call",
                            "tool": tc.name,
                            "arguments": tc.arguments,
                            "permission": tool_permission(tools, tc.name),
                        },
                    )
                elif kind == "usage" and chunk.usage is not None:
                    usage = chunk.usage
                    await _emit(
                        on_event,
                        {
                            "type": "usage",
                            "usage": {
                                "input_tokens": usage.input_tokens,
                                "output_tokens": usage.output_tokens,
                                "reasoning_tokens": usage.reasoning_tokens,
                            },
                        },
                    )
                elif kind == "error":
                    raise RuntimeError(chunk.error or "provider error")
                elif kind == "done" and chunk.usage is not None:
                    usage = chunk.usage

            if not round_tool_calls:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    finish_reason = "cancelled"
                break

            # persist in-context that the model asked for these tools
            llm_messages.append(
                ChatMessage(
                    role="assistant",
                    content="".join(text_parts),
                    tool_calls=[
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in round_tool_calls
                    ],
                )
            )
            text_parts.clear()

            for tc in round_tool_calls:
                result = await execute_tool_call(
                    tools, tc, approval_resolver, workspace_root
                )
                executed_tool_calls.append(
                    {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                )
                await _emit(
                    on_event,
                    {
                        "type": "tool_result",
                        "tool": tc.name,
                        "ok": bool(result.ok),
                        "summary": tool_result_summary(result),
                    },
                )
                llm_messages.append(
                    ChatMessage(
                        role="tool",
                        content=tool_result_summary(result),
                        tool_call_id=tc.id,
                    )
                )
            # loop: cancellation is checked between rounds
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                finish_reason = "cancelled"
                break
    except Exception as exc:
        finish_reason = "error"
        turn_error = scrub_secrets(exc)
        log.warning("chat turn failed: %s", turn_error)

    latency_ms = round((time.time() - started) * 1000, 2)
    assistant_text = "".join(all_text_parts)

    row = await insert_message(
        db,
        conv_id,
        "assistant",
        assistant_text,
        model=getattr(decision, "model", None),
        provider=getattr(decision, "provider", None),
        reasoning="".join(reasoning_parts) or None,
        tool_calls=executed_tool_calls or turn_tool_calls or None,
        tokens_in=usage.input_tokens,
        tokens_out=usage.output_tokens,
        latency_ms=latency_ms,
        status="cancelled" if cancelled else ("error" if turn_error else "ok"),
        error=turn_error,
    )
    assistant_row = await db.fetch_one("SELECT * FROM messages WHERE id = ?", (row,))

    if usage.input_tokens or usage.output_tokens:
        await _emit(
            on_event,
            {
                "type": "usage",
                "usage": {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "reasoning_tokens": usage.reasoning_tokens,
                },
            },
        )

    if turn_error is not None:
        await _emit(on_event, {"type": "error", "error": turn_error})

    await _emit(
        on_event,
        {"type": "done", "message_id": message_id, "finish_reason": finish_reason},
    )

    if turn_error is not None:
        raise ChatError(turn_error)
    return message_dict(assistant_row or {"id": row})