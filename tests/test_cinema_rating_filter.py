"""Section 20 of docs/cinema_db/ORIGINAL_LANGUAGE_IMPLEMENTATION.md: the IMDb rating threshold (`rating`) of `cinema_sql` ratings, EXPERIMENTAL.

Offline cases use the miniature of `test_cinema_original_language_flag` with invented IMDb ratings on the edges: 9.0 (102), 8.1 (110, a series),
8.0 (104), 7.5 (101), 7.0 (111 added here), 6.0 (103). Real-data cases (candidate 7) are skipped when the file is missing.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from test_cinema_original_language_flag import (  # noqa: F401  (the fixture `mini` is reused)
    NO_FLAG_SCHEMA_SHA256, REAL_CANDIDATE7, MAX_PLANNER_CHARS, _compact, _tool, mini,
)
from tool.cinema_db.models import CinemaSqlInput, parse_rating, rating_text
from tool.cinema_db.tool import planner_schema

real_candidate7 = pytest.mark.skipif(not REAL_CANDIDATE7.is_file(), reason="candidate 7 is not in this checkout")


@pytest.fixture()
def rated(mini: Path) -> Path:
    conn = sqlite3.connect(mini)
    conn.execute("UPDATE work_rating SET vote_count = 5000 WHERE source_id = 2")
    conn.executemany("INSERT INTO work_rating VALUES (?,2,?,10,5000,'audience','2026-11-08','ref')", [(110, 8.1), (105, 7.0)])
    conn.commit()
    conn.close()
    return mini


def _ranking(tool, **params) -> list[dict]:
    meta = tool.run(query="q", params={"operation": "ratings", "min_votes": 1, **params})["metadata"]["cinema_db"]
    assert meta["status"] in {"ok", "empty"}, meta
    return meta.get("ranking") or []


def _ratings(tool, **params) -> list[float]:
    return [r["rating"] for r in _ranking(tool, **params)]


# ---- 1. the parser ----------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    (">8", ((">", 8.0),)), (">=8", ((">=", 8.0),)), ("<7", (("<", 7.0),)), ("<=6.5", (("<=", 6.5),)),
    (">= 7 , < 9", ((">=", 7.0), ("<", 9.0))), ("<9,>=7", ((">=", 7.0), ("<", 9.0))), (">=7,5", ((">=", 7.5),)),
    ("> 8,5", ((">", 8.5),)), (">=8,<=8", ((">=", 8.0), ("<=", 8.0))), (">0", ((">", 0.0),)), ("<=10", (("<=", 10.0),)),
])
def test_valid_thresholds_are_parsed_and_normalised(text, expected):
    assert parse_rating(text) == expected


@pytest.mark.parametrize("text", [
    "=8", "8", "==8", ">11", ">-1", ">8,>9", ">8,>=8", "<5,<6", ">8,<7", ">8,<8", ">=8,<8", ">8,<=8", ">8,<9,<10", ">=7,<9,>=7",
    "", ">", ">a", "> 8 or 1=1", ">8; DROP TABLE work", "8>", ">8 ,", ">1e1", ">8%", "greater than 8",
])
def test_invalid_contradictory_or_duplicated_thresholds_are_rejected(text):
    with pytest.raises(ValueError):
        parse_rating(text)


def test_the_canonical_form_is_what_the_result_shows():
    assert rating_text(parse_rating(">= 7,5 ")) == ">=7.5"
    assert rating_text(parse_rating("<9,>=7")) == ">=7,<9"
    assert CinemaSqlInput(query="q", operation="ratings", rating="<9, >= 7").rating == ">=7,<9"


def test_the_model_accepts_rating_only_for_ratings_without_a_work():
    for bad in ({"operation": "ratings", "title": "X"}, {"operation": "ratings", "work_id": 1}, {"operation": "awards", "award": "Oscar"},
                {"operation": "filmography", "person": "x"}, {"operation": "movielens", "ml_mode": "top_rated"}, {"operation": "sql", "sql": "SELECT 1 LIMIT 1"}):
        with pytest.raises(ValidationError):
            CinemaSqlInput(query="q", rating=">8", **bad)
    with pytest.raises(ValidationError):
        CinemaSqlInput(query="q", operation="ratings", rating=">8,<7")


# ---- 2. the query: thresholds on the edges, LIMIT after the filter -------------------------------------------------------------------------

def test_strict_and_inclusive_comparisons_on_the_edges(rated: Path):
    tool = _tool(rated)
    assert _ratings(tool) == [9.0, 8.1, 8.0, 7.5, 7.0, 6.0]
    assert _ratings(tool, rating=">8") == [9.0, 8.1]
    assert _ratings(tool, rating=">=8") == [9.0, 8.1, 8.0]
    assert _ratings(tool, rating="<8") == [7.5, 7.0, 6.0]
    assert _ratings(tool, rating="<=8") == [8.0, 7.5, 7.0, 6.0]
    assert _ratings(tool, rating=">=7.5,<9") == [8.1, 8.0, 7.5]
    assert _ratings(tool, rating=">8,<=8.1") == [8.1]
    assert _ratings(tool, rating=">=8,<=8") == [8.0]
    assert _ratings(tool, rating=">9") == []


def test_every_returned_row_meets_the_threshold_and_the_limit_comes_after_the_filter(rated: Path):
    tool = _tool(rated)
    only = _ranking(tool, rating="<9", limit=1)
    assert [r["rating"] for r in only] == [8.1]  # the unfiltered first row (9.0) would have been the only one and then removed
    for rating, ok in ((">=7.5,<9", lambda v: 7.5 <= v < 9), ("<=8", lambda v: v <= 8), (">6", lambda v: v > 6)):
        for limit in (1, 2, 3):
            rows = _ratings(tool, rating=rating, limit=limit)
            assert rows and len(rows) <= limit and all(ok(v) for v in rows)
    assert len(_ratings(tool, rating=">6", limit=2)) == 2  # more matches than the limit: the limit is filled with matching rows


def test_the_filter_is_said_in_the_result_and_the_scale_is_the_imdb_one(rated: Path):
    tool = _tool(rated)
    meta = tool.run(query="q", params={"operation": "ratings", "min_votes": 1, "rating": "<9,>=7"})["metadata"]["cinema_db"]
    assert meta["rating_filter"] == ">=7,<9" and "rating_filter" in {n["code"] for n in meta["notes"]}
    assert all(r["scale_max"] == 10 for r in meta["ranking"])  # the MovieLens scale-5 rows are never in this list


def test_the_filter_combines_with_type_years_votes_and_language(rated: Path):
    tool = _tool(rated)
    assert _ratings(tool, rating=">=8", type="series") == [8.1]
    assert _ratings(tool, rating="<=7", original_language="de") == [6.0] and _ratings(tool, rating=">=7", original_language="de") == []
    assert _ratings(tool, rating="<=8", min_votes=6000) == []  # min_votes still applies


def test_no_text_of_the_model_reaches_the_sql(rated: Path):
    tool = _tool(rated)
    calls = tool.run(query="q", params={"operation": "ratings", "min_votes": 1, "rating": ">8"})["trace"][0]["data"]
    assert "8" not in json.dumps([c.get("sql") for c in calls.get("queries", [])]).replace("?", "")  # values are bound parameters


# ---- 4. the gate: the flag decides ------------------------------------------------------------------------------------------------------

def test_without_the_flag_the_field_is_refused_and_the_planner_schema_is_unchanged(rated: Path):
    tool = _tool(rated, flag=False)
    assert "rating" not in tool.input_schema["properties"]
    assert tool.run(query="q", params={"operation": "ratings", "rating": ">8"})["metadata"]["cinema_db"]["error"] == "rating_unavailable"
    assert hashlib.sha256(json.dumps(planner_schema(), sort_keys=True, ensure_ascii=False).encode()).hexdigest() == NO_FLAG_SCHEMA_SHA256


# ---- 5. planner schema and rule --------------------------------------------------------------------------------------------------------

def test_with_the_flag_the_schema_has_the_field_and_stays_under_the_limit():
    schema = planner_schema(original_language=True)
    assert "IMDb" in schema["properties"]["rating"]["description"]
    assert len(_compact(schema)) < MAX_PLANNER_CHARS
    plain = planner_schema()
    assert plain["properties"]["operation"]["enum"] + ["awards_ranking", "compare"] == schema["properties"]["operation"]["enum"]
    assert set(plain["properties"]) | {"original_language", "rating", "min_awards", "exclude_person", "titles"} == set(schema["properties"])
    for name in set(plain["properties"]) - {"operation"}:  # shorter wording only: the same fields keep their type and enum (`operation` gains awards_ranking, checked above)
        bounds = {"description", "maxLength", "minLength", "minimum", "maximum", "exclusiveMinimum", "maxItems", "minItems"}  # validation bounds: the model checks them, the flagged wording leaves them out
        assert {k: v for k, v in plain["properties"][name].items() if k not in bounds} == {k: v for k, v in schema["properties"][name].items() if k not in bounds}


def test_the_rule_about_thresholds_exists_only_with_the_flag(rated: Path):
    import planner_rules_v4 as V4
    assert "rating" in V4.ORIGINAL_LANGUAGE_RULE and '">8"' in V4.ORIGINAL_LANGUAGE_RULE and "NON filtrare a mano" in V4.ORIGINAL_LANGUAGE_RULE
    assert "rating_filter" in V4.ORIGINAL_LANGUAGE_FINAL
    import app as app_module
    flagged = app_module.build_app({"cinema_db": {"enabled": True, "db_path": str(rated), "original_language": True}})["config"]["orchestrator"]
    plain = app_module.build_app({"cinema_db": {"enabled": True, "db_path": str(rated), "original_language": False}})["config"]["orchestrator"]
    assert "SOGLIE DI VOTO" in flagged["tool_rules"]["cinema_sql"]
    assert "SOGLIE DI VOTO" not in plain["tool_rules"].get("cinema_sql", "")


# ---- 7. presenter -----------------------------------------------------------------------------------------------------------------------

def test_the_note_exists_in_the_tool_and_in_the_three_languages():
    from presenters import cinema_view
    from tool.cinema_db.constants import NOTES
    assert "rating_filter" in NOTES
    source = Path(cinema_view.__file__).read_text(encoding="utf-8")
    assert source.count('"rating_filter":') == 3


# ---- 6. real data (candidate 7, read only) -------------------------------------------------------------------------------------------

@real_candidate7
def test_real_german_original_films_above_eight():
    tool = _tool(REAL_CANDIDATE7)
    strict = _ranking(tool, type="film", original_language="de", min_votes=1000, rating=">8")
    inclusive = _ranking(tool, type="film", original_language="de", min_votes=1000, rating=">=8")
    assert strict and all(r["rating"] > 8 for r in strict)
    assert len(inclusive) > len(strict) and all(r["rating"] >= 8 for r in inclusive)
    assert "Le vite degli altri" in {r["title"] for r in strict}
    unfiltered = _ranking(tool, type="film", original_language="de", min_votes=1000, limit=50)
    assert {r["work_id"] for r in strict} == {r["work_id"] for r in unfiltered if r["rating"] > 8}  # nothing lost, nothing added
