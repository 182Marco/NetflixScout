"""The endpoints. Thin: they validate, call the store and the runner, and answer."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from openai import OpenAI
from preferences import Resolution, public_schema, resolve_preferences

from ..archive.store import ArchiveStore
from ..conversations.store import (
    ConversationStore,
    create_conversation,
    delete_conversation,
    get_conversation,
)
from ..readiness import check as check_readiness
from ..schemas.requests import CancelRequest, MessageRequest
from ..schemas.responses import ConversationCancelled, ConversationCreated, ConversationInfo
from ..settings import WebApiSettings
from ..streaming.runner import launch_turn, stream_events
from ..streaming.sse import SSE_HEADERS
from .errors import MessageTooLong

router = APIRouter()
logger = logging.getLogger("web_api.preferences")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class WebApiState:
    """What the endpoints share; built by the server at startup and kept in `app.state`."""

    settings: WebApiSettings
    store: ConversationStore
    archive: ArchiveStore
    bot_app: dict[str, Any]
    client: OpenAI


def _state(request: Request) -> WebApiState:
    state: WebApiState = request.app.state.web_api
    return state


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness only: the process answers. It says nothing about the data; use `/ready` for that."""
    return {"status": "ok"}


@router.get("/ready")
def ready(request: Request) -> JSONResponse:
    """Readiness: 200 only if every data dependency the configuration enables is usable (Qdrant collections with points,
    the cinema SQLite file). 503 otherwise, with each dependency's state and no addresses (web_api/readiness.py)."""
    ok, dependencies = check_readiness(_state(request).bot_app["config"])
    return JSONResponse(status_code=200 if ok else 503, content={"status": "ready" if ok else "not_ready", "dependencies": dependencies})


@router.get("/settings")
def read_settings() -> dict[str, Any]:
    """The public definition of the user settings (fields, options, defaults), nothing else."""
    return public_schema()


def _log_preference_issues(conversation_id: str, resolution: Resolution) -> None:
    """A preference problem never fails the request: it is logged and the default is used."""
    for issue in resolution.issues:
        logger.warning(
            "preference ignored: field=%s code=%s value=%s conversation=%s",
            issue.field,
            issue.code,
            issue.value,
            conversation_id,
        )


@router.post("/conversations", status_code=201)
def open_conversation(request: Request) -> ConversationCreated:
    conv = create_conversation(_state(request).store, time.monotonic(), now_iso())
    return ConversationCreated(conversation_id=conv.id, created_at=conv.created_at)


@router.get("/conversations/{conversation_id}")
def read_conversation(conversation_id: str, request: Request) -> ConversationInfo:
    conv = get_conversation(_state(request).store, conversation_id)
    return ConversationInfo(conversation_id=conv.id, busy=conv.busy, turns_completed=conv.turns_completed)


@router.delete("/conversations/{conversation_id}", status_code=204)
def close_conversation(conversation_id: str, request: Request) -> Response:
    delete_conversation(_state(request).store, conversation_id)
    return Response(status_code=204)


# A stop waits this long for the turn to reach its next event and commit; the client may answer later.
CANCEL_WAIT_SECONDS = 10


@router.post("/conversations/{conversation_id}/cancel")
async def cancel_turn(conversation_id: str, request: Request, body: CancelRequest | None = None) -> ConversationCancelled:
    """Stop the turn `body.turn_id` for real: the worker is unwound at its next event and the partial answer is
    committed (and archived) as interrupted. A Stop that arrives before its turn started is remembered and applied
    the moment the turn begins. Returns when the turn is over, or after `CANCEL_WAIT_SECONDS` with `busy: true`."""
    conv = get_conversation(_state(request).store, conversation_id)
    token = body.turn_id if body else None
    if token and token != conv.turn_id:
        conv.cancel_token = token  # its turn has not started yet
        return _cancel_result(conv, "pending")
    task = conv.task
    if conv.busy and task is not None:
        conv.cancel.set()
        await asyncio.wait({task}, timeout=CANCEL_WAIT_SECONDS)
        if conv.busy:
            return _cancel_result(conv, "pending")
    last = conv.last_turn
    if not last or last["id"] != conv.turn_id:
        return _cancel_result(conv, "none")
    completed = last["status"] == "completed"
    return _cancel_result(
        conv,
        last["status"],
        last["persisted"],
        last["answer"] if completed else None,
        last.get("lists", []) if completed else [],
    )


def _cancel_result(
    conv: Any, status: str, persisted: bool = True, answer: str | None = None, lists: list[dict[str, Any]] | None = None
) -> ConversationCancelled:
    status = status if status in ("cancelled", "completed", "pending") else "none"
    return ConversationCancelled(
        conversation_id=conv.id,
        status=status,
        persisted=persisted,
        answer=answer,
        lists=lists or [],
        busy=conv.busy,
        turns_completed=conv.turns_completed,
    )


@router.post("/conversations/{conversation_id}/messages")
async def send_message(conversation_id: str, body: MessageRequest, request: Request) -> StreamingResponse:
    state = _state(request)
    if len(body.content) > state.settings.max_message_chars:
        raise MessageTooLong()
    conv = get_conversation(state.store, conversation_id)
    resolution = resolve_preferences(body.preferences)
    _log_preference_issues(conversation_id, resolution)
    sub = launch_turn(state.store, conv, body.content, state.bot_app, state.client, resolution, state.archive, body.turn_id)
    return StreamingResponse(
        stream_events(sub, state.settings.heartbeat_seconds),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
