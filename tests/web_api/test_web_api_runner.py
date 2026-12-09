"""The turn belongs to the server: disconnections, the busy state and the single commit."""
from __future__ import annotations

import asyncio
import threading

import app as app_module
import pytest
from web_api_support import FakeOrchestrator, bot_app, parse_sse

from web_api.conversations.store import ConversationStore, TurnInProgress, begin_turn, create_conversation
from web_api.schemas.events import END, SseEvent
from web_api.streaming import runner


@pytest.fixture(autouse=True)
def cinema(monkeypatch):
    monkeypatch.setattr(app_module, "classify_query_domain", lambda q, history=None: {"is_cinema": True, "language": "it"})


def _setup(orchestrator: FakeOrchestrator):
    store = ConversationStore(ttl_seconds=3600, max_conversations=10)
    conv = create_conversation(store, 0.0, "t")
    return store, conv, bot_app(orchestrator)


async def _read_until(gen, marker: str) -> list[str]:
    seen: list[str] = []
    async for text in gen:
        seen.append(text)
        if marker in text:
            break
    return seen


def test_the_turn_survives_a_client_that_leaves_and_commits_its_history() -> None:
    gate = threading.Event()
    orchestrator = FakeOrchestrator("Una risposta abbastanza lunga.", gate=gate)
    store, conv, app = _setup(orchestrator)

    async def scenario() -> None:
        sub = runner.launch_turn(store, conv, "domanda", app, object())  # type: ignore[arg-type]
        (task,) = store.tasks
        generator = runner.stream_events(sub, 5)
        await _read_until(generator, "event: answer_delta")
        await generator.aclose()  # the client closes the stream

        assert sub.closed and sub.queue.empty()
        assert conv.busy  # the work is not over
        with pytest.raises(TurnInProgress):
            begin_turn(conv, 1.0)

        gate.set()
        await task
        # Nothing piled up for the gone client, and the work finished and committed.
        assert sub.queue.empty() and not conv.busy and not store.tasks
        assert conv.turns_completed == 1
        assert conv.history == [
            {"role": "user", "content": "domanda"},
            {"role": "assistant", "content": "Una risposta abbastanza lunga."},
        ]

    asyncio.run(scenario())


def test_a_client_that_never_reads_does_not_stop_the_commit() -> None:
    orchestrator = FakeOrchestrator("Ok.")
    store, conv, app = _setup(orchestrator)

    async def scenario() -> None:
        sub = runner.launch_turn(store, conv, "q", app, object())  # type: ignore[arg-type]
        runner.close_subscription(sub)  # never connected
        await asyncio.gather(*store.tasks)
        assert conv.turns_completed == 1 and not conv.busy and sub.queue.empty()

    asyncio.run(scenario())


def test_the_queue_does_not_grow_after_the_subscription_is_closed() -> None:
    async def scenario() -> None:
        sub = runner.Subscription()
        runner.deliver(sub, "status", {"stage": "x"})
        runner.close_subscription(sub)
        for number in range(10_000):
            runner.deliver(sub, "answer_delta", {"text": str(number)})
        runner.deliver_end(sub)
        assert sub.queue.qsize() == 0

    asyncio.run(scenario())


def test_the_worker_does_not_even_schedule_work_for_a_closed_subscription() -> None:
    class _Loop:
        scheduled = 0

        def call_soon_threadsafe(self, *args) -> None:
            self.scheduled += 1

    async def scenario() -> None:
        sub, streamed, loop = runner.Subscription(), [], _Loop()
        emit = runner.thread_emitter(loop, sub, streamed)  # type: ignore[arg-type]
        emit("answer_delta", {"text": "a"})
        runner.close_subscription(sub)
        emit("answer_delta", {"text": "b"})
        assert loop.scheduled == 1 and streamed == ["a", "b"]  # the text is still collected for `replace`

    asyncio.run(scenario())


def test_an_error_commits_nothing_and_frees_the_conversation() -> None:
    store, conv, app = _setup(FakeOrchestrator(error=RuntimeError("down")))

    async def scenario() -> list[str]:
        sub = runner.launch_turn(store, conv, "q", app, object())  # type: ignore[arg-type]
        texts = [text async for text in runner.stream_events(sub, 5)]
        await asyncio.gather(*list(store.tasks) or [asyncio.sleep(0)])
        return texts

    texts = asyncio.run(scenario())
    assert "event: error" in texts[-1] and not conv.busy and conv.history == [] and conv.turns_completed == 0


def test_the_turn_is_committed_exactly_once(monkeypatch) -> None:
    commits = []
    real = runner.finish_turn
    monkeypatch.setattr(runner, "finish_turn", lambda conv, history, now, exchange=None, blocked=None, **kw: (commits.append(history), real(conv, history, now, exchange, blocked, **kw)))
    store, conv, app = _setup(FakeOrchestrator("Ok."))

    async def scenario() -> None:
        sub = runner.launch_turn(store, conv, "q", app, object())  # type: ignore[arg-type]
        _ = [text async for text in runner.stream_events(sub, 5)]
        await asyncio.gather(*list(store.tasks) or [asyncio.sleep(0)])

    asyncio.run(scenario())
    assert len(commits) == 1 and commits[0] is not None


def test_a_second_message_during_a_turn_is_refused_and_the_first_is_untouched() -> None:
    gate = threading.Event()
    store, conv, app = _setup(FakeOrchestrator("Ok.", gate=gate))

    async def scenario() -> None:
        sub = runner.launch_turn(store, conv, "uno", app, object())  # type: ignore[arg-type]
        with pytest.raises(TurnInProgress):
            runner.launch_turn(store, conv, "due", app, object())  # type: ignore[arg-type]
        gate.set()
        _ = [text async for text in runner.stream_events(sub, 5)]
        await asyncio.gather(*list(store.tasks) or [asyncio.sleep(0)])

    asyncio.run(scenario())
    assert conv.history[0] == {"role": "user", "content": "uno"} and conv.turns_completed == 1


def test_queue_items_are_events_or_the_end() -> None:
    async def scenario() -> None:
        sub = runner.Subscription()
        runner.deliver(sub, "done", {})
        runner.deliver_end(sub)
        assert isinstance(sub.queue.get_nowait(), SseEvent) and sub.queue.get_nowait() is END

    asyncio.run(scenario())


def test_a_stop_unwinds_the_turn_and_commits_the_partial_answer_as_interrupted(tmp_path) -> None:
    from types import SimpleNamespace

    from web_api.archive.store import ArchiveStore
    from web_api.routes.endpoints import cancel_turn

    gate = threading.Event()
    orchestrator = FakeOrchestrator("Una risposta abbastanza lunga.", gate=gate, piece=5)
    store, conv, app = _setup(orchestrator)
    archive = ArchiveStore(tmp_path / "a.sqlite3", 50)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(web_api=SimpleNamespace(store=store))))

    async def scenario() -> None:
        sub = runner.launch_turn(store, conv, "domanda", app, object(), None, archive)  # type: ignore[arg-type]
        generator = runner.stream_events(sub, 5)
        await _read_until(generator, "event: answer_delta")
        stopper = asyncio.create_task(cancel_turn(conv.id, request))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        assert conv.cancel.is_set() and conv.busy  # the worker is parked on the gate
        gate.set()
        result = await stopper

        assert result.status == "cancelled" and not result.busy and result.turns_completed == 1 and result.persisted
        rest = "".join([text async for text in generator])
        assert "turn_cancelled" in rest and "event: done" not in rest

    asyncio.run(scenario())

    assert not conv.busy
    # only the first piece (5 characters) was written before the stop
    assert conv.history == [{"role": "user", "content": "domanda"}, {"role": "assistant", "content": "Una r"}]
    assert conv.transcript[1]["interrupted"] is True and "interrupted" not in conv.transcript[0]
    detail = archive.get_chat(conv.id)
    assert [(m.role, m.content, m.interrupted) for m in detail.messages] == [("user", "domanda", False), ("assistant", "Una r", True)]
    archive.close()


def _request(store):
    from types import SimpleNamespace

    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(web_api=SimpleNamespace(store=store))))


def test_the_question_is_stored_before_the_agent_starts(tmp_path) -> None:
    from web_api.archive.store import ArchiveStore

    gate = threading.Event()
    store, conv, app = _setup(FakeOrchestrator("Ok.", gate=gate))
    archive = ArchiveStore(tmp_path / "a.sqlite3", 50)

    async def scenario() -> None:
        sub = runner.launch_turn(store, conv, "domanda", app, object(), None, archive)  # type: ignore[arg-type]
        generator = runner.stream_events(sub, 5)
        await _read_until(generator, "event: answer_delta")  # the agent is running, parked on the gate
        assert [m.content for m in archive.get_chat(conv.id).messages] == ["domanda"]
        gate.set()
        _ = [text async for text in generator]

    asyncio.run(scenario())
    assert [m.content for m in archive.get_chat(conv.id).messages] == ["domanda", "Ok."]
    archive.close()


def test_a_stop_that_arrives_before_its_turn_is_not_lost(tmp_path) -> None:
    from web_api.archive.store import ArchiveStore
    from web_api.routes.endpoints import cancel_turn
    from web_api.schemas.requests import CancelRequest

    orchestrator = FakeOrchestrator("Mai scritta.")
    store, conv, app = _setup(orchestrator)
    archive = ArchiveStore(tmp_path / "a.sqlite3", 50)

    async def scenario() -> None:
        early = await cancel_turn(conv.id, _request(store), CancelRequest(turn_id="t1"))  # type: ignore[arg-type]
        assert early.status == "pending"
        sub = runner.launch_turn(store, conv, "domanda", app, object(), None, archive, "t1")  # type: ignore[arg-type]
        _ = [text async for text in runner.stream_events(sub, 5)]

    asyncio.run(scenario())
    assert orchestrator.calls == []  # the agent never ran
    assert conv.turns_completed == 1 and not conv.busy
    assert [(m.role, m.content, m.interrupted) for m in archive.get_chat(conv.id).messages] == [("user", "domanda", False), ("assistant", "", True)]
    archive.close()


def test_a_stop_after_the_turn_ended_returns_the_full_answer_and_changes_nothing(tmp_path) -> None:
    from web_api.archive.store import ArchiveStore
    from web_api.routes.endpoints import cancel_turn
    from web_api.schemas.requests import CancelRequest

    store, conv, app = _setup(FakeOrchestrator("Risposta completa."))
    archive = ArchiveStore(tmp_path / "a.sqlite3", 50)

    async def scenario():
        sub = runner.launch_turn(store, conv, "domanda", app, object(), None, archive, "t1")  # type: ignore[arg-type]
        _ = [text async for text in runner.stream_events(sub, 5)]
        return await cancel_turn(conv.id, _request(store), CancelRequest(turn_id="t1"))  # type: ignore[arg-type]

    result = asyncio.run(scenario())
    assert (result.status, result.answer, result.persisted, result.turns_completed) == ("completed", "Risposta completa.", True, 1)
    assert not conv.cancel.is_set()
    assert [(m.content, m.interrupted) for m in archive.get_chat(conv.id).messages] == [("domanda", False), ("Risposta completa.", False)]
    archive.close()


def test_a_stop_without_any_turn_does_nothing() -> None:
    from web_api.routes.endpoints import cancel_turn

    store, conv, _ = _setup(FakeOrchestrator())
    result = asyncio.run(cancel_turn(conv.id, _request(store)))  # type: ignore[arg-type]
    assert result.status == "none" and not result.busy and not conv.cancel.is_set()


def test_a_stop_after_the_turn_ended_returns_the_same_cards_the_stream_sent(tmp_path) -> None:
    from web_api.archive.store import ArchiveStore
    from web_api.routes.endpoints import cancel_turn
    from web_api.schemas.requests import CancelRequest

    store, conv, app = _setup(FakeOrchestrator())
    archive = ArchiveStore(tmp_path / "a.sqlite3", 50)

    async def scenario():
        sub = runner.launch_turn(store, conv, "domanda", app, object(), None, archive, "t1")  # type: ignore[arg-type]
        text = "".join([chunk async for chunk in runner.stream_events(sub, 5)])
        return text, await cancel_turn(conv.id, _request(store), CancelRequest(turn_id="t1"))  # type: ignore[arg-type]

    text, result = asyncio.run(scenario())
    streamed_lists = next(data for _, name, data in parse_sse(text) if name == "lists")["lists"]
    assert result.status == "completed" and result.lists == streamed_lists and result.lists
    archive.close()


def test_a_stop_after_a_blocked_turn_returns_no_text_and_no_cards(monkeypatch, tmp_path) -> None:
    from web_api.archive.store import ArchiveStore
    from web_api.routes.endpoints import cancel_turn
    from web_api.schemas.requests import CancelRequest

    monkeypatch.setattr(app_module, "classify_query_domain", lambda q, history=None: {"is_cinema": False, "language": "it"})
    store, conv, app = _setup(FakeOrchestrator())
    archive = ArchiveStore(tmp_path / "a.sqlite3", 50)

    async def scenario():
        sub = runner.launch_turn(store, conv, "chi vince le elezioni?", app, object(), None, archive, "t1")  # type: ignore[arg-type]
        _ = [chunk async for chunk in runner.stream_events(sub, 5)]
        return await cancel_turn(conv.id, _request(store), CancelRequest(turn_id="t1"))  # type: ignore[arg-type]

    result = asyncio.run(scenario())
    # a blocked exchange is not in the archive, so the late Stop must not hand its text or cards to the client
    assert result.status == "completed" and result.answer is None and result.lists == []
    detail = archive.get_chat(conv.id)
    assert detail is None or not detail.messages  # the question was taken back: nothing of the blocked exchange is stored
    archive.close()
