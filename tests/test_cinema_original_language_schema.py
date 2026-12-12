"""Schema 5 (TMDb original language), offline, on a miniature database with invented data (`cinema_v3_support.build_v3`).

Checks: the change is additive (every existing view keeps its SQL), the generated policy is current, the constraints hold, the archive is
mapped without inventing anything, the view shows conflicts without choosing, `work_language` is untouched, schema 4 keeps working as before,
and `cinema_sql` can read the new view through the approved policy.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from cinema_v3_support import build_v3

from cinema_db.harness.build import original_language_layer as L
from cinema_db.harness.schema import generate as G
from cinema_db.schema_ol import SCHEMA_VERSION_OL, create_v5_schema_only, source_row_id, upgrade_to_v5
from tool.cinema_db.config import CinemaDbConfig
from tool.cinema_db.tool import CinemaSqlTool
from tool.cinema_db.versions import has_movielens, has_original_language, policy_for_version, schema_version_of


def _view_sql(path: Path) -> dict[str, str]:
    conn = sqlite3.connect(path)
    try:
        return {name: sql for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'view'")}
    finally:
        conn.close()


@pytest.fixture()
def v4_file(tmp_path: Path) -> Path:
    return build_v3(tmp_path / "v4.sqlite3", movielens=True)


@pytest.fixture()
def v5_file(v4_file: Path, tmp_path: Path) -> Path:
    """A schema-4 miniature upgraded to schema 5 (the same function the phase-3 build will use on a copy)."""
    path = tmp_path / "v5.sqlite3"
    path.write_bytes(v4_file.read_bytes())
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    upgrade_to_v5(conn)
    for iso, label, lid in (("it", "Italian", 901), ("de", "German", 902), ("en", "English", 903)):
        conn.execute("INSERT INTO language (language_id, iso639_1, iso639_3, label_en, label_it, wikidata_id, source_id) VALUES (?,?,?,?,?,?,1)",
                     (lid, iso, None, label, None, f"Q{lid}"))
    conn.commit()
    conn.close()
    return path


def test_the_change_is_additive_every_existing_view_keeps_its_sql(v4_file: Path, tmp_path: Path):
    v5 = create_v5_schema_only(tmp_path / "schema_only_v5.sqlite3")
    before, after = _view_sql(v4_file), _view_sql(v5)
    for name, sql in before.items():
        assert after.get(name) == sql, f"view {name} changed"
    assert set(after) - set(before) == {"v_work_original_language"}
    conn = sqlite3.connect(v5)
    assert conn.execute("SELECT value FROM build_info WHERE key = 'schema_version'").fetchone()[0] == str(SCHEMA_VERSION_OL) == "5"
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "work_original_language" in tables and "work_language" in tables
    assert conn.execute("SELECT name FROM source WHERE name = 'tmdb-original-language'").fetchone() is not None
    conn.close()


def test_the_generated_policies_are_current_and_v4_is_unchanged():
    assert G.POLICY_V5.read_text(encoding="utf-8") == G.generate_v5_policy()
    assert G.POLICY_V4.read_text(encoding="utf-8") == G.generate_v3_policy(movielens=True)


def test_constraints_refuse_what_the_layer_must_never_store(v5_file: Path):
    conn = sqlite3.connect(v5_file)
    conn.execute("PRAGMA foreign_keys = ON")
    ok = ("INSERT INTO work_original_language (work_id, basis, endpoint, tmdb_id, status, iso639_1, source_id, retrieved_at) "
          "VALUES (?, ?, ?, ?, ?, ?, (SELECT source_id FROM source WHERE name = 'tmdb-original-language'), '2026-12-09T00:00:00+00:00')")
    bad = [
        (101, "db_column", "movie", 1, "known", None),          # known without a code
        (101, "db_column", "movie", 1, "tmdb_not_found", "it"),  # not found with a code
        (101, "db_column", "movie", 1, "known", "IT"),           # not lower case
        (101, "db_column", "movie", 1, "known", "ita"),          # not two letters
        (101, "other", "movie", 1, "known", "it"),               # unknown basis
        (101, "db_column", "film", 1, "known", "it"),            # unknown endpoint
        (101, "db_column", "movie", 0, "known", "it"),           # tmdb id must be positive
        (999, "db_column", "movie", 1, "known", "it"),           # work does not exist
    ]
    for args in bad:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(ok, args)
    conn.execute(ok, (101, "db_column", "movie", 1, "known", "it"))
    with pytest.raises(sqlite3.IntegrityError):  # one row per (work, basis, TMDb id)
        conn.execute(ok, (101, "db_column", "movie", 1, "known", "de"))
    conn.execute(ok, (101, "db_column", "movie", 2, "known", "de"))  # the same basis may list a second TMDb id
    conn.close()


def test_the_archive_is_mapped_without_inventing_anything():
    targets = [
        {"work_id": 1, "source": "db_column", "endpoint": "movie", "tmdb_id": 10},
        {"work_id": 1, "source": "movielens", "endpoint": "movie", "tmdb_id": 11},   # a conflict: both kept
        {"work_id": 2, "source": "db_column", "endpoint": "movie", "tmdb_id": 20},   # 404
        {"work_id": 3, "source": "db_column", "endpoint": "movie", "tmdb_id": 30},   # never fetched
        {"work_id": 4, "source": "db_column", "endpoint": "movie", "tmdb_id": 40},   # 'cn' kept raw
        {"work_id": 5, "source": "db_external", "endpoint": "tv", "tmdb_id": 50},    # a series
    ]
    records = {
        ("movie", 10): {"status": 200, "original_language": "it", "fetched_at": "t"},
        ("movie", 11): {"status": 200, "original_language": "de", "fetched_at": "t"},
        ("movie", 20): {"status": 404, "original_language": None, "fetched_at": "t"},
        ("movie", 40): {"status": 200, "original_language": "cn", "fetched_at": "t"},
        ("tv", 50): {"status": 200, "original_language": "ko", "fetched_at": "t"},
    }
    rows, report = L.rows_from_archive(targets, records, source_id=9)
    assert report == {"known": 4, "tmdb_not_found": 1, "not_fetched": 1}
    by_key = {(r[0], r[1]): r for r in rows}
    assert by_key[(1, "db_column")][4:6] == ("known", "it") and by_key[(1, "movielens")][4:6] == ("known", "de")
    assert by_key[(2, "db_column")][4:6] == ("tmdb_not_found", None)
    assert by_key[(4, "db_column")][5] == "cn"
    assert (3, "db_column") not in by_key


def test_the_mapping_refuses_what_it_cannot_state():
    with pytest.raises(ValueError):  # the same target listed twice
        L.rows_from_archive([{"work_id": 1, "source": "db_column", "endpoint": "movie", "tmdb_id": 1},
                             {"work_id": 1, "source": "db_column", "endpoint": "movie", "tmdb_id": 1}],
                            {("movie", 1): {"status": 200, "original_language": "it"}}, 9)
    # two TMDb ids under one basis are NOT refused: the catalogue lists both (seven series), both are kept
    rows, _ = L.rows_from_archive([{"work_id": 1, "source": "db_external", "endpoint": "tv", "tmdb_id": 1},
                                   {"work_id": 1, "source": "db_external", "endpoint": "tv", "tmdb_id": 2}],
                                  {("tv", 1): {"status": 200, "original_language": "en"}, ("tv", 2): {"status": 200, "original_language": "es"}}, 9)
    assert len(rows) == 2
    with pytest.raises(ValueError):  # 200 without a code is never turned into a language
        L.rows_from_archive([{"work_id": 1, "source": "db_column", "endpoint": "movie", "tmdb_id": 1}],
                            {("movie", 1): {"status": 200, "original_language": None}}, 9)


def test_the_view_shows_the_conflict_and_never_chooses_and_work_language_is_untouched(v5_file: Path):
    conn = sqlite3.connect(v5_file)
    conn.execute("PRAGMA foreign_keys = ON")
    wl_before = conn.execute("SELECT COUNT(*) FROM work_language").fetchone()[0]
    sid = source_row_id(conn)
    rows = [
        (101, "db_column", "movie", 1, "known", "it", sid, "t"),
        (101, "movielens", "movie", 2, "known", "de", sid, "t"),   # disagrees with the row above
        (102, "db_column", "movie", 3, "tmdb_not_found", None, sid, "t"),
        (103, "db_column", "movie", 4, "known", "en", sid, "t"),
        (104, "db_column", "movie", 5, "known", "cn", sid, "t"),   # not an ISO 639-1 language: no English name
    ]
    assert L.apply(conn, rows) == 5
    with pytest.raises(sqlite3.IntegrityError):  # never replace
        L.apply(conn, rows[:1])
    result = L.check(conn)
    assert result["problems"] == []
    assert result["counts"] == {"rows": 5, "known": 4, "tmdb_not_found": 1, "works": 4, "works_only_not_found": 1, "works_sources_disagree": 1}
    conn.row_factory = sqlite3.Row
    view = {(r["work_id"], r["basis"]): dict(r) for r in conn.execute("SELECT * FROM v_work_original_language")}
    conn.row_factory = None
    assert view[(101, "db_column")]["sources_disagree"] == 1 and view[(101, "movielens")]["sources_disagree"] == 1  # both rows, flagged
    assert view[(101, "db_column")]["iso639_1"] == "it" and view[(101, "db_column")]["language"] == "Italian"
    assert view[(101, "movielens")]["iso639_1"] == "de" and view[(101, "movielens")]["language"] == "German"
    assert view[(102, "db_column")]["status"] == "tmdb_not_found" and view[(102, "db_column")]["language"] is None
    assert view[(103, "db_column")]["sources_disagree"] == 0 and view[(103, "db_column")]["language"] == "English"
    assert view[(104, "db_column")]["iso639_1"] == "cn" and view[(104, "db_column")]["language"] is None   # raw code, no invented name
    assert view[(101, "db_column")]["work_title"] == "Alpha Film" and view[(101, "db_column")]["work_kind"] == "film"
    assert conn.execute("SELECT COUNT(*) FROM work_language").fetchone()[0] == wl_before
    conn.close()


def test_rollback_schema_4_keeps_its_policy_and_a_schema_5_file_is_read_with_both_features(v4_file: Path, v5_file: Path):
    assert schema_version_of(v4_file) == 4 and not has_original_language(policy_for_version(4)) and has_movielens(policy_for_version(4))
    assert schema_version_of(v5_file) == 5 and has_original_language(policy_for_version(5)) and has_movielens(policy_for_version(5))
    tool = CinemaSqlTool(config=CinemaDbConfig(enabled=True, db_path=str(v5_file), max_queries_per_turn=5, default_limit=25))
    assert tool.movielens and tool.schema == 3
    assert "v_work_original_language" in tool.policy.view_names


def test_cinema_sql_reads_the_new_view_through_the_approved_policy(v5_file: Path):
    conn = sqlite3.connect(v5_file)
    conn.execute("PRAGMA foreign_keys = ON")
    sid = source_row_id(conn)
    L.apply(conn, [(101, "db_column", "movie", 1, "known", "it", sid, "t"), (101, "movielens", "movie", 2, "known", "de", sid, "t")])
    conn.commit()
    conn.close()
    tool = CinemaSqlTool(config=CinemaDbConfig(enabled=True, db_path=str(v5_file), max_queries_per_turn=5, default_limit=25))
    result = tool.run(query="q", params={"operation": "sql", "sql": "SELECT work_title, basis, iso639_1 FROM v_work_original_language WHERE iso639_1 = ? LIMIT 10",
                                         "params": ["de"]})
    body = result["metadata"]["cinema_db"]
    rows = body.get("rows") or body.get("results") or []
    assert rows and any(str(v) == "de" for row in rows for v in (row.values() if isinstance(row, dict) else row))
    assert SCHEMA_VERSION_OL == 5
