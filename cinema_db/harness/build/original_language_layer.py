"""Turns the phase-1 archive (targets.jsonl + records.jsonl of cinema_db/harness/acquire/tmdb_original_language.py) into the rows of
`work_original_language` (schema 5). Phase 2 ships the code and its tests; the build on a copy of the schema-4 file is phase 3.

- `rows_from_archive` is pure: no file, no database. It refuses what it cannot state exactly (two targets of one work with the same basis,
  a 200 answer without a code), and it reports what it leaves out (a target never fetched, an answer of another kind) instead of guessing.
- `apply` inserts into a connection the caller opened. It never creates or replaces rows of another table, and it never corrects a conflict.
- `check` reads the result: foreign keys, counts, one row per (work, basis), the view agrees with the table.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from cinema_db.schema_ol import BASES, ENDPOINTS

Row = tuple[int, str, str, int, str, str | None, int, str]


def rows_from_archive(targets: Iterable[Mapping[str, Any]], records: Mapping[tuple[str, int], Mapping[str, Any]],
                      source_id: int) -> tuple[list[Row], dict[str, int]]:
    """One row per (work, basis) that has an answer. Returns (rows, report) where report counts every target that was left out and why."""
    report: Counter[str] = Counter()
    rows: list[Row] = []
    seen: set[tuple[int, str, str, int]] = set()
    for t in targets:
        work_id, basis, endpoint, tmdb_id = int(t["work_id"]), str(t["source"]), str(t["endpoint"]), int(t["tmdb_id"])
        if basis not in BASES or endpoint not in ENDPOINTS:
            raise ValueError(f"unknown basis or endpoint in the targets: {basis!r} {endpoint!r}")
        key = (work_id, basis, endpoint, tmdb_id)
        if key in seen:
            raise ValueError(f"target {key} listed twice: the schema allows one row per (work, basis, TMDb id)")
        seen.add(key)
        record = records.get((endpoint, tmdb_id))
        if record is None:
            report["not_fetched"] += 1
            continue
        status = record.get("status")
        retrieved_at = str(record.get("fetched_at") or "")
        if status == 200:
            code = record.get("original_language")
            if not isinstance(code, str) or not code:
                raise ValueError(f"TMDb answered 200 without a language for {endpoint} {tmdb_id}: refusing to invent one")
            rows.append((work_id, basis, endpoint, tmdb_id, "known", code, source_id, retrieved_at))
            report["known"] += 1
        elif status == 404:
            rows.append((work_id, basis, endpoint, tmdb_id, "tmdb_not_found", None, source_id, retrieved_at))
            report["tmdb_not_found"] += 1
        else:
            report["other_status_left_out"] += 1
    return rows, dict(report)


def apply(conn: sqlite3.Connection, rows: Iterable[Row]) -> int:
    """Insert the rows (never replace). The caller owns the transaction."""
    before = conn.total_changes
    conn.executemany(
        "INSERT INTO work_original_language (work_id, basis, endpoint, tmdb_id, status, iso639_1, source_id, retrieved_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        list(rows),
    )
    return conn.total_changes - before


def check(conn: sqlite3.Connection) -> dict[str, Any]:
    """Integrity of the layer in a database: problems (must be empty) and counts (for the report)."""
    problems: list[str] = []
    fk = conn.execute("PRAGMA foreign_key_check(work_original_language)").fetchall()
    if fk:
        problems.append(f"foreign keys broken: {len(fk)}")
    total = conn.execute("SELECT COUNT(*) FROM work_original_language").fetchone()[0]
    view = conn.execute("SELECT COUNT(*) FROM v_work_original_language").fetchone()[0]
    if view != total:
        problems.append(f"the view has {view} rows, the table {total}")
    dup = conn.execute("SELECT COUNT(*) FROM (SELECT work_id, basis, tmdb_id FROM work_original_language GROUP BY 1, 2, 3 HAVING COUNT(*) > 1)").fetchone()[0]
    if dup:
        problems.append(f"{dup} (work, basis, TMDb id) triples repeated")
    counts = {
        "rows": total,
        "known": conn.execute("SELECT COUNT(*) FROM work_original_language WHERE status = 'known'").fetchone()[0],
        "tmdb_not_found": conn.execute("SELECT COUNT(*) FROM work_original_language WHERE status = 'tmdb_not_found'").fetchone()[0],
        "works": conn.execute("SELECT COUNT(DISTINCT work_id) FROM work_original_language").fetchone()[0],
        "works_only_not_found": conn.execute(
            "SELECT COUNT(*) FROM (SELECT work_id FROM work_original_language GROUP BY work_id HAVING SUM(status = 'known') = 0)").fetchone()[0],
        "works_sources_disagree": conn.execute(
            "SELECT COUNT(*) FROM (SELECT work_id FROM work_original_language WHERE status = 'known' GROUP BY work_id "
            "HAVING COUNT(DISTINCT iso639_1) > 1)").fetchone()[0],
    }
    return {"problems": problems, "counts": counts}
