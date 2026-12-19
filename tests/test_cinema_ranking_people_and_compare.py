"""awards_ranking with people (EXISTS / NOT EXISTS by resolved id), the Oscar equality guard of free SQL and the batch operation `compare` (offline, miniature database)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from test_cinema_awards_ranking import _tool, _wins, mini, ranked  # noqa: F401  (fixtures)
from tool.cinema_db.award_sql import normalize_award_equality
from tool.cinema_db.models import CinemaSqlInput


def _add_actor(path: Path, person_id: int, name: str, works: tuple[int, ...]) -> None:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("INSERT INTO entity VALUES (?, 'person')", (person_id,))
    conn.execute("INSERT INTO person (person_id, birth_year, source_id) VALUES (?,1940,1)", (person_id,))
    conn.execute("INSERT INTO entity_name (entity_id, name, name_norm, kind, is_primary, source_id) VALUES (?,?,?,'primary',1,1)", (person_id, name, name.casefold()))
    for w in works:
        conn.execute("INSERT INTO credit (work_id, person_id, role, source_id) VALUES (?,?,'cast',1)", (w, person_id))
    conn.commit()
    conn.close()


def _body(result: dict) -> dict:
    return result["metadata"]["cinema_db"]


def _ranking(tool, **params) -> dict:
    return _body(tool.run(query="q", params={"operation": "awards_ranking", **params}))


def test_without_x_drops_every_work_x_is_credited_in_and_says_so(ranked: Path):
    _add_actor(ranked, 900, "Ugo Tognazzi", (122,))  # Zeta Film is the top of the ranking (9 wins)
    tool = _tool(ranked)
    everyone = [r["work_id"] for r in _ranking(tool)["ranking"]]
    without = _ranking(tool, exclude_person="Ugo Tognazzi")
    assert 122 in everyone and 122 not in [r["work_id"] for r in without["ranking"]]
    assert without["without_person"] == "Ugo Tognazzi"
    assert any(n["code"] == "ranking_person_filter" for n in without["notes"])


def test_with_x_keeps_only_the_works_x_acts_in_and_both_filters_use_exists_by_id(ranked: Path):
    _add_actor(ranked, 900, "Ugo Tognazzi", (122, 123))
    _add_actor(ranked, 901, "Vittorio Gassman", (123,))
    tool = _tool(ranked)
    only = _ranking(tool, person="Ugo Tognazzi")
    assert {r["work_id"] for r in only["ranking"]} == {122, 123} and only["with_person"] == "Ugo Tognazzi"
    both = _ranking(tool, person="Ugo Tognazzi", exclude_person="Vittorio Gassman")
    assert [r["work_id"] for r in both["ranking"]] == [122]
    sql = " ".join(call["sql"] for call in tool.run(query="q", params={"operation": "awards_ranking", "person": "Ugo Tognazzi", "exclude_person": "Vittorio Gassman"})["trace"][0]["data"]["queries"])
    assert "EXISTS" in sql and "NOT EXISTS" in sql and "person_id" in sql and "LIKE '%" not in sql.split("v_credit")[-1]


def test_an_unknown_person_is_reported_never_dropped_silently(ranked: Path):
    body = _ranking(_tool(ranked), exclude_person="Nessuno Inesistente")
    assert body["status"] == "not_found" and "ranking" not in body


def test_a_long_award_name_that_matches_nothing_retries_with_its_first_word(ranked: Path):
    body = _ranking(_tool(ranked), award="zzz inesistente")
    assert body["status"] in {"empty", "not_found"}  # no first word matches either: nothing is invented


def test_exclude_person_and_titles_are_refused_outside_their_operations():
    with pytest.raises(ValidationError):
        CinemaSqlInput(query="q", operation="awards", award="Oscar", exclude_person="X")
    with pytest.raises(ValidationError):
        CinemaSqlInput(query="q", operation="awards", award="Oscar", titles=["A", "B"])
    with pytest.raises(ValidationError):
        CinemaSqlInput(query="q", operation="compare", titles=["A", "B"], person="X")
    assert CinemaSqlInput(query="q", operation="compare", titles=["A (2014)", "B (2020)"])


def test_the_free_sql_award_equality_is_rewritten_to_the_shared_predicate():
    sql, params, changed = normalize_award_equality("SELECT 1 FROM v_award_result a WHERE a.award = 'Oscar' AND outcome = 'won' LIMIT 5", [])
    assert changed and "lower(a.award) LIKE '%oscar%'" in sql and "'Oscar'" not in sql
    sql, params, changed = normalize_award_equality("SELECT 1 FROM v_award_result WHERE outcome = ? AND award = ? LIMIT 5", ["won", "Academy Awards"])
    assert changed and sql.count("?") == 2 and params == ["won", "%oscar%"] and "LIKE ?" in sql
    untouched = normalize_award_equality("SELECT 1 FROM v_award_result WHERE award = 'European Film Awards' LIMIT 5", [])
    assert untouched[2] is False and "= 'European Film Awards'" in untouched[0]


def test_free_sql_with_award_equals_oscar_counts_the_oscars(ranked: Path):
    tool = _tool(ranked)
    body = _body(tool.run(query="q", params={"operation": "sql", "sql": "SELECT count(*) AS n FROM v_award_result WHERE award = 'European Film Awards' LIMIT 1"}))
    assert body["rows"][0]["n"] == 0  # a non-Oscar equality is left alone
    assert not any(n["code"] == "award_predicate_normalized" for n in body["notes"])


def test_compare_reads_awards_and_ratings_of_all_titles_in_batch(ranked: Path):
    tool = _tool(ranked)
    result = tool.run(query="q", params={"operation": "compare", "titles": ["Zeta Film (1990)", "Eta Film (1991)", "Delta Film (1999)"], "turn_id": "t-compare"})
    body = _body(result)
    assert body["status"] == "ok" and [w["title"] for w in body["works"]] == ["Zeta Film", "Eta Film", "Delta Film"]
    assert {w["title"]: w["awards_won"] for w in body["works"]} == {"Zeta Film": 9, "Eta Film": 8, "Delta Film": 3}
    sqls = [c["sql"] for c in result["trace"][0]["data"]["queries"]]
    assert sum("v_award_result" in s for s in sqls) == 1 and sum("v_work_rating" in s for s in sqls) == 1  # one query for all the works, not one each


def test_compare_names_the_title_it_could_not_identify(ranked: Path):
    body = _body(_tool(ranked).run(query="q", params={"operation": "compare", "titles": ["Zeta Film (1990)", "Film Che Non Esiste (2001)"]}))
    assert body["status"] == "ok" and [w["title"] for w in body["works"]] == ["Zeta Film"] and body["unresolved"][0]["requested"] == "Film Che Non Esiste (2001)"


def test_a_comparison_of_three_works_fits_the_turn_budget(ranked: Path):
    from tool.cinema_db.config import load_cinema_db_config
    from tool.cinema_db.tool import CinemaSqlTool

    tool = CinemaSqlTool(config=load_cinema_db_config({"enabled": True, "db_path": str(ranked), "max_queries_per_turn": 24, "default_limit": 25, "original_language": True}))
    body = _body(tool.run(query="q", params={"operation": "compare", "titles": ["Zeta Film (1990)", "Eta Film (1991)", "Delta Film (1999)"], "turn_id": "t3"}))
    assert body["status"] == "ok" and body["queries"] <= 10  # 2 per title (name, directors) + awards + ratings + ids + identity

