"""Offline tests of cinema_db/harness/acquire/tmdb_original_language.py (phase 1 of ORIGINAL_LANGUAGE_IMPLEMENTATION.md).

No network: the transport is a fake. The secret is a made-up value and must never appear in any file the run writes.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from cinema_db.harness.acquire import tmdb_original_language as T
from tool.tmdb.auth import AuthMode, TmdbCredentials

SECRET = "SECRETKEY123"
CREDS = TmdbCredentials(secret=SECRET, base_url="https://api.themoviedb.org/3", mode=AuthMode.query)


def _body(lang: str | None) -> bytes:
    return json.dumps({"id": 1, "original_language": lang} if lang else {"id": 1}).encode()


def _db(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE v_work (work_id INTEGER, kind TEXT, imdb_id TEXT, tmdb_id INTEGER);
        CREATE TABLE v_external_id (entity_id INTEGER, entity_type TEXT, scheme TEXT, value TEXT);
        INSERT INTO v_work VALUES (1,'film','tt0000001',10), (2,'film','tt0000002',20), (3,'film','tt0000003',NULL),
                                  (4,'series','tt0000004',NULL), (5,'season',NULL,NULL), (6,'film','tt0000006',NULL);
        INSERT INTO v_external_id VALUES (1,'work','tmdb_movie','10'), (2,'work','tmdb_movie','21'),
                                         (4,'work','tmdb_tv','99'), (5,'work','tmdb_tv','98'), (6,'work','tmdb_movie','60');
    """)
    conn.commit()
    conn.close()
    return path


def _links(path: Path) -> Path:
    path.write_text("movieId,imdbId,tmdbId\n1,0000002,22\n2,0000003,30\n3,0000006,61\n4,0000009,\n", encoding="utf-8")
    return path


def test_targets_keep_every_candidate_id_and_skip_other_kinds(tmp_path: Path) -> None:
    db = _db(tmp_path / "c.sqlite3")
    links = T.movielens_links(_links(tmp_path / "links.csv"))
    conn = sqlite3.connect(db)
    targets = T.build_targets(conn, links)
    conn.close()
    got = {(t.endpoint, t.tmdb_id, t.work_id, t.source) for t in targets}
    assert ("movie", 10, 1, "db_column") in got
    assert ("movie", 20, 2, "db_column") in got and ("movie", 21, 2, "db_external") in got   # conflict: both kept
    assert ("movie", 22, 2, "movielens") in got                                               # ML id != both db ids
    assert ("movie", 30, 3, "movielens") in got                                               # no db id at all: ML only
    assert ("movie", 60, 6, "db_external") in got and ("movie", 61, 6, "movielens") in got    # external vs ML conflict
    assert ("tv", 99, 4, "db_external") in got                                                # series by tmdb_tv
    assert not any(t.work_id == 5 for t in targets)                                           # 'season' is not fetched
    assert ("movie", 10, 1, "db_external") not in got                                         # same id: not duplicated


def test_unique_requests_fetches_each_endpoint_id_once() -> None:
    ts = [T.Target("movie", 10, 1, "db_column"), T.Target("movie", 10, 2, "db_external"), T.Target("tv", 10, 3, "db_external")]
    assert T.unique_requests(ts) == [("movie", 10), ("tv", 10)]


def test_retry_wait_honours_retry_after_and_caps() -> None:
    assert T.retry_wait(0, "3") == 3.0
    assert T.retry_wait(0, "0") == 1.0
    assert T.retry_wait(2, "abc") == 4.0
    assert T.retry_wait(10, None) == T.MAX_WAIT


def test_answer_rules() -> None:
    assert T.answer_from(200, _body("it")) == {"status": 200, "original_language": "it"}
    assert T.answer_from(200, _body(None)) == {"status": 200, "original_language": None}
    assert T.answer_from(404, b"") == {"status": 404, "original_language": None}
    assert T.answer_from(500, b"") is None
    assert T.answer_from(200, b"<html>") is None
    assert T.answer_from(200, b"[1]") is None


def test_fetch_retries_429_then_records(monkeypatch) -> None:
    waits: list[float] = []
    seq = iter([(429, b"", "2"), (200, _body("de"), None)])
    rec = T.fetch_one(CREDS, "movie", 5, lambda url, h: next(seq), waits.append)
    assert rec == {"status": 200, "original_language": "de"}
    assert waits == [2.0]


def test_fetch_gives_up_after_max_attempts_without_recording() -> None:
    waits: list[float] = []
    reason = T.fetch_one(CREDS, "movie", 5, lambda url, h: (500, b"", None), waits.append)
    assert reason == "http_500"
    assert len(waits) == T.MAX_ATTEMPTS - 1


def test_network_error_is_retried_and_reported_without_the_url() -> None:
    def boom(url, headers):
        raise OSError("network")
    assert T.fetch_one(CREDS, "movie", 5, boom, lambda s: None) == "network_error"


def test_401_stops_the_run() -> None:
    with pytest.raises(T.FatalAuth) as info:
        T.fetch_one(CREDS, "movie", 5, lambda url, h: (401, b"", None), lambda s: None)
    assert SECRET not in str(info.value)


def test_v3_key_travels_only_in_the_url_and_bearer_only_in_headers() -> None:
    seen = []
    T.fetch_one(CREDS, "tv", 7, lambda url, h: (seen.append((url, h)) or (404, b"", None)), lambda s: None)
    url, headers = seen[0]
    assert "api_key=SECRETKEY123" in url and "Authorization" not in headers
    bearer = TmdbCredentials(secret="eyJabc.def.ghi", base_url=CREDS.base_url, mode=AuthMode.bearer)
    seen.clear()
    T.fetch_one(bearer, "tv", 7, lambda url, h: (seen.append((url, h)) or (404, b"", None)), lambda s: None)
    url, headers = seen[0]
    assert "api_key" not in url and headers["Authorization"] == "Bearer eyJabc.def.ghi"


def test_run_is_resumable_and_never_writes_the_secret(tmp_path: Path) -> None:
    db = _db(tmp_path / "c.sqlite3")
    links = _links(tmp_path / "links.csv")
    archive = tmp_path / "archive"
    calls: list[str] = []

    def transport(url, headers):
        calls.append(url)
        if "/tv/99" in url:
            return 404, b"", None
        if "/movie/20?" in url:
            return 500, b"", None  # transient: must not be recorded
        return 200, _body("it"), None

    summary = T.run(archive, db, links, CREDS, transport=transport, sleep=lambda s: None, log=lambda m: None)
    records = [json.loads(x) for x in (archive / "records.jsonl").read_text().splitlines()]
    assert {(r["endpoint"], r["tmdb_id"]) for r in records} >= {("movie", 10), ("movie", 21), ("tv", 99)}
    assert all(r["original_language"] in ("it", None) for r in records)
    assert ("movie", 20) not in {(r["endpoint"], r["tmdb_id"]) for r in records}
    errors = [json.loads(x) for x in (archive / "errors.jsonl").read_text().splitlines()]
    assert errors and errors[0]["tmdb_id"] == 20 and errors[0]["reason"] == "http_500"
    assert summary["fetched"] >= 3

    # rerun: recorded ids are not asked again; the failed one is asked again
    before = len(calls)
    T.run(archive, db, links, CREDS, transport=transport, sleep=lambda s: None, log=lambda m: None)
    asked = calls[before:]
    assert all("/movie/10?" not in u and "/tv/99" not in u for u in asked)
    assert any("/movie/20?" in u for u in asked)

    for name in ("records.jsonl", "errors.jsonl", "targets.jsonl", "progress.json"):
        assert SECRET not in (archive / name).read_text(encoding="utf-8")


def test_torn_last_line_is_ignored(tmp_path: Path) -> None:
    p = tmp_path / "records.jsonl"
    p.write_text('{"endpoint":"movie","tmdb_id":1,"status":200,"original_language":"it"}\n{"endpoint":"mo', encoding="utf-8")
    assert list(T.read_archive(p)) == [("movie", 1)]


def test_limiter_spaces_requests() -> None:
    now = [0.0]
    waits: list[float] = []
    lim = T.Limiter(4.0, clock=lambda: now[0], sleep=lambda s: (waits.append(s), now.__setitem__(0, now[0] + s)))
    lim.wait()
    lim.wait()
    lim.wait()
    assert waits == [0.25, 0.25]


# ---- concurrency, resume with threads, shared rate ------------------------------------------------------------------------------------

def _fixture_targets(tmp_path: Path, n: int) -> tuple[Path, Path]:
    db = tmp_path / "many.sqlite3"
    conn = sqlite3.connect(db)
    conn.executescript("CREATE TABLE v_work (work_id INTEGER, kind TEXT, imdb_id TEXT, tmdb_id INTEGER);"
                       "CREATE TABLE v_external_id (entity_id INTEGER, entity_type TEXT, scheme TEXT, value TEXT);")
    conn.executemany("INSERT INTO v_work VALUES (?, 'film', NULL, ?)", [(i, 1000 + i) for i in range(n)])
    conn.commit()
    conn.close()
    return db, _links(tmp_path / "links.csv")


def test_parallel_run_has_no_duplicates_and_no_torn_lines(tmp_path: Path) -> None:
    import threading
    db, links = _fixture_targets(tmp_path, 60)
    lock = threading.Lock()
    state = {"now": 0, "max": 0}
    asked: list[str] = []

    def transport(url, headers):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
            asked.append(url)
        import time as _t
        _t.sleep(0.005)  # make the calls overlap
        with lock:
            state["now"] -= 1
        return 200, _body("it"), None

    archive = tmp_path / "archive"
    T.run(archive, db, links, CREDS, transport=transport, sleep=lambda s: None, log=lambda m: None, workers=4, per_second=100000)
    lines = (archive / "records.jsonl").read_text(encoding="utf-8").splitlines()
    rows = [json.loads(x) for x in lines]  # every line is complete JSON
    keys = [(r["endpoint"], r["tmdb_id"]) for r in rows]
    assert len(keys) == len(set(keys)) == 60
    assert len(asked) == 60
    assert 2 <= state["max"] <= 4  # really parallel, never above the worker count


def test_parallel_resume_skips_recorded_ids(tmp_path: Path) -> None:
    db, links = _fixture_targets(tmp_path, 30)
    archive = tmp_path / "archive"
    archive.mkdir()
    seeded = [{"endpoint": "movie", "tmdb_id": 1000 + i, "status": 200, "original_language": "en", "fetched_at": "x"} for i in range(0, 30, 2)]
    (archive / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in seeded), encoding="utf-8")
    asked: list[str] = []

    def transport(url, headers):
        asked.append(url)
        return 200, _body("de"), None

    T.run(archive, db, links, CREDS, transport=transport, sleep=lambda s: None, log=lambda m: None, workers=4, per_second=100000)
    seeded_ids = {1000 + i for i in range(0, 30, 2)}
    assert not any(any(f"/movie/{i}?" in u for i in seeded_ids) for u in asked)
    rows = [json.loads(x) for x in (archive / "records.jsonl").read_text(encoding="utf-8").splitlines()]
    keys = [(r["endpoint"], r["tmdb_id"]) for r in rows]
    assert len(keys) == len(set(keys)) == 30  # 15 seeded + 15 new, no duplicates
    assert sum(1 for r in rows if r["original_language"] == "en") == 15  # seeded answers untouched


def test_fatal_auth_in_one_worker_stops_the_run(tmp_path: Path) -> None:
    db, links = _fixture_targets(tmp_path, 40)
    archive = tmp_path / "archive"

    def transport(url, headers):
        if "/movie/1010?" in url:
            return 401, b"", None
        return 200, _body("it"), None

    with pytest.raises(T.FatalAuth) as info:
        T.run(archive, db, links, CREDS, transport=transport, sleep=lambda s: None, log=lambda m: None, workers=4, per_second=100000)
    assert SECRET not in str(info.value)
    for name in ("records.jsonl", "errors.jsonl", "targets.jsonl"):
        p = archive / name
        if p.exists():
            assert SECRET not in p.read_text(encoding="utf-8")


def test_shared_limit_holds_across_threads() -> None:
    import threading
    import time as _t
    lim = T.Limiter(50.0)
    stamps: list[float] = []
    lock = threading.Lock()

    def call():
        lim.wait()
        with lock:
            stamps.append(_t.monotonic())

    threads = [threading.Thread(target=call) for _ in range(8)]
    start = _t.monotonic()
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(stamps) == 8
    assert _t.monotonic() - start >= 7 / 50.0 - 0.01  # 8 slots at 50/s need at least 7 intervals
    ordered = sorted(stamps)
    gaps = [b - a for a, b in zip(ordered, ordered[1:])]
    assert min(gaps) >= 0.02 - 0.005  # no two calls closer than one interval
