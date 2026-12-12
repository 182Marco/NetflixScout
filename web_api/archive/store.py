"""The archive of the conversations: text only, in one SQLite file, shared by everybody (demo).

One row per chat and one per message. A chat keeps the id of the live conversation it came from, so a chat
resumed after a restart is the same chat. Writes are whole transactions: the chat row, its missing messages
and the trim to the newest `max_chats`. Nothing here knows about turns, tools or the model.
"""
from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CHAT_ID_PATTERN = r"^[0-9a-f]{32}$"
TITLE_CHARS = 80

SCHEMA = """
CREATE TABLE IF NOT EXISTS archived_chats (
    chat_id    TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    turns      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS archived_chats_updated ON archived_chats(updated_at);
CREATE TABLE IF NOT EXISTS archived_messages (
    chat_id    TEXT NOT NULL REFERENCES archived_chats(chat_id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    interrupted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, seq)
);
"""

# Everything beyond the `max_chats` most recent chats (by `updated_at`, then insertion order).
TRIM = """
DELETE FROM archived_chats WHERE chat_id IN (
    SELECT chat_id FROM archived_chats ORDER BY updated_at DESC, rowid DESC LIMIT -1 OFFSET ?
)
"""


class ArchiveChatNotFound(Exception):
    pass


@dataclass(frozen=True)
class ArchivedChat:
    chat_id: str
    title: str
    created_at: str
    updated_at: str
    turns: int


@dataclass(frozen=True)
class ArchivedMessage:
    seq: int
    role: str
    content: str
    created_at: str
    interrupted: bool = False


@dataclass(frozen=True)
class ArchivedChatDetail:
    chat: ArchivedChat
    messages: tuple[ArchivedMessage, ...]


def make_title(transcript: Sequence[dict[str, Any]]) -> str:
    """The first user message, one line, at most `TITLE_CHARS` characters. No model call."""
    first = next((m["content"] for m in transcript if m["role"] == "user"), "")
    return re.sub(r"\s+", " ", first).strip()[:TITLE_CHARS]


def count_turns(transcript: Sequence[dict[str, Any]]) -> int:
    return sum(1 for m in transcript if m["role"] == "user")


class ArchiveStore:
    """The SQLite archive. One connection, guarded by a lock: the server writes from the event loop and
    reads from the same loop, the lock only makes that explicit."""

    def __init__(self, path: str | Path, max_chats: int) -> None:
        self.path = Path(path)
        self.max_chats = max_chats
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(SCHEMA)
        columns = {row["name"] for row in self._db.execute("PRAGMA table_info(archived_messages)")}
        if "interrupted" not in columns:  # file created before the stop button
            self._db.execute("ALTER TABLE archived_messages ADD COLUMN interrupted INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def save(self, chat_id: str, transcript: Sequence[dict[str, Any]], now: str) -> None:
        """Make the archive of a chat equal to `transcript`: create the chat if new, write every message
        (upsert on (chat, seq): idempotent), drop the ones beyond its end (a rolled-back question), then trim.
        An empty transcript removes the chat. Raises on any SQLite error: the transaction is rolled back."""
        if not transcript:
            with self._lock, self._transaction():
                self._db.execute("DELETE FROM archived_chats WHERE chat_id = ?", (chat_id,))
            return
        title = make_title(transcript)
        turns = count_turns(transcript)
        created_at = transcript[0]["created_at"]
        rows = [
            (chat_id, seq, message["role"], message["content"], message["created_at"], int(bool(message.get("interrupted"))))
            for seq, message in enumerate(transcript, start=1)
        ]
        with self._lock, self._transaction():
            self._db.execute(
                "INSERT INTO archived_chats (chat_id, title, created_at, updated_at, turns) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET updated_at = excluded.updated_at, turns = excluded.turns",
                (chat_id, title, created_at, now, turns),
            )
            self._db.executemany(
                "INSERT INTO archived_messages (chat_id, seq, role, content, created_at, interrupted) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(chat_id, seq) DO UPDATE SET role = excluded.role, content = excluded.content, "
                "created_at = excluded.created_at, interrupted = excluded.interrupted",
                rows,
            )
            self._db.execute("DELETE FROM archived_messages WHERE chat_id = ? AND seq > ?", (chat_id, len(rows)))
            self._db.execute(TRIM, (self.max_chats,))

    def list_chats(self) -> list[ArchivedChat]:
        with self._lock:
            rows = self._db.execute(
                "SELECT chat_id, title, created_at, updated_at, turns FROM archived_chats "
                "ORDER BY updated_at DESC, rowid DESC"
            ).fetchall()
        return [_chat(row) for row in rows]

    def get_chat(self, chat_id: str) -> ArchivedChatDetail | None:
        with self._lock:
            row = self._db.execute(
                "SELECT chat_id, title, created_at, updated_at, turns FROM archived_chats WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            if row is None:
                return None
            messages = self._db.execute(
                "SELECT seq, role, content, created_at, interrupted FROM archived_messages WHERE chat_id = ? ORDER BY seq",
                (chat_id,),
            ).fetchall()
        return ArchivedChatDetail(
            chat=_chat(row),
            messages=tuple(
                ArchivedMessage(
                    seq=m["seq"], role=m["role"], content=m["content"], created_at=m["created_at"], interrupted=bool(m["interrupted"])
                )
                for m in messages
            ),
        )

    def delete(self, chat_id: str) -> bool:
        with self._lock, self._transaction():
            cursor = self._db.execute("DELETE FROM archived_chats WHERE chat_id = ?", (chat_id,))
        return cursor.rowcount > 0


def _chat(row: sqlite3.Row) -> ArchivedChat:
    return ArchivedChat(
        chat_id=row["chat_id"],
        title=row["title"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        turns=row["turns"],
    )
