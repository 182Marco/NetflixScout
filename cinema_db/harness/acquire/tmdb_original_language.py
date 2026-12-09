"""Phase 1 of docs/cinema_db/ORIGINAL_LANGUAGE_IMPLEMENTATION.md: TMDb `original_language` for every film/series the catalogue links to TMDb.

The ONLY network code of this acquisition. Rules:
- GET requests to `api.themoviedb.org` only (the host is validated by `tool/tmdb/auth.py`); nothing is ever written to the database or the repository.
- The archive keeps, per TMDb id, only the HTTP status and `original_language` (no titles, no bodies).
- Resumable: every answer (200 or 404) is appended to `records.jsonl` at once; a rerun skips the ids already there. Transient failures
  (network, 5xx, 429 after the retries) are NOT recorded as answers: they go to `errors.jsonl` and a rerun asks again.
- Concurrency: `WORKERS` threads (4), one shared rate limit of `RATE_PER_SECOND` (6) requests per second across all of them.
  Writes to the archive happen under a single lock, one complete line per answer. 429 and 5xx: wait (`Retry-After` if sent, else exponential,
  capped), up to `MAX_ATTEMPTS`. 401/403 stop the whole run at once (key rejected). Other 4xx are recorded as they are.
- Credentials are read through `tool/tmdb/auth.py` only; the URL (which carries a v3 key) is never logged, stored or put in an exception.
- Conflicts (two different TMDb ids for the same work) are both fetched and both recorded: nothing is corrected here.

Archive (outside the repository and outside iCloud, see the implementation doc): `TMDB_LANGUAGE_ARCHIVE` or the default below.
Run: `python -m cinema_db.harness.acquire.tmdb_original_language run|status` from the repository root (uses the project's `.env`).
"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tool.tmdb.auth import AuthMode, TmdbCredentials, load_credentials

ROOT = Path(__file__).resolve().parents[3]
ARCHIVE_ENV = "TMDB_LANGUAGE_ARCHIVE"
DEFAULT_ARCHIVE = Path.home() / "Library" / "Application Support" / "NetflixScout" / "tmdb_original_language"
DEFAULT_DB = ROOT / "cinema_db" / "data" / "cinema.v4.candidate6.sqlite3"
DEFAULT_LINKS = ROOT / "movie_db" / "data" / "raw" / "ml-32m" / "links.csv"

MOVIE_KINDS = ("film", "short", "tv_film")
SERIES_KINDS = ("series", "miniseries")
RATE_PER_SECOND = 6.0  # global, shared by all workers
WORKERS = 4
TIMEOUT = 15.0
MAX_ATTEMPTS = 6
MAX_WAIT = 60.0
FATAL_STATUSES = frozenset({401, 403})
PROGRESS_EVERY = 500

Transport = Callable[[str, dict[str, str]], tuple[int, bytes, str | None]]


class FatalAuth(RuntimeError):
    """The key was rejected: the run stops, nothing else is requested."""


@dataclass(frozen=True)
class Target:
    endpoint: str  # "movie" | "tv"
    tmdb_id: int
    work_id: int
    source: str  # "db_column" (work.tmdb_id) | "db_external" (v_external_id tmdb_movie / tmdb_tv) | "movielens" (links.csv, by IMDb id)

    def as_row(self) -> dict[str, Any]:
        return {"endpoint": self.endpoint, "tmdb_id": self.tmdb_id, "work_id": self.work_id, "source": self.source}


# ---- pure: targets from the catalogue -----------------------------------------------------------------------------------------------

def movielens_links(path: Path) -> dict[str, int]:
    """IMDb title id ('tt' + 7 digits) -> TMDb movie id, from MovieLens links.csv (rows without a TMDb id are skipped)."""
    out: dict[str, int] = {}
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("tmdbId") and row.get("imdbId"):
                out["tt" + row["imdbId"].strip().zfill(7)] = int(row["tmdbId"])
    return out


def build_targets(conn: sqlite3.Connection, links: dict[str, int]) -> list[Target]:
    """One target per (work, TMDb id) the catalogue or MovieLens gives. Two different ids for one work are both kept, labelled by source."""
    targets: list[Target] = []
    movie_marks = ",".join("?" * len(MOVIE_KINDS))
    rows = conn.execute(
        f"SELECT work_id, kind, imdb_id, tmdb_id FROM v_work WHERE kind IN ({movie_marks}) ORDER BY work_id", MOVIE_KINDS).fetchall()
    external = {
        int(w): int(v) for w, v in conn.execute(
            "SELECT entity_id, value FROM v_external_id WHERE scheme = 'tmdb_movie' AND entity_type = 'work'").fetchall()
    }
    for work_id, _kind, imdb_id, tmdb_id in rows:
        column = int(tmdb_id) if tmdb_id is not None else None
        if column is not None:
            targets.append(Target("movie", column, work_id, "db_column"))
        ext = external.get(work_id)
        if ext is not None and ext != column:
            targets.append(Target("movie", ext, work_id, "db_external"))
        ml = links.get(imdb_id) if imdb_id else None
        if ml is not None and ml not in (column, ext):
            targets.append(Target("movie", ml, work_id, "movielens"))
    series_marks = ",".join("?" * len(SERIES_KINDS))
    for work_id, value in conn.execute(
        "SELECT e.entity_id, e.value FROM v_external_id e JOIN v_work w ON w.work_id = e.entity_id "
        f"WHERE e.scheme = 'tmdb_tv' AND e.entity_type = 'work' AND w.kind IN ({series_marks}) ORDER BY e.entity_id", SERIES_KINDS):
        targets.append(Target("tv", int(value), int(work_id), "db_external"))
    return targets


def unique_requests(targets: Iterable[Target]) -> list[tuple[str, int]]:
    """Each (endpoint, TMDb id) is requested once, in first-seen order."""
    seen: dict[tuple[str, int], None] = {}
    for t in targets:
        seen.setdefault((t.endpoint, t.tmdb_id), None)
    return list(seen)


# ---- pure: archive and retry rules -------------------------------------------------------------------------------------------------

def retry_wait(attempt: int, retry_after: str | None) -> float:
    """Seconds to wait before attempt `attempt + 1`: the server's Retry-After when sent (1..MAX_WAIT), else exponential."""
    if retry_after is not None:
        try:
            return min(max(float(retry_after), 1.0), MAX_WAIT)
        except ValueError:
            pass
    return min(float(2 ** attempt), MAX_WAIT)


def answer_from(status: int, body: bytes) -> dict[str, Any] | None:
    """The record kept for a definitive answer, or None when the answer is not definitive (retry)."""
    if status == 404:
        return {"status": 404, "original_language": None}
    if status == 200:
        try:
            data = json.loads(body)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        lang = data.get("original_language")
        return {"status": 200, "original_language": lang if isinstance(lang, str) and lang else None}
    return None


def read_archive(path: Path) -> dict[tuple[str, int], dict[str, Any]]:
    """Answers already on disk (later lines win). A torn last line is ignored: that id is simply asked again."""
    out: dict[tuple[str, int], dict[str, Any]] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        out[(row["endpoint"], int(row["tmdb_id"]))] = row
    return out


# ---- I/O ------------------------------------------------------------------------------------------------------------------------------

def urllib_transport(url: str, headers: dict[str, str]) -> tuple[int, bytes, str | None]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 (https, allowlisted host)
            return response.status, response.read(2_000_000), None
    except urllib.error.HTTPError as err:
        return err.code, b"", err.headers.get("Retry-After")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise OSError("network") from None  # no URL, no message: the URL carries the key


def _url(creds: TmdbCredentials, endpoint: str, tmdb_id: int) -> tuple[str, dict[str, str]]:
    path = f"{creds.base_url}/{'movie' if endpoint == 'movie' else 'tv'}/{tmdb_id}"
    headers = {"Accept": "application/json"}
    if creds.mode == AuthMode.bearer:
        headers["Authorization"] = f"Bearer {creds.secret}"
        return path, headers
    return path + "?" + urllib.parse.urlencode({"api_key": creds.secret}), headers


def fetch_one(creds: TmdbCredentials, endpoint: str, tmdb_id: int, transport: Transport, sleep: Callable[[float], None]) -> dict[str, Any] | str:
    """A record (definitive answer) or a short reason string (not recorded). Raises FatalAuth on 401/403."""
    url, headers = _url(creds, endpoint, tmdb_id)
    reason = "gave_up"
    for attempt in range(MAX_ATTEMPTS):
        try:
            status, body, retry_after = transport(url, headers)
        except OSError:
            status, body, retry_after, reason = None, b"", None, "network_error"
        else:
            if status in FATAL_STATUSES:
                raise FatalAuth(f"TMDb answered HTTP {status}: key rejected")
            record = answer_from(status, body)
            if record is not None:
                return record
            if status is None:
                reason = "network_error"
            elif status == 429 or status >= 500:
                reason = f"http_{status}"
            elif 400 <= status < 500:  # other client errors are definitive answers: recorded as they are
                return {"status": status, "original_language": None}
            else:
                reason = "bad_body"
        if attempt + 1 < MAX_ATTEMPTS:
            sleep(retry_wait(attempt, retry_after))
    return reason


class Limiter:
    """Shared by all workers: each call reserves the next free slot, so the global rate holds whatever the number of threads."""

    def __init__(self, per_second: float, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        self.interval, self.clock, self.sleep = 1.0 / per_second, clock, sleep
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self) -> None:
        with self.lock:
            slot = max(self.clock(), self.next_at)
            self.next_at = slot + self.interval
        delay = slot - self.clock()
        if delay > 0:
            self.sleep(delay)


def run(archive: Path, db: Path, links_path: Path, creds: TmdbCredentials, transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep, limit: int | None = None, log: Callable[[str], None] = print,
        workers: int = WORKERS, per_second: float = RATE_PER_SECOND) -> dict[str, Any]:
    """Fetch every pending (endpoint, id) with `workers` threads under one shared rate limit.

    Writes happen under one lock, one complete line per answer, flushed at once. A FatalAuth in any worker stops the others (no
    further request is started) and is re-raised here. Ids already in records.jsonl are never requested again.
    """
    archive.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
    try:
        targets = build_targets(conn, movielens_links(links_path))
    finally:
        conn.close()
    with (archive / "targets.jsonl").open("w", encoding="utf-8") as fh:
        for t in targets:
            fh.write(json.dumps(t.as_row(), ensure_ascii=False) + "\n")
    requests = unique_requests(targets)
    records_path, errors_path = archive / "records.jsonl", archive / "errors.jsonl"
    done = read_archive(records_path)
    pending = [r for r in requests if r not in done]
    if limit is not None:
        pending = pending[:limit]
    log(f"targets {len(targets)}, unique TMDb requests {len(requests)}, already recorded {len(done)}, to fetch now {len(pending)}, workers {workers}")
    limiter = Limiter(per_second, sleep=sleep)
    io_lock, stop = threading.Lock(), threading.Event()
    counts = {"fetched": 0, "not_recorded": 0}
    started = _now()

    def work(endpoint: str, tmdb_id: int) -> None:
        if stop.is_set():
            return
        limiter.wait()
        try:
            answer = fetch_one(creds, endpoint, tmdb_id, transport, sleep)
        except FatalAuth:
            stop.set()
            raise
        with io_lock:
            if isinstance(answer, str):
                with errors_path.open("a", encoding="utf-8") as errs:
                    errs.write(json.dumps({"endpoint": endpoint, "tmdb_id": tmdb_id, "reason": answer, "at": _now()}) + "\n")
                counts["not_recorded"] += 1
            else:
                row = {"endpoint": endpoint, "tmdb_id": tmdb_id, **answer, "fetched_at": _now()}
                with records_path.open("a", encoding="utf-8") as recs:
                    recs.write(json.dumps(row, ensure_ascii=False) + "\n")
                counts["fetched"] += 1
                if counts["fetched"] % PROGRESS_EVERY == 0:
                    log(f"progress: {counts['fetched']} recorded, {counts['not_recorded']} not recorded")

    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [pool.submit(work, endpoint, tmdb_id) for endpoint, tmdb_id in pending]
        for future in as_completed(futures):
            future.result()  # re-raises FatalAuth or an unexpected error
    finally:
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)
    summary = {"started": started, "finished": _now(), "targets": len(targets), "unique_requests": len(requests), "workers": workers,
               "per_second": per_second, **counts, "records_on_disk": len(read_archive(records_path))}
    with io_lock:
        (archive / "progress.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def status(archive: Path) -> dict[str, Any]:
    records = read_archive(archive / "records.jsonl")
    values: dict[str, int] = {}
    for r in records.values():
        key = str(r.get("original_language")) if r.get("status") == 200 else f"http_{r.get('status')}"
        values[key] = values.get(key, 0) + 1
    targets = sum(1 for _ in (archive / "targets.jsonl").open(encoding="utf-8")) if (archive / "targets.jsonl").exists() else 0
    errors = sum(1 for _ in (archive / "errors.jsonl").open(encoding="utf-8")) if (archive / "errors.jsonl").exists() else 0
    return {"targets": targets, "records": len(records), "errors_not_recorded": errors, "answers": dict(sorted(values.items(), key=lambda kv: -kv[1]))}


def main(argv: list[str]) -> int:
    archive = Path(os.environ.get(ARCHIVE_ENV) or DEFAULT_ARCHIVE)
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        print(json.dumps(status(archive), ensure_ascii=False, indent=1))
        return 0
    if cmd != "run":
        print("usage: run | status")
        return 2
    from dotenv import find_dotenv, load_dotenv
    load_dotenv(find_dotenv(usecwd=True))  # the project's .env, read by the project's loader; values are never printed
    try:
        creds = load_credentials(dict(os.environ))
    except Exception:  # noqa: BLE001 (the message names the variable, never a value)
        print("TMDb credentials not available: check the project's .env")
        return 2
    try:
        summary = run(archive, DEFAULT_DB, DEFAULT_LINKS, creds)
    except FatalAuth as err:
        print(str(err))
        return 3
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
