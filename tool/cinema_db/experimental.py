"""The EXPERIMENTAL candidate 7 (phase 4 of docs/cinema_db/ORIGINAL_LANGUAGE_IMPLEMENTATION.md) and its feature flag.

The reference database stays candidate 6 (`cinema_db/harness/candidate.py`, its digest is unchanged). The flag `CINEMA_DB_ORIGINAL_LANGUAGE=1`
selects candidate 7 (schema 5, TMDb's original language per work) and turns on the original-language filter. Without the flag nothing here
is used. The file is identified read-only by its schema version and its stored data digest before the application starts.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

FLAG_ENV = "CINEMA_DB_ORIGINAL_LANGUAGE"
PATH_ENV = "CINEMA_DB_EXPERIMENTAL_PATH"  # optional: another folder for the same build (tests, a copy)
DEFAULT_PATH = (Path.home() / "Library" / "Application Support" / "NetflixScout" / "phase3_candidate7" / "build_a"
                / "cinema.v5.candidate7.sqlite3")  # outside the repository and outside iCloud: a build is never published from here
EXPECTED_SCHEMA = "5"
EXPECTED_DIGEST = "515c413590e03b25eb75a045aeb2ee1bc2aedfe407e6d0c940db88aa0ce06e9a"  # phase-3 build A and B (same digest, verified)


def check_file(path: Path | str) -> str | None:
    """None when `path` is the experimental candidate (schema 5 and the expected stored digest), else the reason. Read-only."""
    target = Path(path)
    if not target.is_file():
        return f"the experimental database {target} does not exist"
    try:
        conn = sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            info = dict(conn.execute("SELECT key, value FROM build_info").fetchall())
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return f"the experimental database cannot be read ({type(exc).__name__})"
    if info.get("schema_version") != EXPECTED_SCHEMA:
        return f"the experimental database has schema {info.get('schema_version')!r}, expected {EXPECTED_SCHEMA!r}"
    if info.get("content_sha256") != EXPECTED_DIGEST:
        return "the experimental database has a different data digest from the verified candidate 7"
    return None


# Relations that record the ORIGINAL language of a work (or its spoken languages). With the flag on, a free `sql` statement may not read them: the structured
# filter is the only way to filter by original language. Checked on the AST the validator builds, so joins, subqueries, CTEs and aliases are all covered.
# Found by reading the candidate-7 schema: only these two views (and their base tables) define a work-language column; `v_name` and `v_title_search` carry the
# language of NAMES, which is not the filter this rule protects, and stay open.
LANGUAGE_RELATIONS = frozenset({"work_language", "work_original_language", "v_work_language", "v_work_original_language"})


def blocked_language_relations(read: tuple[str, ...]) -> tuple[str, ...]:
    """The language relations among the relations a validated statement reads (empty when the statement is independent of work languages)."""
    return tuple(sorted(set(read) & LANGUAGE_RELATIONS))


if __name__ == "__main__":  # `python -m tool.cinema_db.experimental [PATH]`: exit 0 and print the path when it is the verified candidate 7, else exit 1 and print the reason (read-only)
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else str(DEFAULT_PATH)
    reason = check_file(target)
    print(reason if reason else target)
    sys.exit(1 if reason else 0)
