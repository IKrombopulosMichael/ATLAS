"""Chat routes: REST POST /api/chat and the WebSocket stream /ws/chat/{id}."""
from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from atlas.api.bootstrap import AppState
from atlas.api.chat_service import (
    APPROVAL_TIMEOUT_SECONDS,
    ChatError,
    ConversationNotFound,
    get_conversation,
    new_id,
    run_chat,
)
from atlas.api.deps import StateDep, not_found, scrub_secrets
from atlas.core.logging import get_logger

log = get_logger("api.routes_chat")
router = APIRouter(tags=["chat"])

WS_NO_SUCH_CONVERSATION = 4404


class ChatRequest(BaseModel):
    conversation_id: str | None = None
    content: str = Field(min_length=0)
    attachments: list[dict] = Field(default_factory=list)


@router.post("/api/chat")
async def chat_rest(body: ChatRequest, state: StateDep) -> dict:
    """Non-streaming chat. Sensitive tools are NOT auto-approved here:
    they come back as failed tool results."""
    try:
        return await run_chat(
            state.db,
            state.providers,
            state.router,
            state.memory,
            state.tools,
            body.conversation_id,
            body.content,
            attachments=body.attachments,
            approval_resolver=None,
            history_limit=state.settings.history_limit_default,
            workspace_root=state.settings.workspace_root,
        )
    except ConversationNotFound as exc:
        raise not_found("conversation", exc.conversation_id) from None


@router.websocket("/ws/chat/{conversation_id}")
async def chat_ws(websocket: WebSocket, conversation_id: str) -> None:
    state: AppState = websocket.app.state.atlas
    settings = state.settings

    conversation = await get_conversation(state.db, conversation_id)
    if conversation is None:
        # reject unknown conversations instead of streaming into a void
        await websocket.close(code=WS_NO_SUCH_CONVERSATION)
        return
    await websocket.accept()

    loop = asyncio.get_running_loop()
    cancel_event = asyncio.Event()
    chat_task: asyncio.Task | None = None

    async def send_frame(frame: dict) -> None:
        await websocket.send_json(frame)

    async def approval_resolver(tool: str, preview: str, arguments: dict) -> bool:
        """Ask the client; 120 s silence = deny (never silently run)."""
        approval_id = new_id("apr")
        future: asyncio.Future[bool] = loop.create_future()
        state.approvals.add(approval_id, tool, preview, arguments, future)
        await send_frame(
            {
                "type": "approval_required",
                "approval_id": approval_id,
                "tool": tool,
                "preview": preview,
            }
        )
        try:
            approved = await asyncio.wait_for(
                future, timeout=APPROVAL_TIMEOUT_SECONDS
            )
        except (asyncio.TimeoutError, TimeoutError):
            approved = False
        finally:
            state.approvals.remove(approval_id)
        return bool(approved)

    async def handle_message(content: str, attachments: list) -> None:
        try:
            await run_chat(
                state.db,
                state.providers,
                state.router,
                state.memory,
                state.tools,
                conversation_id,
                content,
                attachments=attachments,
                on_event=send_frame,
                approval_resolver=approval_resolver,
                cancel_event=cancel_event,
                history_limit=settings.history_limit_default,
                workspace_root=settings.workspace_root,
            )
        except asyncio.CancelledError:
            raise
        except ChatError as exc:
            if not exc.frame_sent:
                with contextlib.suppress(Exception):
                    await send_frame({"type": "error", "error": scrub_secrets(exc)})
        except Exception as exc:  # never drop the socket on one bad turn
            log.warning("ws chat turn failed: %s", exc)
            with contextlib.suppress(Exception):
                await send_frame({"type": "error", "error": scrub_secrets(exc)})

    try:
        while True:
            frame = await websocket.receive_json()
            frame_type = frame.get("type") if isinstance(frame, dict) else None
            if frame_type == "message":
                if chat_task is not None and not chat_task.done():
                    await send_frame(
                        {"type": "error", "error": "a chat turn is already running"}
                    )
                    continue
                cancel_event.clear()
                content = frame.get("content") or ""
                attachments = frame.get("attachments") or []
                if not isinstance(attachments, list):
                    attachments = []
                chat_task = asyncio.create_task(handle_message(content, attachments))
            elif frame_type == "cancel":
                cancel_event.set()
            elif frame_type == "approve":
                approval_id = frame.get("approval_id")
                if approval_id:
                    state.approvals.resolve(approval_id, bool(frame.get("approved")))
            elif frame_type == "ping":
                await send_frame({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        cancel_event.set()
        if chat_task is not None and not chat_task.done():
            chat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await chat_task


__all__ = ["router"]