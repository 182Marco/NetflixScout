"""Conversations in memory: the history of each and whether a turn is running.

Every function here runs in the event loop thread and never awaits, so a check followed by a
change (`begin_turn`) cannot be interleaved with another request. The turn worker thread never
touches the store: it gets a history and returns the new one, and the loop commits it.
"""
from __future__ import annotations

import asyncio
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

from turn import ResultSet

History = list[dict[str, str]]
# One finished exchange for the archive: (created_at, user text, final answer text).
Exchange = tuple[str, str, str]


class ConversationNotFound(Exception):
    pass


class TurnInProgress(Exception):
    pass


@dataclass
class Conversation:
    id: str
    created_at: str
    last_used: float
    history: History = field(default_factory=list)
    busy: bool = False
    turns_completed: int = 0
    # The raw, never compacted exchanges: role, content, created_at. The archive is written from it.
    transcript: list[dict[str, Any]] = field(default_factory=list)
    # The last turn the classifier blocked (query, refusal), shown to the classifier only; never in history.
    last_blocked: tuple[str, str] | None = None
    # The lists shown so far (newest last, at most 4; see `result_sets.py`), for "among these". Not part of the history text; replaced only with a committed turn.
    result_sets: list[ResultSet] = field(default_factory=list)
    # Stop: set by `POST /conversations/{id}/cancel`, read by the turn worker thread (`streaming/runner.py`).
    cancel: threading.Event = field(default_factory=threading.Event)
    # The task of the running turn, so that a cancel can wait for its commit.
    task: asyncio.Task[None] | None = None
    # Client token of the running (or last) turn, and of a Stop that arrived before its turn started.
    turn_id: str | None = None
    cancel_token: str | None = None
    # The user's message of the running turn is already in `transcript` (and in the archive).
    user_saved: bool = False
    # How the last turn ended: {id, status: completed | cancelled | failed, persisted, answer}.
    last_turn: dict[str, Any] | None = None


@dataclass
class ConversationStore:
    ttl_seconds: float
    max_conversations: int
    conversations: dict[str, Conversation] = field(default_factory=dict)
    # Strong references to the running turn tasks (the loop keeps only weak ones).
    tasks: set[asyncio.Task[None]] = field(default_factory=set)


def evict(store: ConversationStore, now: float) -> None:
    """Drop idle conversations unused for the TTL, then the least recently used idle ones while the
    store is over its size. A conversation with a running turn is never dropped."""
    idle = [c for c in store.conversations.values() if not c.busy]
    for conv in idle:
        if now - conv.last_used > store.ttl_seconds:
            del store.conversations[conv.id]
    idle = sorted((c for c in store.conversations.values() if not c.busy), key=lambda c: c.last_used)
    while len(store.conversations) >= store.max_conversations and idle:
        del store.conversations[idle.pop(0).id]


def create_conversation(store: ConversationStore, now: float, created_at: str) -> Conversation:
    evict(store, now)
    conv = Conversation(id=uuid.uuid4().hex, created_at=created_at, last_used=now)
    store.conversations[conv.id] = conv
    return conv


def get_conversation(store: ConversationStore, conversation_id: str) -> Conversation:
    conv = store.conversations.get(conversation_id)
    if conv is None:
        raise ConversationNotFound(conversation_id)
    return conv


def begin_turn(conv: Conversation, now: float) -> int:
    """Mark the conversation busy and return the number of the turn (1-based)."""
    if conv.busy:
        raise TurnInProgress(conv.id)
    conv.busy = True
    conv.cancel.clear()
    conv.last_used = now
    return conv.turns_completed + 1


def finish_turn(
    conv: Conversation,
    history: History | None,
    now: float,
    exchange: Exchange | None = None,
    blocked: tuple[str, str] | None = None,
    interrupted: bool = False,
    result_sets: list[ResultSet] | None = None,
) -> bool:
    """The one place that ends a turn: commit `history` (None: leave it as it was) and free the
    conversation. `exchange` (the raw user text and the final answer) is appended to the transcript
    only together with a committed history. Called when the work is really over, whether or not a
    client is still listening. `interrupted`: the answer in `exchange` is the part written before a stop.
    Returns whether the history was committed."""
    committed = history is not None
    if history is not None:
        conv.history = history
        conv.last_blocked = blocked
        if result_sets is not None:
            conv.result_sets = list(result_sets)
        conv.turns_completed += 1
        if exchange is not None:
            created_at, query, answer = exchange
            if not conv.user_saved:
                conv.transcript.append({"role": "user", "content": query, "created_at": created_at})
            conv.transcript.append(
                {"role": "assistant", "content": answer, "created_at": created_at, **({"interrupted": True} if interrupted else {})}
            )
    if conv.user_saved and (not committed or exchange is None):
        conv.transcript.pop()  # a failed or blocked turn leaves no orphan question
    conv.user_saved = False
    conv.busy = False
    conv.last_used = now
    return committed


def delete_conversation(store: ConversationStore, conversation_id: str) -> None:
    conv = get_conversation(store, conversation_id)
    if conv.busy:
        raise TurnInProgress(conv.id)
    del store.conversations[conversation_id]
