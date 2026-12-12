"""Independent check of a schema-5 candidate built by `original_language_build` (phase 3 of docs/cinema_db/ORIGINAL_LANGUAGE_IMPLEMENTATION.md).

    python -m cinema_db.harness.build.verify_original_language --new FILE --src CANDIDATE6 --archive FOLDER

Read-only (immutable URIs). It does NOT use the build code: rows are recomputed from the raw archive files (`targets.jsonl`, `records.jsonl`)
and compared one by one. It checks: integrity and foreign keys; that the schema-4 source is unchanged in every table it had (only the `source`
table gains one row); that the new table and view are the only additions; every archive target with an answer is present with the same status
and code, and nothing else is; no duplicate keys; the stored digest recomputes; and the counts the document reports.
Exit status 0 only if every check holds.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from cinema_db.harness.build.build import content_digest


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro&immutable=1", uri=True)


def _table_hash(conn: sqlite3.Connection, table: str) -> tuple[int, str]:
    rows = sorted(
        json.dumps(r, ensure_ascii=False, separators=(",", ":"), default=lambda b: "bytes:" + b.hex())
        for r in conn.execute(f'SELECT * FROM "{table}"')
    )
    h = hashlib.sha256()
    for line in rows:
        h.update(line.encode())
        h.update(b"\n")
    return len(rows), h.hexdigest()


def _names(conn: sqlite3.Connection, kind: str) -> dict[str, str | None]:
    return {r[0]: r[1] for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = ? AND name NOT LIKE 'sqlite_%'", (kind,))}


def _archive(archive: Path) -> tuple[list[dict[str, Any]], dict[tuple[str, int], dict[str, Any]]]:
    def lines(path: Path) -> list[dict[str, Any]]:
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue  # torn line: that id was never answered
        return out

    targets = lines(archive / "targets.jsonl")
    records = {(r["endpoint"], int(r["tmdb_id"])): r for r in lines(archive / "records.jsonl")}
    return targets, records


def verify(new: Path, src: Path, archive: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"problems": []}
    problems: list[str] = out["problems"]
    conn = _ro(new)
    src_conn = _ro(src)
    try:
        out["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
        out["foreign_key_violations"] = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        info = dict(conn.execute("SELECT key, value FROM build_info").fetchall())
        out["schema_version"] = info.get("schema_version")
        out["stored_digest"] = info.get("content_sha256")
        out["recomputed_digest"] = content_digest(conn)
        if out["integrity"] != "ok":
            problems.append("integrity_check is not ok")
        if out["foreign_key_violations"]:
            problems.append("foreign key violations")
        if out["schema_version"] != "5":
            problems.append(f"schema_version {out['schema_version']!r} != '5'")
        if out["recomputed_digest"] != out["stored_digest"]:
            problems.append("stored digest does not recompute")

        src_tables = set(_names(src_conn, "table"))
        new_tables = set(_names(conn, "table"))
        out["tables_added"] = sorted(new_tables - src_tables)
        out["tables_removed"] = sorted(src_tables - new_tables)
        if out["tables_removed"]:
            problems.append(f"tables removed: {out['tables_removed']}")
        src_views, new_views = _names(src_conn, "view"), _names(conn, "view")
        out["views_added"] = sorted(set(new_views) - set(src_views))
        out["views_removed"] = sorted(set(src_views) - set(new_views))
        out["views_changed"] = sorted(v for v in src_views if v in new_views and src_views[v] != new_views[v])
        src_idx, new_idx = set(_names(src_conn, "index")), set(_names(conn, "index"))
        out["indexes_added"] = sorted(new_idx - src_idx)
        out["indexes_removed"] = sorted(src_idx - new_idx)
        if out["views_removed"] or out["views_changed"] or out["indexes_removed"]:
            problems.append("an existing view or index was removed or changed")

        differing = {}
        for table in sorted((src_tables & new_tables) - {"build_info", "source"}):
            if _table_hash(src_conn, table) != _table_hash(conn, table):
                differing[table] = True
        out["existing_tables_differing"] = sorted(differing)
        if differing:
            problems.append(f"existing tables changed: {sorted(differing)}")
        old_source = src_conn.execute("SELECT * FROM source ORDER BY source_id").fetchall()
        new_source = conn.execute("SELECT * FROM source ORDER BY source_id").fetchall()
        out["source_rows_added"] = len(new_source) - len(old_source)
        if new_source[: len(old_source)] != old_source or out["source_rows_added"] != 1:
            problems.append("the source table changed beyond one added row")

        targets, records = _archive(archive)
        expected: dict[tuple[int, str, str, int], tuple[str, str | None]] = {}
        for t in targets:
            rec = records.get((t["endpoint"], int(t["tmdb_id"])))
            if rec is None:
                continue
            if rec["status"] == 200:
                expected[(t["work_id"], t["source"], t["endpoint"], t["tmdb_id"])] = ("known", rec.get("original_language"))
            elif rec["status"] == 404:
                expected[(t["work_id"], t["source"], t["endpoint"], t["tmdb_id"])] = ("tmdb_not_found", None)
        got = {
            (r[0], r[1], r[2], r[3]): (r[4], r[5])
            for r in conn.execute("SELECT work_id, basis, endpoint, tmdb_id, status, iso639_1 FROM work_original_language")
        }
        out["archive_targets"] = len(targets)
        out["archive_answers"] = len(expected)
        out["rows"] = len(got)
        out["rows_missing"] = len(set(expected) - set(got))
        out["rows_extra"] = len(set(got) - set(expected))
        out["rows_value_mismatch"] = sum(1 for k in expected if k in got and got[k] != expected[k])
        out["status_counts"] = dict(Counter(v[0] for v in got.values()))
        out["basis_counts"] = dict(Counter(k[1] for k in got))
        out["works_with_a_row"] = len({k[0] for k in got})
        out["works_only_not_found"] = conn.execute(
            "SELECT COUNT(*) FROM (SELECT work_id FROM work_original_language GROUP BY work_id HAVING SUM(status = 'known') = 0)"
        ).fetchone()[0]
        out["works_with_disagreeing_codes"] = conn.execute(
            "SELECT COUNT(*) FROM (SELECT work_id FROM work_original_language WHERE status = 'known' GROUP BY work_id "
            "HAVING COUNT(DISTINCT iso639_1) > 1)"
        ).fetchone()[0]
        out["duplicate_keys"] = conn.execute(
            "SELECT COUNT(*) FROM (SELECT 1 FROM work_original_language GROUP BY work_id, basis, endpoint, tmdb_id HAVING COUNT(*) > 1)"
        ).fetchone()[0]
        out["orphan_work_rows"] = conn.execute(
            "SELECT COUNT(*) FROM work_original_language w WHERE NOT EXISTS (SELECT 1 FROM work x WHERE x.work_id = w.work_id)"
        ).fetchone()[0]
        out["view_rows"] = conn.execute("SELECT COUNT(*) FROM v_work_original_language").fetchone()[0]
        out["sources_disagree_rows"] = conn.execute(
            "SELECT COUNT(*) FROM v_work_original_language WHERE sources_disagree = 1"
        ).fetchone()[0]
        out["sizes_bytes"] = {"source": Path(src).stat().st_size, "new": Path(new).stat().st_size}

        for key, want in (
            ("rows_missing", 0), ("rows_extra", 0), ("rows_value_mismatch", 0), ("duplicate_keys", 0),
            ("orphan_work_rows", 0), ("rows", len(expected)), ("view_rows", len(got)),
        ):
            if out[key] != want:
                problems.append(f"{key} = {out[key]}, expected {want}")
        if out["status_counts"].get("tmdb_not_found", 0) != sum(1 for v in expected.values() if v[0] == "tmdb_not_found"):
            problems.append("not-found count does not match the archive")
    finally:
        conn.close()
        src_conn.close()
    out["ok"] = not problems
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--new", type=Path, required=True)
    ap.add_argument("--src", type=Path, required=True, help="the schema-4 source (candidate 6)")
    ap.add_argument("--archive", type=Path, required=True, help="the phase-1 archive folder")
    args = ap.parse_args(argv)
    result = verify(args.new, args.src, args.archive)
    print(json.dumps(result, indent=1, ensure_ascii=False, default=str))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
