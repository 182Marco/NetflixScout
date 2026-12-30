"""Invariants of a request about a list shown earlier: titles are read one way and the guard knows every shape of a step."""
from __future__ import annotations

import pytest

from result_sets import check_scope_step, parse_scope, scope_items
from turn import ResultItem, ResultSet, split_title

QUALIFIERS = ("", " (film)", " (2001)", " (film 2001)", " (serie televisiva)")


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
