"""Schema 5 = schema 4 (v3 layer + MovieLens) + the ORIGINAL LANGUAGE from TMDb. Strictly ADDITIVE.

Why it exists: `work_language` / `v_work_language` list every language the catalogue links to a work, and the phase-3 builder writes all of them
with role `original` (Wikidata P364 and P407 mix spoken and original languages: *La ciociara* has Italian and German). That is kept as it is.
This layer adds what TMDb states as ONE `original_language` per film or series.

Nothing here changes an existing table, view, column or row, except one INSERT of the source row that describes TMDb.

Contents:
- `work_original_language`: one row per (work, basis). `basis` says which identifier of the work led to the answer: the work's own TMDb id
  (`db_column`), the TMDb id stored in the external-id table (`db_external`) or the id MovieLens gives for the same IMDb title (`movielens`).
  Two bases of one work can disagree, and a work can list two TMDb ids under the same basis (seven series do: the catalogue itself has
  two `tmdb_tv` ids for them). Every row stays; the view says when the codes disagree (`sources_disagree`). Nothing is corrected here.
- `status`: `known` (TMDb answered and gave a language code) or `tmdb_not_found` (TMDb answered 404 for that id). A work with NO row has no TMDb
  id in the catalogue: its absence says nothing about its language.
- `iso639_1`: the code TMDb gives, as it gives it (two lowercase letters). Codes that are not ISO 639-1 languages (`cn`, `xx`) are kept raw and
  have no English name in `language` (the view's `language` is then empty).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION_OL = 5
SOURCE_NAME = "tmdb-original-language"
SOURCE_URL = "https://www.themoviedb.org"
SOURCE_LICENSE = "TMDb API terms of use: attribution required, no redistribution of the data"
SOURCE_LICENSE_URL = "https://www.themoviedb.org/api-terms-of-use"
BASES = ("db_column", "db_external", "movielens")
ENDPOINTS = ("movie", "tv")
STATUSES = ("known", "tmdb_not_found")

TABLE_OL = """CREATE TABLE work_original_language (
        work_id INTEGER NOT NULL REFERENCES work(work_id),
        basis TEXT NOT NULL CHECK (basis IN ('db_column','db_external','movielens')),
        endpoint TEXT NOT NULL CHECK (endpoint IN ('movie','tv')),
        tmdb_id INTEGER NOT NULL CHECK (tmdb_id >= 1),
        status TEXT NOT NULL CHECK (status IN ('known','tmdb_not_found')),
        iso639_1 TEXT CHECK (iso639_1 IS NULL OR (length(iso639_1) = 2 AND iso639_1 NOT GLOB '*[^a-z]*')),
        source_id INTEGER NOT NULL REFERENCES source(source_id),
        retrieved_at TEXT NOT NULL CHECK (length(retrieved_at) > 0),
        PRIMARY KEY (work_id, basis, tmdb_id),
        CHECK ((status = 'known') = (iso639_1 IS NOT NULL))
    ) STRICT"""

VIEW_OL = """CREATE VIEW v_work_original_language AS
        SELECT x.work_id AS work_id, n.name AS work_title, w.release_year AS work_year, w.kind AS work_kind,
               x.basis AS basis, x.endpoint AS endpoint, x.tmdb_id AS tmdb_id, x.status AS status,
               x.iso639_1 AS iso639_1, l.label_en AS language,
               CASE WHEN (SELECT COUNT(DISTINCT y.iso639_1) FROM work_original_language y WHERE y.work_id = x.work_id) > 1 THEN 1 ELSE 0 END AS sources_disagree
        FROM work_original_language x
        JOIN work w ON w.work_id = x.work_id
        LEFT JOIN entity_name n ON n.entity_id = x.work_id AND n.is_primary = 1
        LEFT JOIN language l ON l.iso639_1 = x.iso639_1"""


def source_row_id(conn: sqlite3.Connection) -> int:
    """The `source` row of this layer; created once, with the next free id (never reuses another source's id)."""
    row = conn.execute("SELECT source_id FROM source WHERE name = ?", (SOURCE_NAME,)).fetchone()
    if row:
        return int(row[0])
    new_id = int(conn.execute("SELECT COALESCE(MAX(source_id), 0) + 1 FROM source").fetchone()[0])
    conn.execute(
        "INSERT INTO source (source_id, name, kind, url, license, license_url, usage_scope, attribution_required) "
        "VALUES (?, ?, 'dataset', ?, ?, ?, 'unverified', 1)",
        (new_id, SOURCE_NAME, SOURCE_URL, SOURCE_LICENSE, SOURCE_LICENSE_URL),
    )
    return new_id


def upgrade_to_v5(conn: sqlite3.Connection) -> None:
    """Add the table, the view and the source row to a schema-4 database, then declare schema 5. Refuses anything else."""
    version = conn.execute("SELECT value FROM build_info WHERE key = 'schema_version'").fetchone()
    if not version or str(version[0]) != "4":
        raise ValueError("schema 5 is built on schema 4 only")
    conn.execute(TABLE_OL)
    conn.execute(VIEW_OL)
    source_row_id(conn)
    conn.execute("UPDATE build_info SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION_OL),))


def create_v5_schema_only(path: str | Path) -> Path:
    """A schema-5 database with the structure and no rows (the same definitions the layer applies to a copy of the schema-4 file)."""
    from cinema_db.schema_v3 import create_v3_schema_only

    path = create_v3_schema_only(path, movielens=True)
    conn = sqlite3.connect(path)
    try:
        upgrade_to_v5(conn)
        conn.commit()
    finally:
        conn.close()
    return Path(path)
