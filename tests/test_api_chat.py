"""ATLAS chat routes: REST chat, WebSocket streaming, tool calls, approvals.

Fakes are imported from test_api_core (same seam-free contract); the real app
boots through lifespan via its api fixture.
"""
from __future__ import annotations

import time

import pytest
from starlette.websockets import WebSocketDisconnect

from atlas.api.chat_service import create_conversation, run_chat
from atlas.contracts import (
    CompletionChunk,
    ToolCall,
    Usage,
)
from atlas.core.db import Database
from tests.test_api_core import (
    MODEL,
    FakeMemory,
    FakeProviders,
    FakeRouter,
    FakeTools,
    api,  # the lifespan-with-fakes fixture
)


def _collect(ws, until: str) -> list[dict]:
    """Read frames until one of type `until` arrives; return them all."""
    frames: list[dict] = []
    deadline = time.time() + 10
    while time.time() < deadline:
        frame = ws.receive_json()
        frames.append(frame)
        if frame.get("type") == until:
            break
    else:  # pragma: no cover - only on hang
        raise AssertionError(f"never saw frame {until!r}: {frames}")
    return frames


# ---------------------------------------------------------------------------
# REST chat
# ---------------------------------------------------------------------------


def test_rest_chat_persists_user_and_assistant(api):
    api.providers._scripts = [
        [
            CompletionChunk(kind="text", text="Hello there. "),
            CompletionChunk(kind="text", text="General Kenobi."),
            CompletionChunk(kind="usage", usage=Usage(input_tokens=11, output_tokens=5)),
            CompletionChunk(kind="done"),
        ]
    ]
    resp = api.client.post("/api/chat", json={"content": "hello"})
    assert resp.status_code == 200
    assistant = resp.json()
    assert assistant["role"] == "assistant"
    assert assistant["content"] == "Hello there. General Kenobi."
    assert assistant["model"] == MODEL
    assert assistant["provider"] == "fakeprov"
    assert assistant["tokens_in"] == 11
    assert assistant["tokens_out"] == 5
    assert assistant["status"] == "ok"
    conversation_id = assistant["conversation_id"]

    messages = api.client.get(
        f"/api/conversations/{conversation_id}/messages"
    ).json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "hello"

    detail = api.client.get(f"/api/conversations/{conversation_id}").json()
    assert detail["title"] == "hello"  # auto-titled from the first user message

    # routing + streaming went through the fake seams
    assert api.router.routed
    assert len(api.providers.requests) == 1
    sent = api.providers.requests[0]
    assert sent.model == MODEL
    assert sent.tools  # tool schemas handed to the provider


def test_rest_chat_unknown_conversation_404(api):
    resp = api.client.post(
        "/api/chat", json={"conversation_id": "conv_missing", "content": "hi"}
    )
    assert resp.status_code == 404
    assert "detail" in resp.json()


def test_rest_chat_sensitive_tool_not_run(api):
    api.providers._scripts = [
        [
            CompletionChunk(
                kind="tool_call",
                tool_call=ToolCall(
                    id="tc1", name="danger.write", arguments={"path": "/etc/passwd"}
                ),
            ),
            CompletionChunk(
                kind="done", usage=Usage(input_tokens=4, output_tokens=1)
            ),
        ],
        [CompletionChunk(kind="text", text="stopped"), CompletionChunk(kind="done")],
    ]
    resp = api.client.post("/api/chat", json={"content": "write to /etc"})
    assert resp.status_code == 200
    assert resp.json()["content"] == "stopped"
    assert api.tools.danger.calls == []  # never silently run
    assert api.tools.executions == []


# ---------------------------------------------------------------------------
# WebSocket chat
# ---------------------------------------------------------------------------


def test_ws_chat_streams_tool_rounds(api):
    api.providers._scripts = [
        [
            CompletionChunk(kind="text", text="Working "),
            CompletionChunk(
                kind="tool_call",
                tool_call=ToolCall(id="tc1", name="echo", arguments={"text": "hi"}),
            ),
            CompletionChunk(kind="done"),
        ],
        [
            CompletionChunk(kind="reasoning", text="thinking"),
            CompletionChunk(kind="text", text="done."),
            CompletionChunk(kind="usage", usage=Usage(input_tokens=2, output_tokens=3)),
            CompletionChunk(kind="done"),
        ],
    ]
    conversation = api.client.post("/api/conversations", json={}).json()
    with api.client.websocket_connect(f"/ws/chat/{conversation['id']}") as ws:
        ws.send_json({"type": "message", "content": "please echo hi"})
        frames = _collect(ws, "done")

    kinds = [f["type"] for f in frames]
    assert kinds[0] == "start"
    assert frames[0]["model"] == MODEL
    assert "message_id" in frames[0]
    assert "delta" in kinds
    assert "tool_call" in kinds
    assert "tool_result" in kinds
    assert "usage" in kinds
    assert kinds[-1] == "done"
    assert frames[-1]["finish_reason"] == "stop"

    tool_call = next(f for f in frames if f["type"] == "tool_call")
    assert tool_call["tool"] == "echo"
    assert tool_call["arguments"] == {"text": "hi"}
    assert tool_call["permission"] == "auto"

    tool_result = next(f for f in frames if f["type"] == "tool_result")
    assert tool_result["ok"] is True
    assert "echo:hi" in tool_result["summary"]

    # two provider rounds: the tool result is fed back for round two
    assert len(api.providers.requests) == 2
    roles = [m.role for m in api.providers.requests[1].messages]
    assert "tool" in roles
    assert api.tools.echo.calls == [{"text": "hi"}]
    assert api.tools.executions[0][2].actor == "atlas"

    messages = api.client.get(
        f"/api/conversations/{conversation['id']}/messages"
    ).json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "Working done."

    detail = api.client.get(f"/api/conversations/{conversation['id']}").json()
    assert detail["title"] == "please echo hi"


def test_ws_chat_approval_required_then_approved(api):
    api.providers._scripts = [
        [
            CompletionChunk(
                kind="tool_call",
                tool_call=ToolCall(
                    id="tc1", name="danger.write", arguments={"path": "/tmp/x"}
                ),
            ),
            CompletionChunk(kind="done"),
        ],
        [CompletionChunk(kind="text", text="wrote it"), CompletionChunk(kind="done")],
    ]
    conversation = api.client.post("/api/conversations", json={}).json()
    with api.client.websocket_connect(f"/ws/chat/{conversation['id']}") as ws:
        ws.send_json({"type": "message", "content": "write /tmp/x"})
        frames = _collect(ws, "approval_required")
        approval = frames[-1]
        assert approval["tool"] == "danger.write"
        assert approval["preview"]
        approval_id = approval["approval_id"]

        # a pending approval is visible over REST too
        pending = api.client.get("/api/approvals").json()
        assert [p["approval_id"] for p in pending] == [approval_id]

        ws.send_json(
            {"type": "approve", "approval_id": approval_id, "approved": True}
        )
        rest = _collect(ws, "done")

    tail = [f["type"] for f in rest]
    assert "tool_result" in tail
    result = next(f for f in rest if f["type"] == "tool_result")
    assert result["ok"] is True
    assert rest[-1]["finish_reason"] == "stop"
    assert api.tools.danger.calls == [{"path": "/tmp/x"}]


def test_ws_chat_approval_denied_stops_tool(api):
    api.providers._scripts = [
        [
            CompletionChunk(
                kind="tool_call",
                tool_call=ToolCall(
                    id="tc1", name="danger.write", arguments={"path": "/tmp/y"}
                ),
            ),
            CompletionChunk(kind="done"),
        ],
        [CompletionChunk(kind="text", text="denied"), CompletionChunk(kind="done")],
    ]
    conversation = api.client.post("/api/conversations", json={}).json()
    with api.client.websocket_connect(f"/ws/chat/{conversation['id']}") as ws:
        ws.send_json({"type": "message", "content": "write /tmp/y"})
        frames = _collect(ws, "approval_required")
        ws.send_json(
            {
                "type": "approve",
                "approval_id": frames[-1]["approval_id"],
                "approved": False,
            }
        )
        rest = _collect(ws, "done")

    result = next(f for f in rest if f["type"] == "tool_result")
    assert result["ok"] is False
    assert api.tools.danger.calls == []


def test_ws_unknown_conversation_closes(api):
    with pytest.raises(WebSocketDisconnect):
        with api.client.websocket_connect("/ws/chat/conv_missing") as ws:
            ws.receive_json()


def test_ws_cancel_stops_loop_between_rounds(api):
    api.providers.pause = True  # give the client time to send `cancel`
    api.providers._scripts = [
        [
            CompletionChunk(kind="text", text="one "),
            CompletionChunk(
                kind="tool_call",
                tool_call=ToolCall(id="tc1", name="echo", arguments={"text": "a"}),
            ),
            CompletionChunk(kind="done"),
        ],
        [CompletionChunk(kind="text", text="two"), CompletionChunk(kind="done")],
    ]
    conversation = api.client.post("/api/conversations", json={}).json()
    with api.client.websocket_connect(f"/ws/chat/{conversation['id']}") as ws:
        ws.send_json({"type": "message", "content": "loop forever"})
        _collect(ws, "tool_call")
        ws.send_json({"type": "cancel"})
        rest = _collect(ws, "done")

    assert rest[-1]["finish_reason"] == "cancelled"
    assert len(api.providers.requests) == 1  # the second round never ran


def test_ws_error_frame_keeps_socket_open(api):
    class ExplodingRouter:
        async def route(self, req):
            raise RuntimeError("router exploded")

        async def report_failure(self, model_id, error):
            return None

        async def report_success(self, model_id, latency_ms):
            return None

    original = api.app.state.atlas.router
    api.app.state.atlas.router = ExplodingRouter()
    try:
        conversation = api.client.post("/api/conversations", json={}).json()
        with api.client.websocket_connect(f"/ws/chat/{conversation['id']}") as ws:
            ws.send_json({"type": "message", "content": "boom"})
            frames = _collect(ws, "error")
            assert frames[-1]["error"]
            assert "router exploded" in frames[-1]["error"]
            done = _collect(ws, "done")
            assert done[-1]["finish_reason"] == "error"
            # the socket stays usable after the error frames
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}
    finally:
        api.app.state.atlas.router = original


# ---------------------------------------------------------------------------
# chat engine, direct (async, fakes only)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_chat_approval_resolver_allows_sensitive(tmp_path):
    db = await Database(tmp_path / "chat.db").connect()
    conversation_id = await create_conversation(db)
    providers = FakeProviders(
        scripts=[
            [
                CompletionChunk(
                    kind="tool_call",
                    tool_call=ToolCall(
                        id="tc1", name="danger.write", arguments={"path": "/tmp/z"}
                    ),
                ),
                CompletionChunk(
                    kind="done", usage=Usage(input_tokens=1, output_tokens=1)
                ),
            ],
            [
                CompletionChunk(kind="text", text="approved"),
                CompletionChunk(kind="done"),
            ],
        ]
    )
    tools = FakeTools()
    frames: list[dict] = []

    async def resolver(tool: str, preview: str, arguments: dict) -> bool:
        frames.append({"tool": tool, "preview": preview})
        return tool == "danger.write"

    assistant = await run_chat(
        db,
        providers,
        FakeRouter(),
        FakeMemory(),
        tools,
        conversation_id,
        "write /tmp/z",
        approval_resolver=resolver,
    )
    assert frames[0]["tool"] == "danger.write"
    assert tools.danger.calls == [{"path": "/tmp/z"}]
    assert assistant["content"] == "approved"
    await db.close()