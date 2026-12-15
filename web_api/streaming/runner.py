"""Runs one turn in a worker thread and turns what happens into the events of a subscription.

The turn belongs to the server, not to the client: it runs to the end and commits its history
even if the stream is closed, and the conversation stays busy until then. A closed subscription
only stops collecting events.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from openai import OpenAI

from app import handle_query
from preferences import Resolution, resolve_preferences
from presenters.web import WebObserver
from presenters.web.observer import EVENT_ANSWER_DELTA, Emit
from turn import TurnResult
from web_lists import final_output

from ..archive.service import archive_turn, utc_now_iso
from ..archive.store import ArchiveStore
from ..conversations.store import Conversation, ConversationStore, Exchange, begin_turn, finish_turn
from ..schemas.events import (
    END,
    ERROR_INTERNAL,
    ERROR_NOT_SAVED,
    ERROR_REPLY_NOT_SAVED,
    ERROR_TURN_CANCELLED,
    ERROR_TURN_FAILED,
    EVENT_ERROR,
    EVENT_TURN_START,
    End,
    ErrorEvent,
    SseEvent,
    TurnStart,
)
from .events import EventPayload, final_events, final_lists
from .sse import drain

logger = logging.getLogger("web_api.streaming")


class TurnCancelled(BaseException):
    """Raised in the worker thread, at the next event of the turn, once a stop was requested. A
    `BaseException` on purpose: the observer calls of the bot swallow every `Exception`."""


class NotSaved(Exception):
    """The archive refused a write that had to happen before the client is told anything."""


@dataclass
class Subscription:
    """The events of one turn for the one client reading them. Used only in the loop thread,
    except `closed`, which the worker also reads to skip work nobody will see."""

    queue: asyncio.Queue[SseEvent | End] = field(default_factory=asyncio.Queue)
    closed: bool = False
    last_id: int = 0


def deliver(sub: Subscription, name: str, data: dict[str, Any]) -> None:
    """Queue an event; a closed subscription drops it, so the queue never grows for a gone client."""
    if sub.closed:
        return
    sub.last_id += 1
    sub.queue.put_nowait(SseEvent(sub.last_id, name, data))


def deliver_end(sub: Subscription) -> None:
    if not sub.closed:
        sub.queue.put_nowait(END)


def close_subscription(sub: Subscription) -> None:
    """The client is gone: empty the queue and ignore everything that comes next."""
    sub.closed = True
    while not sub.queue.empty():
        sub.queue.get_nowait()


def thread_emitter(
    loop: asyncio.AbstractEventLoop, sub: Subscription, streamed: list[str], cancel: threading.Event | None = None
) -> Emit:
    """The `emit` of the `WebObserver`, called from the worker thread. After a stop the next event
    raises `TurnCancelled`: it unwinds the bot (closing the model stream) instead of letting it run on."""

    def emit(name: str, data: dict[str, Any]) -> None:
        if cancel is not None and cancel.is_set():
            raise TurnCancelled
        if name == EVENT_ANSWER_DELTA:
            streamed.append(data["text"])
        if not sub.closed:
            loop.call_soon_threadsafe(deliver, sub, name, data)

    return emit


async def _run_turn(
    sub: Subscription,
    store: ConversationStore,
    conv: Conversation,
    turn_number: int,
    content: str,
    bot_app: dict[str, Any],
    client: OpenAI,
    resolution: Resolution,
    archive: ArchiveStore | None,
    turn_id: str | None = None,
) -> None:
    streamed: list[str] = []
    turn: TurnResult | None = None
    failure: EventPayload | None = None
    cancelled = False
    try:
        # The question is stored BEFORE the agent starts: a refused write stops the turn here.
        _save_question(archive, conv, content)
        if conv.cancel.is_set():  # a Stop that arrived before the turn started
            raise TurnCancelled
        start = TurnStart(
            conversation_id=conv.id,
            turn=turn_number,
            preferences=resolution.preferences.as_dict(),
            ignored_preferences=resolution.ignored,
        )
        deliver(sub, EVENT_TURN_START, start.model_dump())
        observer = WebObserver(thread_emitter(asyncio.get_running_loop(), sub, streamed, conv.cancel))
        turn = await asyncio.to_thread(
            handle_query, bot_app, content, conv.history, client, observer, final_output(), resolution.preferences,
            last_blocked=conv.last_blocked, result_sets=list(conv.result_sets),
        )
    except NotSaved:
        failure = (EVENT_ERROR, ErrorEvent(code=ERROR_NOT_SAVED, message="The message could not be saved.").model_dump())
    except TurnCancelled:
        cancelled = True
        failure = (EVENT_ERROR, ErrorEvent(code=ERROR_TURN_CANCELLED, message="The turn was stopped.").model_dump())
    except asyncio.CancelledError:
        failure = (EVENT_ERROR, ErrorEvent(code=ERROR_INTERNAL, message="The server is stopping.").model_dump())
        raise
    except Exception:
        failure = (EVENT_ERROR, ErrorEvent(code=ERROR_TURN_FAILED, message="The turn failed; try again.").model_dump())
    finally:
        # The one end of the turn: commit what the bot finished, free the conversation, then archive it
        # (before the stream closes, so that a client refreshing its list on `done` finds the chat).
        now = utc_now_iso()
        exchange: Exchange | None = (now, turn.query, turn.answer.strip()) if turn and not turn.blocked else None
        blocked = (turn.query, turn.answer.strip()) if turn and turn.blocked else None
        history = turn.history if turn else None
        if cancelled:
            # A stop keeps what was written: the user's message and the partial answer, marked as interrupted.
            partial = "".join(streamed).strip()
            exchange = (now, content, partial)
            history = [*conv.history, {"role": "user", "content": content}, {"role": "assistant", "content": partial}] if partial else list(conv.history)
        dropped = conv.user_saved and exchange is None  # the stored question has no answer: take it back
        committed = finish_turn(conv, history, time.monotonic(), exchange, blocked, interrupted=cancelled,
                                result_sets=turn.result_sets if turn and not cancelled else None)
        persisted = True
        if archive is not None and (dropped or (committed and exchange is not None)):
            persisted = archive_turn(archive, conv, now)  # a failed rollback is logged; the next write repairs it
        status = "cancelled" if cancelled else "completed" if turn else "failed"
        # What a late Stop returns: only what the archive holds. A blocked turn has no exchange there, so no text and no cards.
        kept = turn is not None and exchange is not None and not cancelled
        conv.last_turn = {
            "id": turn_id,
            "status": status,
            "persisted": persisted,
            "answer": turn.answer.strip() if kept else None,
            "lists": _cards_of(turn) if kept else [],
        }
        _close_stream(sub, turn, failure, "".join(streamed), persisted)


def _cards_of(turn: TurnResult | None) -> list[dict[str, Any]]:
    """The cards of a finished turn; a failure here must not stop the stream from closing."""
    try:
        return final_lists(turn) if turn is not None else []
    except Exception:
        logger.exception("cards of the turn could not be built")
        return []


def _save_question(archive: ArchiveStore | None, conv: Conversation, content: str) -> None:
    """Append the user's message to the transcript and write it; on failure take it back and raise `NotSaved`."""
    conv.transcript.append({"role": "user", "content": content, "created_at": utc_now_iso()})
    conv.user_saved = True
    if archive is not None and not archive_turn(archive, conv, utc_now_iso()):
        conv.transcript.pop()
        conv.user_saved = False
        raise NotSaved


def _close_stream(
    sub: Subscription, turn: TurnResult | None, failure: EventPayload | None, streamed: str, persisted: bool = True
) -> None:
    try:
        events = final_events(turn, streamed) if turn else [failure or (EVENT_ERROR, {"code": ERROR_INTERNAL, "message": ""})]
        if turn and not persisted:  # never announce `done` for an exchange the archive does not hold
            events = [*events[:-1], (EVENT_ERROR, ErrorEvent(code=ERROR_REPLY_NOT_SAVED, message="The reply could not be saved.").model_dump())]
    except Exception:
        events = [(EVENT_ERROR, ErrorEvent(code=ERROR_INTERNAL, message="The answer could not be sent.").model_dump())]
    for name, data in events:
        deliver(sub, name, data)
    deliver_end(sub)


def launch_turn(
    store: ConversationStore,
    conv: Conversation,
    content: str,
    bot_app: dict[str, Any],
    client: OpenAI,
    resolution: Resolution | None = None,
    archive: ArchiveStore | None = None,
    turn_id: str | None = None,
) -> Subscription:
    """Start the turn and return its events. Raises `TurnInProgress` if the conversation is busy.
    `resolution` holds the settings of this turn; without it every default applies."""
    turn_number = begin_turn(conv, time.monotonic())
    conv.turn_id = turn_id
    if turn_id and turn_id == conv.cancel_token:
        conv.cancel.set()  # the Stop reached the server before its turn
    sub = Subscription()
    task = asyncio.get_running_loop().create_task(
        _run_turn(sub, store, conv, turn_number, content, bot_app, client, resolution or resolve_preferences(None), archive, turn_id)
    )
    conv.task = task
    store.tasks.add(task)
    task.add_done_callback(store.tasks.discard)
    return sub


async def stream_events(sub: Subscription, heartbeat_seconds: float) -> AsyncIterator[str]:
    """The wire text of a turn. When the client leaves (the generator is closed or cancelled) the
    subscription is closed; the turn itself goes on."""
    try:
        async for text in drain(sub.queue, heartbeat_seconds):
            yield text
    finally:
        close_subscription(sub)
