"""Phase 3 of docs/cinema_db/ORIGINAL_LANGUAGE_IMPLEMENTATION.md: build a schema-5 candidate from the schema-4 candidate 6 and the phase-1 archive.

    python -m cinema_db.harness.build.original_language_build --dst FOLDER      # one independent build into FOLDER

Rules:
- The source (candidate 6) is only READ: its SHA-256 is taken before and after, and it must still be the expected candidate.
- The output is a COPY of candidate 6 upgraded with `upgrade_to_v5` and then filled from the archive. Nothing else changes.
- The data digest is recomputed AFTER the rows are in, and stored in `build_info` together with the digest of the source and of the archive files.
- Nothing is published and nothing in the repository is written. Two builds into two folders must give the same data digest (reproducibility).
- The archive is read as plain JSON lines here (not through `tool/`: this module must not import the tools).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cinema_db.harness.build import original_language_layer as L
from cinema_db.harness.candidate import EXPECTED_PATH, identify
from cinema_db.schema_ol import source_row_id, upgrade_to_v5

ROOT = Path(__file__).resolve().parents[3]
APP_HOME = Path.home() / "Library" / "Application Support" / "NetflixScout"
DEFAULT_ARCHIVE = APP_HOME / "tmdb_original_language"
ARCHIVE_ENV = "TMDB_LANGUAGE_ARCHIVE"
CANDIDATE_NAME = "cinema.v5.candidate7.sqlite3"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _jsonl(path: Path) -> list[dict[str, Any]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue  # a torn last line: that id was never answered (phase 1 asks it again)
    return out


def load_archive(archive: Path) -> tuple[list[dict[str, Any]], dict[tuple[str, int], dict[str, Any]]]:
    targets = _jsonl(archive / "targets.jsonl")
    records: dict[tuple[str, int], dict[str, Any]] = {}
    for r in _jsonl(archive / "records.jsonl"):
        records[(r["endpoint"], int(r["tmdb_id"]))] = r  # a later line wins (none exists: phase 1 never rewrites an id)
    return targets, records


def build(src: Path, dst: Path, archive: Path, log=print, *, check_source: bool = True) -> dict[str, Any]:
    """One build of the schema-5 candidate into `dst` (a new file). Returns the facts of the build."""
    src, dst = Path(src), Path(dst)
    if dst.exists():
        raise FileExistsError(f"{dst} exists: a build never overwrites")
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if check_source:
        identify(src)  # the expected candidate 6: schema 4 and its recorded digest (tests on a miniature turn this off)
    src_sha_before = sha256_file(src)
    targets, records = load_archive(archive)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".building")
    if tmp.exists():
        tmp.unlink()
    shutil.copyfile(src, tmp)
    log(f"copied the source to {tmp.name}")
    conn = sqlite3.connect(tmp)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        upgrade_to_v5(conn)
        sid = source_row_id(conn)
        rows, report = L.rows_from_archive(targets, records, sid)
        log(f"rows to write: {len(rows)} ({report})")
        inserted = L.apply(conn, rows)
        if inserted != len(rows):
            raise RuntimeError(f"inserted {inserted} of {len(rows)} rows")
        from cinema_db.harness.build.build import content_digest

        digest = content_digest(conn)
        for key, value in (
            ("content_sha256", digest),
            ("derived_from", src.name),
            ("derived_from_sha256", src_sha_before),
            ("original_language_layer", "1"),
            ("original_language_targets_sha256", sha256_file(archive / "targets.jsonl")),
            ("original_language_records_sha256", sha256_file(archive / "records.jsonl")),
        ):
            conn.execute("INSERT OR REPLACE INTO build_info VALUES (?, ?)", (key, value))
        conn.commit()
    finally:
        conn.close()
    src_sha_after = sha256_file(src)
    if src_sha_after != src_sha_before:
        tmp.unlink()
        raise RuntimeError("the source candidate changed during the build: refusing the output")
    tmp.rename(dst)
    result = {
        "dst": str(dst), "started": started, "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "content_sha256": digest, "rows_written": inserted, "report": report,
        "source": str(src), "source_sha256_before": src_sha_before, "source_sha256_after": src_sha_after,
        "targets_sha256": sha256_file(archive / "targets.jsonl"), "records_sha256": sha256_file(archive / "records.jsonl"),
    }
    log(f"built {dst.name}: content_sha256 {digest}")
    return result


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dst", type=Path, required=True, help="folder for the candidate (outside the repository)")
    ap.add_argument("--src", type=Path, default=EXPECTED_PATH)
    ap.add_argument("--archive", type=Path, default=Path(os.environ.get(ARCHIVE_ENV) or DEFAULT_ARCHIVE))
    args = ap.parse_args(argv)
    result = build(args.src, args.dst / CANDIDATE_NAME, args.archive)
    (args.dst / "build_report.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("dst", "content_sha256", "rows_written")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
