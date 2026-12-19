"""Phase 4 of docs/cinema_db/ORIGINAL_LANGUAGE_IMPLEMENTATION.md: the original-language filter of `cinema_sql`, EXPERIMENTAL.

Offline cases run on a miniature schema-5 file (invented data, `tests/cinema_v3_support.build_v3` plus the schema-5 table): a work with two codes
that disagree (101: it and de), a work with one known code (103: de), a work without any row (104) and a work with a not-found row (102).
Real-data cases (candidate 7 and the reference candidate 6 under `cinema_db/data`) are skipped when the file is missing.

Without the flag nothing changes: the planner schema is the one it always was (its hash is pinned below) and the field is refused.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from cinema_v3_support import build_v3
from tool.cinema_db import experimental
from tool.cinema_db.config import load_cinema_db_config
from tool.cinema_db.models import CinemaSqlInput
from tool.cinema_db.tool import CinemaSqlTool, planner_schema
from tool.cinema_db.versions import has_original_language, policy_for_version, schema_version_of
from cinema_db.schema_ol import source_row_id, upgrade_to_v5

# The planner schema WITHOUT the flag: byte-identical to the schema before phase 4 (sha256 of the sorted JSON).
NO_FLAG_SCHEMA_SHA256 = "be9e62d1ef2e206584d73b952f4d0af611b822d13b4f8d0627a403c81f0bf1e5"
REAL_CANDIDATE7 = experimental.DEFAULT_PATH
REAL_CANDIDATE6 = Path(__file__).resolve().parents[1] / "cinema_db" / "data" / "cinema.v4.candidate6.sqlite3"
MAX_PLANNER_CHARS = 4100  # the limit of tests/test_cinema_sql_tool.py


def _compact(schema: dict) -> str:
    return json.dumps(schema, separators=(",", ":"))


@pytest.fixture()
def mini(tmp_path: Path) -> Path:
    """A schema-5 miniature: 101 conflicts (it vs de), 103 is de, 102 is not found, 104 has no row, 110 is en."""
    path = build_v3(tmp_path / "mini5.sqlite3", movielens=True)
    conn = sqlite3.connect(path)
    upgrade_to_v5(conn)
    sid = source_row_id(conn)
    rows = [
        (101, "db_column", "movie", 1001, "known", "it"),
        (101, "movielens", "movie", 1002, "known", "de"),
        (102, "db_column", "movie", 1003, "tmdb_not_found", None),
        (103, "db_column", "movie", 1004, "known", "de"),
        (110, "db_external", "tv", 1100, "known", "en"),
    ]
    conn.executemany(
        "INSERT INTO work_original_language (work_id, basis, endpoint, tmdb_id, status, iso639_1, source_id, retrieved_at) VALUES (?,?,?,?,?,?,?,'2026-12-09')",
        [(w, b, e, t, s, c, sid) for w, b, e, t, s, c in rows], )
    conn.commit()
    conn.close()
    return path


def _tool(path: Path, *, flag: bool = True) -> CinemaSqlTool:
    config = load_cinema_db_config({"enabled": True, "db_path": str(path), "max_queries_per_turn": 12, "default_limit": 25, "original_language": flag})
    return CinemaSqlTool(config=config)


def _work_ids(node) -> set[int]:
    """Every work_id that appears in a result, whatever list it sits in (the shapes differ by operation)."""
    found: set[int] = set()
    if isinstance(node, dict):
        if isinstance(node.get("work_id"), int):
            found.add(node["work_id"])
        for value in node.values():
            found |= _work_ids(value)
    elif isinstance(node, list):
        for value in node:
            found |= _work_ids(value)
    return found


# ---- the planner schema -----------------------------------------------------------------------------------------------------------------

def test_without_the_flag_the_planner_schema_is_unchanged_and_has_no_language_field():
    schema = planner_schema()
    assert "original_language" not in schema["properties"]
    assert hashlib.sha256(json.dumps(schema, sort_keys=True, ensure_ascii=False).encode()).hexdigest() == NO_FLAG_SCHEMA_SHA256
    assert len(_compact(schema)) < MAX_PLANNER_CHARS


def test_with_the_flag_the_field_is_described_and_both_schemas_stay_under_the_limit():
    schema = planner_schema(original_language=True)
    description = schema["properties"]["original_language"]["description"]
    assert "ISO 639-1" in description and "not spoken" in description
    assert len(_compact(schema)) < MAX_PLANNER_CHARS and len(_compact(planner_schema())) < MAX_PLANNER_CHARS


def test_the_flag_schema_keeps_every_operation_and_enum_of_the_plain_schema():
    plain, flagged = planner_schema(), planner_schema(original_language=True)
    assert plain["properties"]["operation"]["enum"] + ["awards_ranking", "compare"] == flagged["properties"]["operation"]["enum"]  # the ranking exists only with the flag
    assert set(plain["properties"]) <= set(flagged["properties"])


# ---- validation -------------------------------------------------------------------------------------------------------------------------

def test_the_code_is_checked_and_normalised():
    assert CinemaSqlInput(query="q", operation="filmography", person="x", original_language="DE").original_language == "de"
    for bad in ("cn", "xx", "german", "d", "de-DE", ""):
        with pytest.raises(ValidationError):
            CinemaSqlInput(query="q", operation="filmography", person="x", original_language=bad)


def test_the_filter_applies_only_to_the_lists_that_can_carry_it():
    assert CinemaSqlInput(query="q", operation="awards", award="Oscar", original_language="de")
    assert CinemaSqlInput(query="q", operation="ratings", original_language="de")
    assert CinemaSqlInput(query="q", operation="filmography", person="x", original_language="de")
    with pytest.raises(ValidationError):  # awards of one work: the work is already identified
        CinemaSqlInput(query="q", operation="awards", title="Dunkirk", original_language="de")
    with pytest.raises(ValidationError):  # ratings of one work
        CinemaSqlInput(query="q", operation="ratings", title="Dunkirk", original_language="de")
    with pytest.raises(ValidationError):  # not a list of works
        CinemaSqlInput(query="q", operation="find_work", title="Dunkirk", original_language="de")


# ---- the flag and the file ----------------------------------------------------------------------------------------------------------------

def test_without_the_flag_a_request_with_the_field_is_refused_and_the_tool_is_unchanged(mini: Path):
    tool = _tool(mini, flag=False)
    assert tool.original_language is False and "original_language" not in tool.input_schema["properties"]
    result = tool.run(query="q", params={"operation": "filmography", "person_id": 204, "original_language": "de"})
    assert result["metadata"]["cinema_db"]["error"] == "original_language_unavailable"


def test_with_the_flag_the_tool_reads_the_schema_5_file(mini: Path):
    tool = _tool(mini, flag=True)
    assert tool.original_language is True and "original_language" in tool.input_schema["properties"]
    assert has_original_language(policy_for_version(schema_version_of(mini)))


def test_the_flag_refuses_a_file_without_the_view(tmp_path: Path):
    path = build_v3(tmp_path / "schema4.sqlite3", movielens=True)  # schema 4 or lower: no original-language view
    assert not has_original_language(policy_for_version(schema_version_of(path)))
    with pytest.raises(ValueError):
        _tool(path, flag=True)


# ---- the filter itself (miniature) -------------------------------------------------------------------------------------------------------------

def test_a_work_with_two_codes_that_disagree_is_listed_under_neither(mini: Path):
    tool = _tool(mini)
    for code in ("it", "de"):
        result = tool.run(query="q", params={"operation": "filmography", "person_id": 201, "original_language": code})
        assert 101 not in _work_ids(result["metadata"]["cinema_db"]), code
    unfiltered = tool.run(query="q", params={"operation": "filmography", "person_id": 201})
    assert 101 in _work_ids(unfiltered["metadata"]["cinema_db"])  # the work exists; the filter declines to choose its language


def test_a_work_with_one_known_code_is_listed_under_that_code_only(mini: Path):
    tool = _tool(mini)
    de = tool.run(query="q", params={"operation": "filmography", "person_id": 204, "original_language": "de"})
    it = tool.run(query="q", params={"operation": "filmography", "person_id": 204, "original_language": "it"})
    assert 103 in _work_ids(de["metadata"]["cinema_db"])
    assert 103 not in _work_ids(it["metadata"]["cinema_db"])
    assert 101 not in _work_ids(de["metadata"]["cinema_db"])  # the conflict stays out here too


def test_a_work_without_a_known_code_is_left_out_of_every_language(mini: Path):
    tool = _tool(mini)
    unfiltered = tool.run(query="q", params={"operation": "filmography", "person_id": 205})
    assert 104 in _work_ids(unfiltered["metadata"]["cinema_db"])
    for code in ("de", "it", "en"):
        result = tool.run(query="q", params={"operation": "filmography", "person_id": 205, "original_language": code})
        assert 104 not in _work_ids(result["metadata"]["cinema_db"]), code


def test_a_work_recorded_as_not_found_is_not_listed_as_any_language(mini: Path):
    tool = _tool(mini)
    for code in ("de", "it"):
        result = tool.run(query="q", params={"operation": "filmography", "person_id": 201, "original_language": code})
        assert 102 not in _work_ids(result["metadata"]["cinema_db"])


def test_the_result_says_the_filter_was_applied(mini: Path):
    tool = _tool(mini)
    result = tool.run(query="q", params={"operation": "filmography", "person_id": 204, "original_language": "de"})
    assert "original_language" in [n["code"] for n in result["metadata"]["cinema_db"]["notes"]]


# ---- real data ---------------------------------------------------------------------------------------------------------------------------

real_candidate7 = pytest.mark.skipif(not REAL_CANDIDATE7.is_file(), reason="the experimental candidate 7 is not built here (phase 3)")


def _titles(result: dict) -> set[str]:
    rows = result["metadata"]["cinema_db"].get("results") or []
    return {r.get("work_title") for r in rows if r.get("work_title")}


@real_candidate7
def test_real_data_la_ciociara_is_italian_so_it_is_left_out_of_german_and_in_italian():
    tool = _tool(REAL_CANDIDATE7)
    de = tool.run(query="q", params={"operation": "awards", "award": "Oscar", "outcome": "won", "original_language": "de", "limit": 50})
    it = tool.run(query="q", params={"operation": "awards", "award": "Oscar", "outcome": "won", "original_language": "it", "limit": 50})
    assert "La ciociara" not in _titles(de)
    assert "La ciociara" in _titles(it)


@real_candidate7
def test_real_data_dunkirk_is_english_so_it_is_listed_in_english_and_left_out_of_german():
    # Dunkirk won Oscars at the 2018 ceremony; the year narrows the list so the check cannot pass by absence.
    tool = _tool(REAL_CANDIDATE7)
    base = {"operation": "awards", "award": "Oscar", "outcome": "won", "year_from": 2018, "year_to": 2018, "limit": 50}
    en = tool.run(query="q", params={**base, "original_language": "en"})
    de = tool.run(query="q", params={**base, "original_language": "de"})
    assert "Dunkirk" in _titles(en)
    assert "Dunkirk" not in _titles(de)


@real_candidate7
def test_real_data_le_vite_degli_altri_is_german_so_it_is_listed_in_german():
    tool = _tool(REAL_CANDIDATE7)
    de = tool.run(query="q", params={"operation": "awards", "award": "Oscar", "outcome": "won", "original_language": "de", "limit": 50})
    assert "Le vite degli altri" in _titles(de)


@real_candidate7
def test_real_data_a_winner_without_a_known_language_is_in_no_language_list():
    tool = _tool(REAL_CANDIDATE7)
    for code in ("de", "it", "en"):
        result = tool.run(query="q", params={"operation": "awards", "award": "Oscar", "outcome": "won", "original_language": code, "limit": 50})
        assert "Ciao, Varsavia" not in _titles(result), code


@real_candidate7
def test_real_data_every_listed_german_work_has_a_known_german_row():
    tool = _tool(REAL_CANDIDATE7)
    result = tool.run(query="q", params={"operation": "awards", "award": "Oscar", "outcome": "won", "original_language": "de", "limit": 50})
    ids = _work_ids(result["metadata"]["cinema_db"])
    assert ids
    conn = sqlite3.connect(f"file:{REAL_CANDIDATE7}?mode=ro&immutable=1", uri=True)
    try:
        for work_id in ids:
            codes = {r[0] for r in conn.execute("SELECT iso639_1 FROM work_original_language WHERE work_id = ? AND status = 'known'", (work_id,))}
            assert codes == {"de"}, work_id
    finally:
        conn.close()


# ---- configuration (flag, conflicts, startup guard) ---------------------------------------------------------------------------------------

def test_the_flag_selects_candidate_7_and_refuses_conflicts(monkeypatch):
    import app

    assert app.cinema_db_overrides({}) == {}  # unset: the reference file, as before
    on = app.cinema_db_overrides({"CINEMA_DB_ORIGINAL_LANGUAGE": "1"})["cinema_db"]
    assert on["enabled"] is True and on["original_language"] is True and on["db_path"] == str(experimental.DEFAULT_PATH)
    with pytest.raises(RuntimeError):  # another file together with the flag
        app.cinema_db_overrides({"CINEMA_DB_ORIGINAL_LANGUAGE": "1", "CINEMA_DB_PATH": "cinema_db/data/cinema.v4.candidate6.sqlite3"})
    with pytest.raises(RuntimeError):  # the database switched off together with the flag
        app.cinema_db_overrides({"CINEMA_DB_ORIGINAL_LANGUAGE": "1", "CINEMA_DB_ENABLED": "0"})


def test_the_flag_accepts_the_same_candidate_path_given_explicitly():
    import app

    same = app.cinema_db_overrides({"CINEMA_DB_ORIGINAL_LANGUAGE": "1", "CINEMA_DB_PATH": str(experimental.DEFAULT_PATH)})["cinema_db"]
    assert same["original_language"] is True


@pytest.mark.skipif(not REAL_CANDIDATE6.is_file(), reason="the reference candidate 6 is not in this checkout")
def test_the_experimental_check_rejects_the_reference_file():
    problem = experimental.check_file(REAL_CANDIDATE6)
    assert problem and "schema" in problem


def test_the_experimental_check_rejects_a_missing_file(tmp_path: Path):
    assert "does not exist" in experimental.check_file(tmp_path / "missing.sqlite3")


# ---- phase 4B: the planner prompt, the six live-evaluation cases, invariance without the flag ----------------------------------------

NO_FLAG_PLANNING_SHA256 = "2bdaf2997d3ee18e6b0c13e934e1f79589471b4ab523de999b9fb07c6e8b46e6"  # planning instructions with the default configuration, before phase 4B


def _built(tmp_path_or_db: Path | None, flag: bool):
    import app as A

    overrides: dict = {}
    if tmp_path_or_db is not None:
        overrides = {"cinema_db": {"enabled": True, "db_path": str(tmp_path_or_db), "original_language": flag}}
    return A.build_app(overrides)


def test_the_planner_learns_the_original_language_rule_only_with_the_flag(mini: Path):
    from planner_rules_v4 import ORIGINAL_LANGUAGE_RULE

    with_flag = _built(mini, flag=True)["config"]["orchestrator"]["tool_rules"]["cinema_sql"]
    without = _built(mini, flag=False)["config"]["orchestrator"]["tool_rules"]["cinema_sql"]
    assert ORIGINAL_LANGUAGE_RULE in with_flag
    assert ORIGINAL_LANGUAGE_RULE not in without


def test_the_flagged_rule_says_what_the_field_is_not_and_when_not_to_write_sql():
    from planner_rules_v4 import ORIGINAL_LANGUAGE_RULE as rule

    assert "NON per le lingue parlate" in rule and "NON scrivere operation sql" in rule
    assert "Oscar onorari" in rule and "ANNI DI CERIMONIA" in rule and "cortometraggi" in rule and "mai cn o xx" in rule


def test_the_flagged_planner_schema_stays_under_the_limit():
    from tool.cinema_db.tool import planner_schema

    assert len(json.dumps(planner_schema(original_language=True), separators=(",", ":"))) < MAX_PLANNER_CHARS


# Versioned, data-free schema-4 file (MovieLens views included): the test must not depend on the ignored local candidate 6.
SCHEMA_4_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "cinema_v4_schema_only.sqlite3"


def test_the_schema_4_fixture_is_minimal_and_holds_no_data():
    conn = sqlite3.connect(f"file:{SCHEMA_4_FIXTURE}?mode=ro", uri=True)
    try:
        assert conn.execute("SELECT value FROM build_info WHERE key='schema_version'").fetchone()[0] == "4"
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        definitions = {"build_info", "work_kind", "role_type", "relation_type", "id_scheme"}  # vocabularies of the schema itself
        filled = {t for t in tables if not t.startswith("entity_name_fts_") and conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]}
        assert filled == definitions  # every other table (works, people, credits, MovieLens rows...) is empty
        assert {"v_ml_movie", "v_ml_genre", "v_work_tag"} <= {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'")}
    finally:
        conn.close()


def test_without_the_flag_the_planning_instructions_are_byte_identical_to_before_phase_4b():
    import app as A

    # The default configuration, as it was before phase 4B, on the versioned schema-4 fixture (same planner text as candidate 6).
    built = A.build_app({"cinema_db": {"enabled": True, "db_path": str(SCHEMA_4_FIXTURE)}})
    orch = built["orchestrator"]
    planning = orch._planning_instructions(orch.orchestrator_config.get("allowed_tools"), "", None)
    assert hashlib.sha256(planning.encode()).hexdigest() == NO_FLAG_PLANNING_SHA256


# The six cases of the live evaluation (docs/cinema_db/ORIGINAL_LANGUAGE_IMPLEMENTATION.md, section 14). Expected sets come from the
# structured filter on candidate 7 with the arguments the rule asks the planner to use (awards or ratings with original_language).

def _awards(tool: CinemaSqlTool, **params) -> set[str]:
    m = tool.run(query="q", params={"operation": "awards", "award": "Oscar", "outcome": "won", "limit": 50, **params})["metadata"]["cinema_db"]
    return {r["work_title"] for r in m.get("results", [])}


@real_candidate7
def test_live_case_1_german_original_oscar_winners():  # C1
    tool = _tool(REAL_CANDIDATE7)
    de = _awards(tool, original_language="de")
    assert {"Il tamburo di latta", "Le vite degli altri", "Nowhere in Africa"} <= de
    assert "La ciociara" not in de and "Dunkirk" not in de


@real_candidate7
def test_live_case_2_italian_original_oscar_winners_include_honorary_awards():  # C2
    tool = _tool(REAL_CANDIDATE7)
    it = _awards(tool, original_language="it")
    assert {"La ciociara", "Ladri di biciclette", "Sciuscià"} <= it  # the two honorary awards are recorded under another award name
    assert "Dunkirk" not in it


@real_candidate7
def test_live_case_3_german_original_winners_in_a_ceremony_range():  # C3
    tool = _tool(REAL_CANDIDATE7)
    assert _awards(tool, original_language="de", year_from=2005, year_to=2008) == {"Le vite degli altri", "Il falsario - Operazione Bernhard"}


@real_candidate7
def test_live_case_4_english_winners_of_the_2018_ceremony():  # C4: the year is the ceremony year (films of 2017)
    tool = _tool(REAL_CANDIDATE7)
    en = _awards(tool, original_language="en", year_from=2018, year_to=2018)
    assert "Dunkirk" in en and len(en) == 9
    assert "Dunkirk" not in _awards(tool, original_language="de", year_from=2018, year_to=2018)


@real_candidate7
def test_live_case_5_german_original_films_by_imdb_rating_use_the_ratings_operation():  # C5: no hand-written source name
    tool = _tool(REAL_CANDIDATE7)
    m = tool.run(query="q", params={"operation": "ratings", "type": "film", "original_language": "de", "min_votes": 1000})["metadata"]["cinema_db"]
    assert m["status"] == "ok" and m.get("ranking")
    assert all(r.get("title") and r.get("rating") is not None for r in m["ranking"])
    assert "Le vite degli altri" in {r["title"] for r in m["ranking"]}


@real_candidate7
def test_live_case_6_directors_german_original_films():  # C6
    tool = _tool(REAL_CANDIDATE7)
    m = tool.run(query="q", params={"operation": "filmography", "person": "Florian Henckel von Donnersmarck", "role": "director",
                                    "type": "film", "original_language": "de"})["metadata"]["cinema_db"]
    assert {w["title"] for w in m["works"]} == {"Le vite degli altri", "Opera senza autore"}


# ---- phase 4C: free SQL may not bypass the original-language filter (flag on); unchanged without the flag ----------------------------

BYPASS_QUICK_AND_KERMESSE = (
    "SELECT DISTINCT l.work_id, w.title FROM v_work_original_language AS l JOIN v_work AS w ON w.work_id = l.work_id "
    "WHERE l.iso639_1 = 'de' AND l.work_id IN (SELECT work_id FROM v_work_original_language GROUP BY work_id HAVING COUNT(DISTINCT iso639_1) > 1) LIMIT 50"
)
BLOCKED = "original_language_blocked"


def _sql(tool: CinemaSqlTool, statement: str) -> dict:
    return tool.run(query="free sql", params={"operation": "sql", "sql": statement, "params": []})["metadata"]["cinema_db"]


@real_candidate7
def test_bypass_quick_and_la_kermesse_eroica_are_blocked_with_the_flag():
    tool = _tool(REAL_CANDIDATE7)
    m = _sql(tool, BYPASS_QUICK_AND_KERMESSE)
    assert m["status"] == "error" and m["error"] == BLOCKED
    assert "rows" not in m and "results" not in m  # no row at all reaches the planner


@real_candidate7
def test_the_quick_and_kermesse_bypass_runs_without_the_flag_as_before():
    tool = _tool(REAL_CANDIDATE7, flag=False)
    m = _sql(tool, BYPASS_QUICK_AND_KERMESSE)
    assert m["status"] == "ok"
    rows = m.get("rows") or []  # the free-SQL result shape: the rows of the statement
    assert {"Quick", "La kermesse eroica"} <= {r["title"] for r in rows}


BYPASS_VARIANTS = {
    "alias": "SELECT x.work_id FROM v_work_original_language AS x WHERE x.iso639_1 = 'de' LIMIT 5",
    "cte": "WITH g AS (SELECT work_id FROM v_work_original_language WHERE iso639_1 = 'de') SELECT work_id FROM g LIMIT 5",
    "subquery": "SELECT w.work_id FROM v_work AS w WHERE w.work_id IN (SELECT work_id FROM v_work_original_language WHERE iso639_1 = 'de') LIMIT 5",
    "join_award": ("SELECT a.work_title FROM v_award_result AS a JOIN v_work_original_language AS l ON l.work_id = a.work_id "
                   "WHERE l.iso639_1 = 'de' LIMIT 5"),
    "spoken_view": "SELECT w.work_id FROM v_work_language AS w WHERE w.iso639_1 = 'de' LIMIT 5",
    "union": ("SELECT work_id FROM v_work WHERE kind = 'film' UNION SELECT work_id FROM v_work_original_language WHERE iso639_1 = 'de' LIMIT 5"),
    "exists": ("SELECT w.work_id FROM v_work AS w WHERE EXISTS (SELECT 1 FROM v_work_original_language AS l "
               "WHERE l.work_id = w.work_id AND l.iso639_1 = 'de') LIMIT 5"),
    "base_table": "SELECT work_id FROM work_original_language WHERE iso639_1 = 'de' LIMIT 5",
}


@pytest.mark.parametrize("name", sorted(BYPASS_VARIANTS))
def test_every_route_to_a_language_relation_is_blocked_with_the_flag(mini: Path, name: str):
    tool = _tool(mini)
    m = _sql(tool, BYPASS_VARIANTS[name])
    assert m["status"] == "error", name
    # EXISTS is refused by the validator before the language check (it is not an allowed construct): the statement still returns nothing.
    assert m["error"] in {BLOCKED, "rejected:table_not_allowed", "rejected:function_not_allowed"}, (name, m["error"])


def test_a_free_statement_that_reads_no_language_relation_still_runs_with_the_flag(mini: Path):
    tool = _tool(mini)
    for statement in (
        "SELECT w.work_id, w.title FROM v_work AS w WHERE w.work_id IS NOT NULL LIMIT 3",
        "SELECT a.work_title FROM v_award_result AS a WHERE a.outcome = 'won' LIMIT 3",
        "SELECT v.work_id FROM v_work_rating AS v WHERE v.rating IS NOT NULL LIMIT 3",
    ):
        m = _sql(tool, statement)
        assert m["status"] != "error", statement


@real_candidate7
def test_the_structured_filter_still_works_with_the_block_in_place():
    tool = _tool(REAL_CANDIDATE7)
    assert _awards(tool, original_language="de") >= {"Le vite degli altri", "Il tamburo di latta", "Nowhere in Africa"}
    assert "Le vite degli altri" in {r["title"] for r in tool.run(query="q", params={"operation": "ratings", "type": "film", "original_language": "de",
                                                                                     "min_votes": 1000})["metadata"]["cinema_db"]["ranking"]}


def test_the_block_is_listed_in_the_experimental_module_and_covers_the_language_relations():
    from tool.cinema_db.experimental import LANGUAGE_RELATIONS, blocked_language_relations

    assert LANGUAGE_RELATIONS == {"work_language", "work_original_language", "v_work_language", "v_work_original_language"}
    assert blocked_language_relations(("v_work", "v_work_original_language")) == ("v_work_original_language",)
    assert blocked_language_relations(("v_work", "v_name")) == ()
