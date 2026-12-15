"""`cinema_sql` operation `awards_ranking` (experimental flag CINEMA_DB_ORIGINAL_LANGUAGE=1): works ranked by the number of distinct awards WON.

Offline, on a schema-5 miniature with invented data (`cinema_v3_support.build_v3` + the schema-5 table). Real-data cases use candidate 7 read-only and are skipped
when the file is missing. Languages (TMDb original): 103 de, 120 de, 121 de, 122 it, 123 it, 101 conflicting (it/de), 104 no row, 130 de (a series).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from cinema_db.schema_ol import source_row_id, upgrade_to_v5
from cinema_v3_support import build_v3
from tool.cinema_db import experimental
from tool.cinema_db.config import load_cinema_db_config
from tool.cinema_db.models import CinemaSqlInput
from tool.cinema_db.tool import CinemaSqlTool, planner_schema
from tool.cinema_db.versions import has_original_language, schema_version_of

REAL_CANDIDATE7 = experimental.DEFAULT_PATH
NO_FLAG_SCHEMA_SHA256 = "be9e62d1ef2e206584d73b952f4d0af611b822d13b4f8d0627a403c81f0bf1e5"  # the plain planner schema, unchanged
MAX_PLANNER_CHARS = 4100


def _wins(conn: sqlite3.Connection, work: int, n: int, *, people: tuple[int, ...] = (), year0: int = 2000) -> None:
    """`n` distinct won awards (one category each, one ceremony year each); a prize with `people` has one row per recipient (the join-duplication trap)."""
    for i in range(n):
        cid = 1000 + work * 50 + i
        conn.execute("INSERT INTO award_category (category_id, award_id, name, name_norm, scope, source_id) VALUES (?,40,?,?,'work',1)", (cid, f"Cat {work}-{i}", f"cat {work}-{i}"))
        conn.execute("INSERT INTO ceremony (ceremony_id, award_id, year, edition, source_id) VALUES (?,40,?,?,1)", (cid, year0 + i, f"e{work}{i}"))
        if people:
            for p in people:
                conn.execute("INSERT INTO award_result (ceremony_id, category_id, work_id, person_id, outcome, source_id) VALUES (?,?,?,?,'won',1)", (cid, cid, work, p))
        else:
            conn.execute("INSERT INTO award_result (ceremony_id, category_id, work_id, person_id, outcome, source_id) VALUES (?,?,?,NULL,'won',1)", (cid, cid, work))


def _nominations(conn: sqlite3.Connection, work: int, n: int) -> None:
    for i in range(n):
        cid = 5000 + work * 50 + i
        conn.execute("INSERT INTO award_category (category_id, award_id, name, name_norm, scope, source_id) VALUES (?,40,?,?,'work',1)", (cid, f"Nom {work}-{i}", f"nom {work}-{i}"))
        conn.execute("INSERT INTO ceremony (ceremony_id, award_id, year, edition, source_id) VALUES (?,40,?,?,1)", (cid, 2001 + i, f"n{work}{i}"))
        conn.execute("INSERT INTO award_result (ceremony_id, category_id, work_id, person_id, outcome, source_id) VALUES (?,?,?,NULL,'nominated',1)", (cid, cid, work))


@pytest.fixture()
def mini(tmp_path: Path) -> Path:
    path = build_v3(tmp_path / "rank5.sqlite3", movielens=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = OFF")
    upgrade_to_v5(conn)
    sid = source_row_id(conn)

    def work(wid: int, title: str, kind: str, year: int) -> None:
        conn.execute("INSERT INTO entity VALUES (?, 'work')", (wid,))
        conn.execute("INSERT INTO work (work_id, kind, release_year, source_id) VALUES (?,?,?,1)", (wid, kind, year))
        conn.execute("INSERT INTO entity_name (entity_id, name, name_norm, kind, is_primary, source_id) VALUES (?,?,?,'primary',1,1)", (wid, title, title.casefold()))
        conn.execute("INSERT INTO work_status VALUES (?, 'catalogue', 'catalogue', NULL, 'basic')", (wid,))

    for wid, title, kind, year in ((120, "Delta Film", "film", 1999), (121, "Epsilon Film", "film", 1999), (122, "Zeta Film", "film", 1990), (123, "Eta Film", "film", 1991), (130, "Tedesca Serie", "series", 2005)):
        work(wid, title, kind, year)
    rows = [(101, "db_column", "movie", 1001, "known", "it"), (101, "movielens", "movie", 1002, "known", "de"), (103, "db_column", "movie", 1004, "known", "de"),
            (120, "db_column", "movie", 1020, "known", "de"), (121, "db_column", "movie", 1021, "known", "de"), (122, "db_column", "movie", 1022, "known", "it"),
            (123, "db_column", "movie", 1023, "known", "it"), (130, "db_column", "tv", 1030, "known", "de"), (102, "db_column", "movie", 1003, "tmdb_not_found", None)]
    conn.executemany("INSERT INTO work_original_language (work_id, basis, endpoint, tmdb_id, status, iso639_1, source_id, retrieved_at) VALUES (?,?,?,?,?,?,?,'2026-12-09')",
                     [(w, b, e, t, s, c, sid) for w, b, e, t, s, c in rows])
    conn.execute("INSERT INTO award (award_id, country_id, source_id) VALUES (40, NULL, 1)")
    conn.commit()
    conn.close()
    return path


def _populate(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = OFF")
    # Italian films win MORE than the German ones: a filter applied after the ranking would fill the top with them.
    _wins(conn, 122, 9)
    _wins(conn, 123, 8)
    _wins(conn, 104, 7)             # no language row: never ranked, only counted
    _wins(conn, 101, 6)             # it/de conflict: never ranked
    _wins(conn, 103, 4, people=(201, 202, 203))  # three recipients per prize: still 4 awards, not 12
    _wins(conn, 120, 3)
    _wins(conn, 121, 3)             # ties with 120 (same wins, same year): broken by title
    _wins(conn, 130, 5)             # a German SERIES: not a film
    _nominations(conn, 121, 20)     # nominations are not wins
    conn.commit()
    conn.close()


@pytest.fixture()
def ranked(mini: Path) -> Path:
    _populate(mini)
    return mini


def _tool(path: Path, *, flag: bool = True) -> CinemaSqlTool:
    return CinemaSqlTool(config=load_cinema_db_config({"enabled": True, "db_path": str(path), "max_queries_per_turn": 12, "default_limit": 25, "original_language": flag}))


def _run(tool: CinemaSqlTool, **params):
    return tool.run(query="q", params={"operation": "awards_ranking", **params})


def _body(result) -> dict:
    return result["metadata"]["cinema_db"]


# ---- the ranking -----------------------------------------------------------------------------------------------------------------

def test_the_language_filter_narrows_the_rows_before_they_are_counted_and_ranked(ranked: Path):
    body = _body(_run(_tool(ranked), original_language="de", limit=2))
    assert [r["work_id"] for r in body["ranking"]] == [103, 120]      # the Italian 9- and 8-win films never take the top places
    assert body["truncated"] is True


def test_wins_are_counted_once_per_distinct_award_not_per_recipient_row(ranked: Path):
    body = _body(_run(_tool(ranked), original_language="de"))
    by_id = {r["work_id"]: r["awards_won"] for r in body["ranking"]}
    assert by_id[103] == 4


def test_nominations_do_not_count(ranked: Path):
    body = _body(_run(_tool(ranked), original_language="de"))
    assert {r["work_id"]: r["awards_won"] for r in body["ranking"]}[121] == 3


def test_works_without_a_verified_language_are_excluded_and_counted(ranked: Path):
    body = _body(_run(_tool(ranked), original_language="de"))
    ids = {r["work_id"] for r in body["ranking"]}
    assert 104 not in ids and 101 not in ids and 122 not in ids and 123 not in ids
    assert body["works_without_verified_language"] == 2               # 104 (no row) and 101 (conflict); 102 has no wins
    assert any(n["code"] == "ranking_no_language" for n in _body(_run(_tool(ranked), original_language="de"))["notes"])


def test_the_order_is_by_wins_then_year_then_title_and_ties_are_deterministic(ranked: Path):
    body = _body(_run(_tool(ranked), original_language="de"))
    assert [(r["work_id"], r["awards_won"]) for r in body["ranking"]] == [(103, 4), (120, 3), (121, 3)]
    assert [r["position"] for r in body["ranking"]] == [1, 2, 3]
    assert _body(_run(_tool(ranked), original_language="de")) == body  # repeatable


def test_a_cut_through_a_tie_is_declared(ranked: Path):
    body = _body(_run(_tool(ranked), original_language="de", limit=2))
    assert [r["work_id"] for r in body["ranking"]] == [103, 120]
    assert any(n["code"] == "ranking_tie_cut" for n in body["notes"])


def test_only_films_by_default_and_a_series_on_request(ranked: Path):
    assert 130 not in {r["work_id"] for r in _body(_run(_tool(ranked), original_language="de"))["ranking"]}
    assert [r["work_id"] for r in _body(_run(_tool(ranked), original_language="de", type="series"))["ranking"]] == [130]


def test_min_awards_and_the_year_range_are_applied(ranked: Path):
    assert [r["work_id"] for r in _body(_run(_tool(ranked), original_language="de", min_awards=4))["ranking"]] == [103]
    assert _body(_run(_tool(ranked), original_language="de", min_awards=5))["ranking"] == []
    ceremonies = _body(_run(_tool(ranked), original_language="de", year_from=2000, year_to=2000))["ranking"]
    assert {r["awards_won"] for r in ceremonies} == {1}               # only the 2000 ceremony: the 2019 data limit is a note, never an implicit year filter


def test_the_data_limit_is_a_note_and_the_query_has_no_year_condition_of_its_own(ranked: Path):
    result = _run(_tool(ranked), original_language="de")
    body = _body(result)
    assert any(n["code"] == "coverage" and "2019" in n["text"] for n in body["notes"])
    for q in result["trace"][0]["data"]["queries"]:
        assert "ceremony_year >=" not in q["sql"] and "ceremony_year <=" not in q["sql"]


def test_the_limit_is_capped_at_twenty_and_defaults_to_ten(ranked: Path):
    with pytest.raises(ValidationError):
        CinemaSqlInput(query="q", operation="awards_ranking", original_language="de", limit=21)
    conn = sqlite3.connect(ranked)
    conn.execute("PRAGMA foreign_keys = OFF")
    for wid in range(400, 430):
        conn.execute("INSERT INTO entity VALUES (?, 'work')", (wid,))
        conn.execute("INSERT INTO work (work_id, kind, release_year, source_id) VALUES (?, 'film', 2000, 1)", (wid,))
        conn.execute("INSERT INTO entity_name (entity_id, name, name_norm, kind, is_primary, source_id) VALUES (?,?,?,'primary',1,1)", (wid, f"W{wid}", f"w{wid}"))
        conn.execute("INSERT INTO work_status VALUES (?, 'catalogue', 'catalogue', NULL, 'basic')", (wid,))
        conn.execute("INSERT INTO work_original_language (work_id, basis, endpoint, tmdb_id, status, iso639_1, source_id, retrieved_at) VALUES (?, 'db_column', 'movie', ?, 'known', 'de', 1, 'x')", (wid, wid))
        _wins(conn, wid, 1)
    conn.commit()
    conn.close()
    tool = _tool(ranked)
    assert len(_body(_run(tool, original_language="de"))["ranking"]) == 10
    assert len(_body(_run(tool, original_language="de", limit=20))["ranking"]) == 20


def test_the_results_carry_title_original_title_year_and_count(ranked: Path):
    first = _body(_run(_tool(ranked), original_language="de"))["ranking"][0]
    assert set(first) >= {"position", "work_id", "title", "original_title", "year", "awards_won"}


# ---- validation, flag and planner ----------------------------------------------------------------------------------------------------

def test_the_operation_ranks_works_and_counts_wins_only():
    for bad in ({"title": "X"}, {"person": "X"}, {"outcome": "nominated"}):
        with pytest.raises(ValidationError):
            CinemaSqlInput(query="q", operation="awards_ranking", original_language="de", **bad)
    with pytest.raises(ValidationError):
        CinemaSqlInput(query="q", operation="awards", award="Oscar", min_awards=3)
    assert CinemaSqlInput(query="q", operation="awards_ranking", original_language="de", outcome="won", min_awards=5, limit=20)


def test_without_the_flag_the_operation_is_refused_and_the_planner_never_sees_it(ranked: Path):
    tool = _tool(ranked, flag=False)
    assert _body(_run(tool, original_language="de"))["error"] in {"original_language_unavailable", "ranking_unavailable"}
    assert _run(tool)["metadata"]["cinema_db"]["error"] == "ranking_unavailable"
    schema = planner_schema()
    assert "awards_ranking" not in schema["properties"]["operation"]["enum"] and "min_awards" not in schema["properties"]
    assert hashlib.sha256(json.dumps(schema, sort_keys=True, ensure_ascii=False).encode()).hexdigest() == NO_FLAG_SCHEMA_SHA256


def test_with_the_flag_the_planner_sees_it_and_the_schema_stays_under_the_limit():
    schema = planner_schema(original_language=True)
    assert "awards_ranking" in schema["properties"]["operation"]["enum"] and "min_awards" in schema["properties"]
    assert len(json.dumps(schema, separators=(",", ":"))) < MAX_PLANNER_CHARS


def test_free_sql_on_the_language_views_stays_blocked(ranked: Path):
    tool = _tool(ranked)
    result = tool.run(query="q", params={"operation": "sql", "sql": "SELECT work_id FROM v_work_language WHERE iso639_1 = ? LIMIT 5", "params": ["de"]})
    assert result["metadata"]["cinema_db"]["error"] == "original_language_blocked"


def test_the_ranking_runs_without_free_sql(ranked: Path):
    result = _run(_tool(ranked), original_language="de")
    assert _body(result)["operation"] == "awards_ranking" and _body(result)["queries"] >= 2  # fixed statements of the tool, not planner SQL


def test_the_planner_rule_routes_rankings_to_the_operation_and_keeps_the_limit_a_data_note():
    import planner_rules_v4 as V4
    text = V4.ORIGINAL_LANGUAGE_RULE + V4.ORIGINAL_LANGUAGE_FINAL
    assert "awards_ranking" in text and "mai awards" in text and "mai sql" in text
    assert "2019" in text and "non è un filtro" in text
    assert "candidature" in text and "VINTI" in text


def test_the_initial_german_request_is_routed_by_the_rule_and_answered_from_the_rows(ranked: Path):
    """«Dammi i 10 film di lingua originale tedesca più premiati di sempre» → awards_ranking, original_language de, limit 10, no sql, no year filter."""
    arguments = {"operation": "awards_ranking", "original_language": "de", "type": "film", "limit": 10}
    result = _tool(ranked).run(query="Dammi i 10 film di lingua originale tedesca più premiati di sempre", params=arguments)
    body = _body(result)
    assert body["status"] == "ok" and [r["title"] for r in body["ranking"]] == ["Gamma Film", "Delta Film", "Epsilon Film"]
    assert all(set(r) >= {"awards_won", "position"} for r in body["ranking"])
    assert body["counted"] == "awards_won" and body["works_without_verified_language"] == 2
    assert not any("year" in json.dumps(q["params"]) for q in result["trace"][0]["data"]["queries"] if "ceremony_year" in q["sql"])


# ---- real data (candidate 7), read-only ------------------------------------------------------------------------------------------------

@pytest.mark.skipif(not REAL_CANDIDATE7.is_file(), reason="candidate 7 is not on this machine")
def test_the_real_candidate_ranks_german_films_with_the_database_counts():
    body = _body(_run(_tool(REAL_CANDIDATE7), original_language="de"))
    assert body["status"] == "ok" and 1 <= len(body["ranking"]) <= 10
    counts = [r["awards_won"] for r in body["ranking"]]
    assert counts == sorted(counts, reverse=True) and all(c >= 1 for c in counts)
    conn = sqlite3.connect(f"{REAL_CANDIDATE7.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        top = body["ranking"][0]
        (n,) = conn.execute("SELECT count(DISTINCT coalesce(ceremony_year,'')||'|'||coalesce(award,'')||'|'||coalesce(category,'')) FROM v_award_result WHERE work_id = ? AND outcome = 'won'", (top["work_id"],)).fetchone()
        assert n == top["awards_won"]
        langs = {r[0] for r in conn.execute("SELECT DISTINCT iso639_1 FROM v_work_original_language WHERE work_id = ? AND status = 'known'", (top["work_id"],))}
        assert langs == {"de"}
    finally:
        conn.close()


@pytest.mark.skipif(not REAL_CANDIDATE7.is_file(), reason="candidate 7 is not on this machine")
def test_the_ranked_works_carry_their_imdb_id_for_the_poster_cards():
    ranking = _body(_run(_tool(REAL_CANDIDATE7), original_language="de"))["ranking"]
    with_id = [r for r in ranking if str(r.get("imdb_id", "")).startswith("tt")]
    assert ranking and len(with_id) >= len(ranking) * 0.8


# ---- the application with the flag (real candidate 7 / reference file; no Qdrant, no network) ----------------------------------------------

def _tool_of(application: dict) -> CinemaSqlTool:
    return application["orchestrator"].tools["cinema_sql"]


@pytest.mark.skipif(not REAL_CANDIDATE7.is_file(), reason="candidate 7 is not on this machine")
def test_the_application_started_with_the_flag_really_runs_candidate_7():
    import app
    import planner_rules_v4 as V4

    overrides = app.cinema_db_overrides({"CINEMA_DB_ORIGINAL_LANGUAGE": "1"})
    built = app.build_app(overrides)
    app.ensure_cinema_db_ready(built["config"]["cinema_db"])          # digest, schema and policy checks of the startup
    tool = _tool_of(built)
    assert tool.original_language is True and schema_version_of(tool.db_path) == 5 and has_original_language(tool.policy)
    assert Path(tool.db_path).resolve() == REAL_CANDIDATE7.resolve()
    assert "awards_ranking" in tool.input_schema["properties"]["operation"]["enum"]
    assert "awards_ranking" in built["config"]["orchestrator"]["tool_rules"]["cinema_sql"]
    assert V4.ORIGINAL_LANGUAGE_FINAL in built["config"]["orchestrator"]["tool_final_instructions"]["cinema_sql"]


@pytest.mark.skipif(not REAL_CANDIDATE7.is_file(), reason="candidate 7 is not on this machine")
def test_the_flag_refuses_a_candidate_that_fails_its_checks(tmp_path: Path, monkeypatch):
    import app

    monkeypatch.setattr(experimental, "check_file", lambda path: "different data digest")
    monkeypatch.setattr(app, "check_experimental_file", lambda path: "different data digest", raising=False)
    built = app.build_app(app.cinema_db_overrides({"CINEMA_DB_ORIGINAL_LANGUAGE": "1"}))
    with pytest.raises(RuntimeError, match="digest"):
        app.ensure_cinema_db_ready(built["config"]["cinema_db"])


def test_without_the_flag_the_application_keeps_the_reference_database_and_no_ranking():
    import app

    assert app.cinema_db_overrides({}) == {}
    reference = Path(__file__).resolve().parents[1] / "cinema_db" / "data" / "cinema.v4.candidate6.sqlite3"
    if not reference.is_file():
        pytest.skip("the reference database is not on this machine")
    tool = _tool_of(app.build_app({}))
    assert tool.original_language is False and "awards_ranking" not in tool.input_schema["properties"]["operation"]["enum"]
