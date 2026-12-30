"""Invariants of a request about a list shown earlier: every work of the list is covered, and missing awards are read elsewhere without the planner."""
from __future__ import annotations

import json
from typing import Any

import pytest

from orchestrator import LLMOrchestrator
from result_sets import check_scope_step, parse_scope, scope_items, scoped_works
from tool.cinema_db.constants import COMPARE_MAX_TITLES, COMPARE_MIN_TITLES
from tool.cinema_db.scoped import AWARDS_PAGE_TOOL, awards_fallback, confine
from tool.wikipedia.models import WikipediaToolInput
from turn import RESULT_NEXT_STEPS, ResultItem, ResultSet, split_title

SIZES = (1, 2, 3, 5, 7)
QUALIFIERS = ("", " (film)", " (2001)", " (film 2001)", " (serie televisiva)")
ASKS_AWARDS = "Classifica per premi vinti"


def _names(n: int) -> list[str]:
    return [f"Opera {chr(65 + i) * 3}" for i in range(n)]


def _queue(n: int) -> list[ResultSet]:
    items = [ResultItem(n=i + 1, title=name + QUALIFIERS[i % len(QUALIFIERS)], year=2001) for i, name in enumerate(_names(n))]
    return [ResultSet(set_id="T1.1", kind="movie", source_tool="rag_search", items=items)]


def _scoped(n: int):
    queue = _queue(n)
    scope, rejected = parse_scope({"scope": {"mode": "strict_subset", "set_id": "T1.1"}}, queue)
    assert rejected is None
    return scope, scope_items(scope, queue)


def _covered(steps: list[dict[str, Any]]) -> list[str]:
    return sorted(split_title(t)[0] for s in steps for t in (s.get("titles") or [s["title"]]))


@pytest.mark.parametrize("text, expected", [
    ("Opera", ("Opera", None)), ("  Opera (2001) ", ("Opera", 2001)), ("Opera (film) (2001)", ("Opera", 2001)), ("Opera (film 1999)", ("Opera", 1999)),
    ("Opera (TV series)", ("Opera", None)), ("(500) giorni", ("(500) giorni", None)), ("Opera (o la virtù)", ("Opera (o la virtù)", None)), ("(2001)", ("(2001)", None)),
])
def test_split_title(text: str, expected: tuple[str, int | None]) -> None:
    assert split_title(text) == expected


@pytest.mark.parametrize("arguments", [{"title": "Opera AAA"}, {"title": "Opera AAA (film)"}, {"topic": "Opera AAA (2001)"}, {"titles": ["Opera AAA (2001)", "Opera BBB"]},
                                       {"requests": [{"title": "Opera BBB", "year": 2001}]}])
def test_the_guard_reads_every_shape_of_the_argument_contract(arguments: dict) -> None:
    scope, allowed = _scoped(3)
    assert check_scope_step(scope, allowed, "any_tool", arguments) == (True, "")


@pytest.mark.parametrize("arguments", [{"titles": ["Opera AAA", "Fuori elenco"]}, {"title": "Opera AAA (1950)"}, {"requests": [{"title": "Opera AAA"}, {}]}, {}])
def test_the_guard_refuses_works_outside_the_list_and_steps_naming_none(arguments: dict) -> None:
    scope, allowed = _scoped(3)
    assert check_scope_step(scope, allowed, "any_tool", arguments)[0] is False


@pytest.mark.parametrize("n", SIZES)
@pytest.mark.parametrize("can_compare", (True, False))
@pytest.mark.parametrize("operation", ("awards_ranking", "awards", "ratings"))
def test_a_catalogue_wide_step_covers_every_work_of_the_list_and_stays_inside_it(n: int, can_compare: bool, operation: str) -> None:
    scope, allowed = _scoped(n)
    steps = confine({"operation": operation}, scoped_works(allowed), can_compare=can_compare)

    assert _covered(steps) == sorted(_names(n))
    assert all(check_scope_step(scope, allowed, "cinema_sql", s) == (True, "") for s in steps)
    assert all(COMPARE_MIN_TITLES <= len(s["titles"]) <= COMPARE_MAX_TITLES for s in steps if s["operation"] == "compare")
    assert any(s["operation"] == "compare" for s in steps) == (can_compare and n >= COMPARE_MIN_TITLES)


def test_one_award_is_never_answered_with_the_count_of_all_awards() -> None:
    _, allowed = _scoped(3)
    steps = confine({"operation": "awards_ranking", "award": "Oscar"}, scoped_works(allowed), can_compare=True)
    assert [(s["operation"], s["award"]) for s in steps] == [("awards", "Oscar")] * 3


@pytest.mark.parametrize("arguments", [{"operation": "awards", "title": "Fuori elenco"}, {"operation": "awards", "person": "X"}, {"operation": "sql"}, {"operation": "cast"}])
def test_a_step_with_its_own_subject_or_without_an_equivalent_is_not_rewritten(arguments: dict) -> None:
    _, allowed = _scoped(3)
    assert confine(arguments, scoped_works(allowed), can_compare=True) == []
    assert confine({"operation": "awards_ranking"}, [], can_compare=True) == []


def _compare_body(n: int, won: int = 0) -> dict[str, Any]:
    return {"status": "ok", "works": [{"requested": f"{name} (2001)", "awards_won": won} for name in _names(n)]}


@pytest.mark.parametrize("n", SIZES)
def test_missing_awards_are_read_for_every_work_that_has_none(n: int) -> None:
    steps = awards_fallback({"operation": "compare"}, ASKS_AWARDS, _compare_body(n))

    assert [s["arguments"]["topic"] for s in steps] == _names(n)
    assert {s["tool"] for s in steps} == {AWARDS_PAGE_TOOL}
    for step in steps:  # the arguments are valid for the tool that receives them
        WikipediaToolInput.model_validate({**step["arguments"], "query": ASKS_AWARDS})


def test_no_fallback_when_awards_are_there_or_were_not_asked() -> None:
    assert awards_fallback({"operation": "compare"}, ASKS_AWARDS, _compare_body(3, won=2)) == []
    assert awards_fallback({"operation": "compare"}, "Confronta i voti", _compare_body(3)) == []
    assert awards_fallback({"operation": "awards", "title": "Opera"}, ASKS_AWARDS, {"status": "ambiguous"}) == []
    assert awards_fallback({"operation": "compare"}, ASKS_AWARDS, {"status": "not_found", "works": []}) == []


@pytest.mark.parametrize("status", ("empty", "not_found", "error"))
def test_an_awards_step_with_nothing_or_failed_is_read_elsewhere(status: str) -> None:
    [step] = awards_fallback({"operation": "awards", "title": "Opera (film)", "year": 2001}, "", {"status": status})
    assert step["arguments"]["topic"] == "Opera" and step["arguments"]["year"] == 2001


def test_a_refused_request_is_left_to_the_planner() -> None:
    assert awards_fallback({"operation": "awards", "title": "Opera"}, ASKS_AWARDS, {"status": "error", "error": "invalid_request"}) == []


class _Tool:
    description, input_schema = "test", {"type": "object"}

    def __init__(self, name: str, ran: list, can_compare: bool = True) -> None:
        self.name, self.ran, self.can_compare = name, ran, can_compare

    def run(self, *, query, params, conversation_history=None) -> dict:
        self.ran.append((self.name, params))
        return {"query": query, "chunks": [], "metadata": {}, "trace": []}


class _Cinema(_Tool):
    """The real `confine` and `awards_fallback`, over a database with no award at all."""

    def confine(self, arguments, works):
        return confine(arguments, works, can_compare=self.can_compare)

    def run(self, *, query, params, conversation_history=None) -> dict:
        result = super().run(query=query, params=params)
        body = {"status": "ok", "works": [{"requested": t, "awards_won": 0} for t in params.get("titles") or []]} if params["operation"] == "compare" else {"status": "empty"}
        return {**result, RESULT_NEXT_STEPS: awards_fallback(params, ASKS_AWARDS, body)}


class _Response:
    def __init__(self, text: str) -> None:
        self.output_text, self.output, self.usage, self.status = text, [], None, "completed"


class _Client:
    """A planner that always asks for the catalogue-wide ranking; counts the planning calls apart from the answer."""

    def __init__(self) -> None:
        self.planned = 0
        self.responses = self

    def create(self, **kw):
        if kw.get("stream"):
            event = type("Event", (), {})
            done = event()
            done.type, done.delta, done.response = "response.output_text.delta", "Risposta.", None
            end = event()
            end.type, end.response = "response.completed", _Response("Risposta.")
            return iter([done, end])
        self.planned += 1
        if self.planned > 1:
            return _Response('{"done": true}')
        return _Response(json.dumps({"standalone_query": ASKS_AWARDS, "tool_name": "cinema_sql", "arguments": {"operation": "awards_ranking"}, "confidence": 0.9,
                                     "scope": {"mode": "strict_subset", "set_id": "T1.1"}}))


@pytest.mark.parametrize("n", (2, 3, 5))
@pytest.mark.parametrize("can_compare", (True, False))
def test_a_ranking_of_a_list_without_recorded_awards_reaches_the_second_source_for_every_work(n: int, can_compare: bool) -> None:
    ran: list = []
    client = _Client()
    orchestrator = LLMOrchestrator(config={"orchestrator": {"fallback_tool": "cinema_sql", "final_instructions": "Rispondi."}},
                                   tools=[_Cinema("cinema_sql", ran, can_compare), _Tool(AWARDS_PAGE_TOOL, ran)], client=client)
    decision = orchestrator.run(query=ASKS_AWARDS, conversation_history=[], result_sets=_queue(n))

    cinema = [p for name, p in ran if name == "cinema_sql"]
    assert "blocked_by_scope" not in decision["planning"]["fallbacks"]
    assert len(cinema) == (1 if can_compare else n)
    assert sorted(p["topic"] for name, p in ran if name == AWARDS_PAGE_TOOL) == sorted(_names(n))
    assert client.planned == 1  # no step after the first one needed the planner
