"""Phase 3 build code (`cinema_db/harness/build/original_language_build.py`), offline on a miniature schema-4 file (invented data).

Checks: the source is only read and unchanged, the output is a new file that is schema 5, the data digest is stored and recomputes, two builds
give the same digest, a build never overwrites, and the archive is read as the phase-1 files are written (a torn line is skipped).
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from cinema_v3_support import build_v3

from cinema_db.harness.build import original_language_build as B
from cinema_db.harness.build.build import content_digest
from cinema_db.schema_ol import SCHEMA_VERSION_OL


@pytest.fixture()
def archive(tmp_path: Path) -> Path:
    folder = tmp_path / "archive"
    folder.mkdir()
    targets = [
        {"work_id": 101, "source": "db_column", "endpoint": "movie", "tmdb_id": 1001},
        {"work_id": 101, "source": "movielens", "endpoint": "movie", "tmdb_id": 1002},   # conflict kept
        {"work_id": 102, "source": "db_column", "endpoint": "movie", "tmdb_id": 1003},   # 404
        {"work_id": 110, "source": "db_external", "endpoint": "tv", "tmdb_id": 1100},    # a series
        {"work_id": 110, "source": "db_external", "endpoint": "tv", "tmdb_id": 1101},    # second TMDb id for the same series
    ]
    (folder / "targets.jsonl").write_text("".join(json.dumps(t) + "\n" for t in targets), encoding="utf-8")
    records = [
        {"endpoint": "movie", "tmdb_id": 1001, "status": 200, "original_language": "it", "fetched_at": "2026-12-09T00:00:01+00:00"},
        {"endpoint": "movie", "tmdb_id": 1002, "status": 200, "original_language": "de", "fetched_at": "2026-12-09T00:00:02+00:00"},
        {"endpoint": "movie", "tmdb_id": 1003, "status": 404, "original_language": None, "fetched_at": "2026-12-09T00:00:03+00:00"},
        {"endpoint": "tv", "tmdb_id": 1100, "status": 200, "original_language": "en", "fetched_at": "2026-12-09T00:00:04+00:00"},
    ]
    text = "".join(json.dumps(r) + "\n" for r in records) + '{"endpoint": "tv", "tmdb_id": 1101, "status'  # the last line is torn
    (folder / "records.jsonl").write_text(text, encoding="utf-8")
    return folder


@pytest.fixture()
def source(tmp_path: Path) -> Path:
    return build_v3(tmp_path / "candidate6_like.sqlite3", movielens=True)


def test_build_writes_a_new_schema_5_file_and_leaves_the_source_untouched(source: Path, archive: Path, tmp_path: Path):
    before = B.sha256_file(source)
    dst = tmp_path / "out" / "cand.sqlite3"
    result = B.build(source, dst, archive, log=lambda m: None, check_source=False)
    assert B.sha256_file(source) == before == result["source_sha256_before"] == result["source_sha256_after"]
    conn = sqlite3.connect(dst)
    assert conn.execute("SELECT value FROM build_info WHERE key = 'schema_version'").fetchone()[0] == str(SCHEMA_VERSION_OL)
    assert conn.execute("SELECT COUNT(*) FROM work_original_language").fetchone()[0] == 4  # the torn line is not an answer
    conn.close()


def test_the_stored_digest_recomputes_and_two_builds_agree(source: Path, archive: Path, tmp_path: Path):
    a = B.build(source, tmp_path / "a" / "c.sqlite3", archive, log=lambda m: None, check_source=False)
    b = B.build(source, tmp_path / "b" / "c.sqlite3", archive, log=lambda m: None, check_source=False)
    assert a["content_sha256"] == b["content_sha256"]
    for path, stored in ((tmp_path / "a" / "c.sqlite3", a["content_sha256"]), (tmp_path / "b" / "c.sqlite3", b["content_sha256"])):
        conn = sqlite3.connect(path)
        assert dict(conn.execute("SELECT key, value FROM build_info").fetchall())["content_sha256"] == stored
        assert content_digest(conn) == stored
        conn.close()


def test_a_build_never_overwrites(source: Path, archive: Path, tmp_path: Path):
    dst = tmp_path / "c.sqlite3"
    B.build(source, dst, archive, log=lambda m: None, check_source=False)
    with pytest.raises(FileExistsError):
        B.build(source, dst, archive, log=lambda m: None, check_source=False)


def test_the_archive_is_read_as_phase_1_writes_it(archive: Path):
    targets, records = B.load_archive(archive)
    assert len(targets) == 5 and ("tv", 1101) not in records  # the torn line did not become an answer
    assert records[("movie", 1003)]["status"] == 404


def test_the_independent_check_passes_a_clean_build_and_catches_a_changed_row(source: Path, archive: Path, tmp_path: Path):
    from cinema_db.harness.build import verify_original_language as V

    dst = tmp_path / "clean" / "c.sqlite3"
    B.build(source, dst, archive, log=lambda m: None, check_source=False)
    clean = V.verify(dst, source, archive)
    assert clean["ok"], clean["problems"]
    assert clean["rows"] == 4 and clean["works_only_not_found"] == 1 and clean["works_with_disagreeing_codes"] == 1

    altered = tmp_path / "altered" / "c.sqlite3"
    altered.parent.mkdir()
    altered.write_bytes(dst.read_bytes())
    conn = sqlite3.connect(altered)
    conn.execute("UPDATE work_original_language SET iso639_1 = 'fr' WHERE work_id = 101 AND basis = 'db_column'")
    conn.commit()
    conn.close()
    bad = V.verify(altered, source, archive)
    assert not bad["ok"]
    assert bad["rows_value_mismatch"] == 1 and any("digest" in p for p in bad["problems"])
