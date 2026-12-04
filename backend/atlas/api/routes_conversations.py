"""Conversation + message routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from atlas.api.chat_service import (
    conversation_dict,
    create_conversation,
    delete_conversation,
    get_conversation,
    get_messages,
    list_conversations,
    message_dict,
    update_conversation,
)
from atlas.api.deps import StateDep, not_found

router = APIRouter(tags=["conversations"])


class ConversationCreate(BaseModel):
    title: str | None = None
    metadata: dict = Field(default_factory=dict)


class ConversationPatch(BaseModel):
    title: str | None = None
    pinned: bool | None = None


@router.get("/api/conversations")
async def conversations_list(state: StateDep) -> list[dict]:
    return await list_conversations(state.db)


@router.post("/api/conversations", status_code=201)
async def conversations_create(body: ConversationCreate, state: StateDep) -> dict:
    conversation_id = await create_conversation(
        state.db, title=body.title or "New conversation", metadata=body.metadata
    )
    row = await get_conversation(state.db, conversation_id)
    return conversation_dict(row or {}, 0)


@router.get("/api/conversations/{conversation_id}")
async def conversation_detail(
    conversation_id: str, state: StateDep
) -> dict:
    row = await get_conversation(state.db, conversation_id)
    if row is None:
        raise not_found("conversation", conversation_id)
    messages = await get_messages(state.db, conversation_id)
    payload = conversation_dict(row, len(messages))
    payload["messages"] = [message_dict(m) for m in messages]
    return payload


@router.delete("/api/conversations/{conversation_id}")
async def conversation_delete(conversation_id: str, state: StateDep) -> dict:
    row = await get_conversation(state.db, conversation_id)
    if row is None:
        raise not_found("conversation", conversation_id)
    await delete_conversation(state.db, conversation_id)
    return {"status": "deleted", "id": conversation_id}


@router.patch("/api/conversations/{conversation_id}")
async def conversation_patch(
    conversation_id: str, body: ConversationPatch, state: StateDep
) -> dict:
    row = await get_conversation(state.db, conversation_id)
    if row is None:
        raise not_found("conversation", conversation_id)
    fields: dict[str, Any] = {}
    if body.title is not None:
        fields["title"] = body.title
    if body.pinned is not None:
        fields["pinned"] = 1 if body.pinned else 0
    if fields:
        await update_conversation(state.db, conversation_id, **fields)
    else:
        await update_conversation(state.db, conversation_id)
    row = await get_conversation(state.db, conversation_id)
    messages = await get_messages(state.db, conversation_id)
    return conversation_dict(row or {}, len(messages))


@router.get("/api/conversations/{conversation_id}/messages")
async def conversation_messages(
    conversation_id: str,
    state: StateDep,
    limit: int | None = Query(default=None, ge=1, le=1000),
) -> list[dict]:
    row = await get_conversation(state.db, conversation_id)
    if row is None:
        raise not_found("conversation", conversation_id)
    messages = await get_messages(state.db, conversation_id, limit=limit)
    return [message_dict(m) for m in messages]


__all__ = ["router"]