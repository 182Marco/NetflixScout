"""The archive on its own: SQLite file, text only, idempotent writes, the limit of chats, resume and delete.
Offline: a temporary file per test, no HTTP, no model."""
from __future__ import annotations

import pytest

from web_api.archive.service import archive_turn, delete_chat, resume_chat, utc_now_iso
from web_api.archive.store import ArchiveChatNotFound, ArchiveStore, make_title
from web_api.conversations.store import ConversationStore, TurnInProgress, create_conversation, finish_turn


def _transcript(*pairs: tuple[str, str], at: str = "2026-12-08T10:00:00.000001+00:00") -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for query, answer in pairs:
        out.append({"role": "user", "content": query, "created_at": at})
        out.append({"role": "assistant", "content": answer, "created_at": at})
    return out


def _chat_id(n: int) -> str:
    return f"{n:032x}"


@pytest.fixture
def archive(tmp_path):
    store = ArchiveStore(tmp_path / "archive.sqlite3", max_chats=50)
    yield store
    store.close()


def test_the_title_is_the_first_question_on_one_line_and_at_most_80_characters() -> None:
    transcript = _transcript(("  Film di\n  fantascienza   " + "x" * 100, "risposta"))

    title = make_title(transcript)

    assert title.startswith("Film di fantascienza x")
    assert len(title) == 80 and "\n" not in title


def test_a_saved_chat_lists_with_its_turns_and_its_messages_in_order(archive: ArchiveStore) -> None:
    chat = _chat_id(1)
    archive.save(chat, _transcript(("uno", "risposta uno"), ("due", "risposta due")), "2026-12-08T10:05:00.000000+00:00")

    (listed,) = archive.list_chats()
    detail = archive.get_chat(chat)

    assert (listed.chat_id, listed.title, listed.turns) == (chat, "uno", 2)
    assert [(m.seq, m.role, m.content) for m in detail.messages] == [
        (1, "user", "uno"),
        (2, "assistant", "risposta uno"),
        (3, "user", "due"),
        (4, "assistant", "risposta due"),
    ]


def test_saving_the_same_transcript_twice_does_not_duplicate_messages(archive: ArchiveStore) -> None:
    chat = _chat_id(1)
    transcript = _transcript(("uno", "risposta"))
    archive.save(chat, transcript, "2026-12-08T10:00:00.000000+00:00")
    archive.save(chat, transcript, "2026-12-08T10:01:00.000000+00:00")

    assert len(archive.get_chat(chat).messages) == 2
    assert archive.list_chats()[0].updated_at == "2026-12-08T10:01:00.000000+00:00"


def test_a_grown_transcript_adds_its_new_messages_and_keeps_the_title(archive: ArchiveStore) -> None:
    chat = _chat_id(1)
    archive.save(chat, _transcript(("prima", "a")), "2026-12-08T10:00:00.000000+00:00")
    archive.save(chat, _transcript(("prima", "a"), ("seconda", "b")), "2026-12-08T10:01:00.000000+00:00")

    detail = archive.get_chat(chat)
    assert detail.chat.title == "prima"
    assert detail.chat.turns == 2
    assert [m.content for m in detail.messages] == ["prima", "a", "seconda", "b"]


def test_the_archive_keeps_only_the_newest_chats_and_deletes_the_oldest(tmp_path) -> None:
    store = ArchiveStore(tmp_path / "archive.sqlite3", max_chats=50)
    for n in range(1, 52):
        store.save(_chat_id(n), _transcript((f"chat {n}", "ok")), f"2026-12-08T10:{n:02d}:00.000000+00:00")
    listed = {chat.chat_id for chat in store.list_chats()}
    store.close()

    assert len(listed) == 50
    assert _chat_id(1) not in listed  # the oldest one is gone
    assert _chat_id(51) in listed  # the newest one is kept


def test_a_chat_written_again_becomes_the_newest_and_so_is_not_the_one_trimmed(tmp_path) -> None:
    store = ArchiveStore(tmp_path / "archive.sqlite3", max_chats=2)
    store.save(_chat_id(1), _transcript(("a", "1")), "2026-12-08T10:00:00.000000+00:00")
    store.save(_chat_id(2), _transcript(("b", "2")), "2026-12-08T10:01:00.000000+00:00")
    store.save(_chat_id(1), _transcript(("a", "1"), ("again", "3")), "2026-12-08T10:02:00.000000+00:00")
    store.save(_chat_id(3), _transcript(("c", "4")), "2026-12-08T10:03:00.000000+00:00")
    listed = [chat.chat_id for chat in store.list_chats()]
    store.close()

    assert listed == [_chat_id(3), _chat_id(1)]


def test_deleting_a_chat_removes_its_messages(archive: ArchiveStore) -> None:
    chat = _chat_id(1)
    archive.save(chat, _transcript(("uno", "due")), "2026-12-08T10:00:00.000000+00:00")

    assert archive.delete(chat) is True
    assert archive.delete(chat) is False
    assert archive.get_chat(chat) is None
    # The cascade, checked on the table itself.
    assert archive._db.execute("SELECT COUNT(*) FROM archived_messages").fetchone()[0] == 0


def test_the_archive_survives_a_restart_of_the_process(tmp_path) -> None:
    path = tmp_path / "archive.sqlite3"
    first = ArchiveStore(path, max_chats=50)
    first.save(_chat_id(7), _transcript(("ricordami", "sì")), "2026-12-08T10:00:00.000000+00:00")
    first.close()

    second = ArchiveStore(path, max_chats=50)
    try:
        assert second.get_chat(_chat_id(7)).messages[0].content == "ricordami"
    finally:
        second.close()


def test_a_finished_turn_appends_the_raw_exchange_even_when_the_history_was_compacted() -> None:
    store = ConversationStore(ttl_seconds=3600, max_conversations=10)
    conv = create_conversation(store, 0.0, "t")
    conv.busy = True
    compacted = [{"role": "assistant", "content": "riassunto di tutto"}]

    committed = finish_turn(conv, compacted, 1.0, ("2026-12-08T10:00:00.000000+00:00", "domanda", "risposta"))

    assert committed is True
    assert conv.history == compacted  # the live history is the compacted one
    assert [m["content"] for m in conv.transcript] == ["domanda", "risposta"]  # the archive gets the raw text


def test_a_turn_that_is_not_committed_leaves_the_transcript_alone() -> None:
    store = ConversationStore(ttl_seconds=3600, max_conversations=10)
    conv = create_conversation(store, 0.0, "t")
    conv.busy = True

    committed = finish_turn(conv, None, 1.0, ("2026-12-08T10:00:00.000000+00:00", "domanda", "risposta"))

    assert committed is False and conv.transcript == []


def test_resume_brings_the_archived_chat_back_under_its_own_id_with_its_whole_history(archive: ArchiveStore) -> None:
    chat = _chat_id(3)
    archive.save(chat, _transcript(("uno", "r1"), ("due", "r2")), "2026-12-08T10:00:00.000000+00:00")
    store = ConversationStore(ttl_seconds=3600, max_conversations=10)

    conv, resumed = resume_chat(store, archive, chat, 1.0)
    again, resumed_again = resume_chat(store, archive, chat, 2.0)

    assert (conv.id, resumed, conv.turns_completed) == (chat, True, 2)
    assert conv.history == [
        {"role": "user", "content": "uno"},
        {"role": "assistant", "content": "r1"},
        {"role": "user", "content": "due"},
        {"role": "assistant", "content": "r2"},
    ]
    assert again is conv and resumed_again is False  # idempotent: nothing reset


def test_resuming_an_unknown_chat_is_not_found(archive: ArchiveStore) -> None:
    with pytest.raises(ArchiveChatNotFound):
        resume_chat(ConversationStore(ttl_seconds=3600, max_conversations=10), archive, _chat_id(99), 1.0)


def test_a_resumed_chat_keeps_growing_in_the_same_archive_row(archive: ArchiveStore) -> None:
    chat = _chat_id(4)
    archive.save(chat, _transcript(("uno", "r1")), "2026-12-08T10:00:00.000000+00:00")
    store = ConversationStore(ttl_seconds=3600, max_conversations=10)
    conv, _ = resume_chat(store, archive, chat, 1.0)

    conv.busy = True
    finish_turn(conv, conv.history, 2.0, ("2026-12-08T11:00:00.000000+00:00", "due", "r2"))
    archive_turn(archive, conv, "2026-12-08T11:00:00.000000+00:00")

    detail = archive.get_chat(chat)
    assert [m.content for m in detail.messages] == ["uno", "r1", "due", "r2"]
    assert len(archive.list_chats()) == 1


def test_deleting_a_busy_chat_is_refused_and_a_missing_one_is_not_found(archive: ArchiveStore) -> None:
    chat = _chat_id(5)
    archive.save(chat, _transcript(("uno", "r1")), "2026-12-08T10:00:00.000000+00:00")
    store = ConversationStore(ttl_seconds=3600, max_conversations=10)
    conv, _ = resume_chat(store, archive, chat, 1.0)
    conv.busy = True

    with pytest.raises(TurnInProgress):
        delete_chat(store, archive, chat)
    assert archive.get_chat(chat) is not None

    conv.busy = False
    delete_chat(store, archive, chat)
    assert archive.get_chat(chat) is None and chat not in store.conversations
    with pytest.raises(ArchiveChatNotFound):
        delete_chat(store, archive, chat)


def test_a_failing_write_is_logged_and_never_raised(archive: ArchiveStore, monkeypatch, caplog) -> None:
    store = ConversationStore(ttl_seconds=3600, max_conversations=10)
    conv = create_conversation(store, 0.0, "t")

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(archive, "save", broken)
    conv.transcript = _transcript(("uno", "r1"))
    archive_turn(archive, conv, utc_now_iso())  # must not raise

    assert "archive write failed" in caplog.text


def test_a_file_created_before_the_stop_button_gains_the_interrupted_column(tmp_path) -> None:
    import sqlite3

    path = tmp_path / "old.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE archived_chats (chat_id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, turns INTEGER NOT NULL);"
        "CREATE TABLE archived_messages (chat_id TEXT NOT NULL, seq INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (chat_id, seq));"
        "INSERT INTO archived_chats VALUES ('a'||'0'*31, 't', 'c', 'u', 1);"
        "INSERT INTO archived_messages VALUES ('a'||'0'*31, 1, 'user', 'q', 'c');"
    )
    db.commit()
    db.close()
    store = ArchiveStore(path, 50)
    chat_id = "a" + "0" * 31
    store.save(chat_id, [{"role": "user", "content": "q", "created_at": "c"}, {"role": "assistant", "content": "par", "created_at": "c", "interrupted": True}], "u2")
    detail = store.get_chat(chat_id)
    assert [(m.content, m.interrupted) for m in detail.messages] == [("q", False), ("par", True)]
    store.close()
