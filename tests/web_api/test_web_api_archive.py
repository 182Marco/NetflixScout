"""The archive over HTTP, end to end on a fake bot (no model call, no network): a finished turn is archived,
a chat resumes under its own id after a restart, a blocked or failed turn leaves nothing, delete works."""
from __future__ import annotations

import app as app_module
import pytest
from web_api_support import FakeOrchestrator, make_client, parse_sse
from web_lists_support import ANSWER

from web_api.archive.store import ArchiveStore


@pytest.fixture(autouse=True)
def cinema(monkeypatch):
    monkeypatch.setattr(app_module, "classify_query_domain", lambda q, history=None: {"is_cinema": True, "language": "it"})


def _open(client) -> str:
    response = client.post("/conversations")
    assert response.status_code == 201
    return response.json()["conversation_id"]


def _send(client, conversation_id: str, content: str) -> list:
    response = client.post(f"/conversations/{conversation_id}/messages", json={"content": content})
    assert response.status_code == 200
    return parse_sse(response.text)


def _names(events) -> list[str]:
    return [name for _, name, _ in events]


def test_a_finished_turn_is_archived_and_listed_as_live() -> None:
    with make_client(FakeOrchestrator()) as client:
        chat = _open(client)
        events = _send(client, chat, "film di Nolan")
        listing = client.get("/archive/chats").json()
        detail = client.get(f"/archive/chats/{chat}").json()

    assert _names(events)[-1] == "done"
    (summary,) = listing["chats"]
    assert summary == {**summary, "chat_id": chat, "title": "film di Nolan", "turns": 1, "live": True}
    assert listing["max_chats"] == 50
    assert [(m["seq"], m["role"], m["content"]) for m in detail["messages"]] == [
        (1, "user", "film di Nolan"),
        (2, "assistant", ANSWER.strip()),
    ]


def test_the_archive_holds_text_only_not_steps_or_lists() -> None:
    with make_client(FakeOrchestrator()) as client:
        chat = _open(client)
        _send(client, chat, "film di Nolan")
        detail = client.get(f"/archive/chats/{chat}").json()

    assert set(detail["messages"][0]) == {"seq", "role", "content", "created_at", "interrupted"}
    assert "step" not in str(detail) and "tmdb" not in str(detail).lower()


def test_a_blocked_turn_is_not_archived(monkeypatch) -> None:
    monkeypatch.setattr(app_module, "classify_query_domain", lambda q, history=None: {"is_cinema": False, "language": "it", "block_reply": "No."})
    with make_client(FakeOrchestrator()) as client:
        _send(client, _open(client), "come si cucina la pasta")
        assert client.get("/archive/chats").json()["chats"] == []


def test_a_failed_turn_is_not_archived() -> None:
    with make_client(FakeOrchestrator(error=RuntimeError("boom"))) as client:
        chat = _open(client)
        events = _send(client, chat, "film di Nolan")
        assert "error" in _names(events)
        assert client.get("/archive/chats").json()["chats"] == []


def test_a_refused_question_write_stops_the_turn_before_the_agent_starts(monkeypatch) -> None:
    def broken(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ArchiveStore, "save", broken)
    orchestrator = FakeOrchestrator()
    with make_client(orchestrator) as client:
        chat = _open(client)
        events = _send(client, chat, "film di Nolan")
        info = client.get(f"/conversations/{chat}").json()

    assert _names(events) == ["error"] and events[0][2]["code"] == "message_not_saved"
    assert orchestrator.calls == [] and info == {**info, "busy": False, "turns_completed": 0}


def test_a_refused_answer_write_is_reported_instead_of_done(monkeypatch) -> None:
    real = ArchiveStore.save
    calls = []

    def second_fails(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ArchiveStore, "save", second_fails)
    with make_client(FakeOrchestrator("Prima.")) as client:
        chat = _open(client)
        events = _send(client, chat, "uno")
        stored = [m["content"] for m in client.get(f"/archive/chats/{chat}").json()["messages"]]
        _send(client, chat, "due")  # the next write repairs the archive
        repaired = [m["content"] for m in client.get(f"/archive/chats/{chat}").json()["messages"]]

    assert _names(events)[-3:] == ["answer_end", "lists", "error"] and events[-1][2]["code"] == "reply_not_saved"
    assert stored == ["uno"]  # the question was stored, the answer was not, and the client was told so
    assert repaired == ["uno", "Prima.", "due", "Prima."]


def test_a_chat_resumes_under_its_own_id_after_a_restart_with_its_history(tmp_path) -> None:
    path = str(tmp_path / "archive.sqlite3")
    with make_client(FakeOrchestrator("Prima."), archive_path=path) as client:
        chat = _open(client)
        _send(client, chat, "uno")
        _send(client, chat, "due")

    orchestrator = FakeOrchestrator("Terza.")
    with make_client(orchestrator, archive_path=path) as client:  # a new process: nothing is live
        assert client.get("/archive/chats").json()["chats"][0]["live"] is False
        assert client.post(f"/conversations/{chat}/messages", json={"content": "tre"}).status_code == 404

        resumed = client.post(f"/archive/chats/{chat}/resume")
        again = client.post(f"/archive/chats/{chat}/resume")
        _send(client, chat, "tre")
        detail = client.get(f"/archive/chats/{chat}").json()

    assert resumed.status_code == 201
    assert resumed.json() == {"conversation_id": chat, "turns_completed": 2, "resumed": True}
    assert again.status_code == 200 and again.json()["resumed"] is False
    assert orchestrator.calls[0]["history"] == [
        {"role": "user", "content": "uno"},
        {"role": "assistant", "content": "Prima."},
        {"role": "user", "content": "due"},
        {"role": "assistant", "content": "Prima."},
    ]
    assert [m["content"] for m in detail["messages"]] == ["uno", "Prima.", "due", "Prima.", "tre", "Terza."]
    assert detail["turns"] == 3


def test_resume_of_an_unknown_chat_and_a_malformed_id() -> None:
    with make_client(FakeOrchestrator()) as client:
        missing = client.post(f"/archive/chats/{'a' * 32}/resume")
        malformed = client.post("/archive/chats/not-an-id/resume")
        read = client.get(f"/archive/chats/{'b' * 32}")

    assert missing.status_code == 404 and missing.json()["error"]["code"] == "archive_chat_not_found"
    assert malformed.status_code == 422 and malformed.json()["error"]["code"] == "invalid_request"
    assert read.status_code == 404 and read.json()["error"]["code"] == "archive_chat_not_found"


def test_delete_removes_the_chat_from_the_archive_and_from_memory() -> None:
    with make_client(FakeOrchestrator()) as client:
        chat = _open(client)
        _send(client, chat, "film di Nolan")
        deleted = client.delete(f"/archive/chats/{chat}")
        listing = client.get("/archive/chats").json()
        read = client.get(f"/archive/chats/{chat}")
        live = client.get(f"/conversations/{chat}")
        gone_again = client.delete(f"/archive/chats/{chat}")

    assert deleted.status_code == 204
    assert listing["chats"] == []
    assert read.status_code == 404 and live.status_code == 404
    assert gone_again.status_code == 404 and gone_again.json()["error"]["code"] == "archive_chat_not_found"


def test_the_archive_limit_is_a_setting() -> None:
    with make_client(FakeOrchestrator(), archive_max_chats=2) as client:
        for text in ("uno", "due", "tre"):
            _send(client, _open(client), text)
        listing = client.get("/archive/chats").json()

    assert listing["max_chats"] == 2
    assert [chat["title"] for chat in listing["chats"]] == ["tre", "due"]


def test_the_archive_contract_documents_every_route_and_its_error_code() -> None:
    from pathlib import Path

    from web_api.routes.archive import router
    from web_api.settings import ENV_ARCHIVE_MAX_CHATS, ENV_ARCHIVE_PATH

    doc = (Path(__file__).resolve().parents[2] / "web_api" / "contracts" / "archive.md").read_text(encoding="utf-8")
    for route in router.routes:
        method = sorted(route.methods - {"HEAD", "OPTIONS"})[0]
        assert f"| `{method} {route.path}` |" in doc, route.path  # the endpoint table, row by row
    assert "`archive_chat_not_found`" in doc
    assert ENV_ARCHIVE_PATH in doc and ENV_ARCHIVE_MAX_CHATS in doc
