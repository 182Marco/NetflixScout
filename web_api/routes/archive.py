"""The archive endpoints. Thin, like the others. They are `async` on purpose: they run in the event loop
thread, the one that owns the conversation store, instead of in the thread pool."""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse

from ..archive.service import delete_chat, resume_chat
from ..archive.store import ArchiveChatNotFound, CHAT_ID_PATTERN
from ..schemas.archive import ChatDetail, ChatList, ChatMessage, ChatSummary, ConversationResumed
from .endpoints import WebApiState

router = APIRouter(prefix="/archive")

ChatId = Path(..., pattern=CHAT_ID_PATTERN)


def _state(request: Request) -> WebApiState:
    state: WebApiState = request.app.state.web_api
    return state


def _summary(chat: Any, live: bool) -> ChatSummary:
    return ChatSummary(
        chat_id=chat.chat_id,
        title=chat.title,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
        turns=chat.turns,
        live=live,
    )


@router.get("/chats")
async def list_chats(request: Request) -> ChatList:
    state = _state(request)
    chats = state.archive.list_chats()
    return ChatList(
        chats=[_summary(chat, chat.chat_id in state.store.conversations) for chat in chats],
        max_chats=state.archive.max_chats,
    )


@router.get("/chats/{chat_id}")
async def read_chat(request: Request, chat_id: str = ChatId) -> ChatDetail:
    state = _state(request)
    detail = state.archive.get_chat(chat_id)
    if detail is None:
        raise ArchiveChatNotFound(chat_id)
    return ChatDetail(
        **_summary(detail.chat, chat_id in state.store.conversations).model_dump(),
        messages=[
            ChatMessage(seq=m.seq, role=m.role, content=m.content, created_at=m.created_at, interrupted=m.interrupted)
            for m in detail.messages
        ],
    )


@router.post("/chats/{chat_id}/resume")
async def resume(request: Request, chat_id: str = ChatId) -> JSONResponse:
    state = _state(request)
    conv, resumed = resume_chat(state.store, state.archive, chat_id, time.monotonic())
    body = ConversationResumed(conversation_id=conv.id, turns_completed=conv.turns_completed, resumed=resumed)
    return JSONResponse(status_code=201 if resumed else 200, content=body.model_dump())


@router.delete("/chats/{chat_id}", status_code=204)
async def remove_chat(request: Request, chat_id: str = ChatId) -> Response:
    state = _state(request)
    delete_chat(state.store, state.archive, chat_id)
    return Response(status_code=204)
