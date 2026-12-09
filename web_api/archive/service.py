"""Joins the archive to the live conversations: resume a chat under its own id, delete it everywhere,
and write a finished turn. The archive never depends on the routes; the runner calls `archive_turn`."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from ..conversations.store import Conversation, ConversationStore, TurnInProgress, evict
from .store import ArchiveChatNotFound, ArchiveStore

logger = logging.getLogger("web_api.archive")


def utc_now_iso() -> str:
    """Microseconds, so that the newest chats keep their order when several turns end in one second."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def resume_chat(store: ConversationStore, archive: ArchiveStore, chat_id: str, now: float) -> tuple[Conversation, bool]:
    """Make the archived chat `chat_id` live again under the same id, with its whole history.
    Idempotent: a live chat is returned untouched. Returns (conversation, resumed)."""
    live = store.conversations.get(chat_id)
    if live is not None:
        live.last_used = now
        return live, False
    detail = archive.get_chat(chat_id)
    if detail is None:
        raise ArchiveChatNotFound(chat_id)
    evict(store, now)
    transcript = [
        {"role": message.role, "content": message.content, "created_at": message.created_at, **({"interrupted": True} if message.interrupted else {})}
        for message in detail.messages
    ]
    conv = Conversation(
        id=chat_id,
        created_at=detail.chat.created_at,
        last_used=now,
        # an answer stopped before its first word is empty: the model never sees empty messages
        history=[{"role": m["role"], "content": m["content"]} for m in transcript if m["content"]],
        turns_completed=detail.chat.turns,
        transcript=transcript,
    )
    store.conversations[chat_id] = conv
    return conv, True


def delete_chat(store: ConversationStore, archive: ArchiveStore, chat_id: str) -> None:
    """Remove the chat from the archive and from memory, so the next turn cannot bring it back.
    A chat with a turn running is not touched."""
    live = store.conversations.get(chat_id)
    if live is not None and live.busy:
        raise TurnInProgress(chat_id)
    existed = archive.delete(chat_id)
    if live is not None:
        del store.conversations[chat_id]
    elif not existed:
        raise ArchiveChatNotFound(chat_id)


def archive_turn(archive: ArchiveStore, conv: Conversation, now: str) -> bool:
    """Write the whole transcript of `conv`. Never raises: a failure is logged and returned as False, so the
    caller decides what to tell the client. The transcript stays in memory, and the next write repairs the file."""
    try:
        archive.save(conv.id, conv.transcript, now)
    except Exception:
        logger.exception("archive write failed: chat=%s", conv.id)
        return False
    return True
