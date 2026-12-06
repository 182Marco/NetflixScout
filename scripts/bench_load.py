#!/usr/bin/env python3
"""Concurrent load generator for the isolated 4 GiB test (DEPLOYMENT_HETZNER_PLAN.md, section 40).

It only sends requests that read: GET to the URLs given with --get, and Qdrant searches (POST to
`points/query`) that reuse ONE vector read from the collection with `points/scroll`. No embedding model
and no OpenAI call are involved, so the Qdrant part costs nothing. It never writes to Qdrant, never sends
credentials, and records only the HTTP status, the latency and the exception class name: never a URL
with a query string, a request body or a response body.

  python scripts/bench_load.py --get ready=http://127.0.0.1:8010/ready --get home=http://127.0.0.1:8080/ \\
      --requests 200 --concurrency 5 --out bench_load.csv
  python scripts/bench_load.py --qdrant http://127.0.0.1:6333 --collection wikipedia_series_it_v1 \\
      --requests 200 --concurrency 5 --out bench_qdrant.csv

Exit code 0 only if every request got a 2xx response.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

USER_AGENT = "NetflixScout-bench/1.0 (load test; read-only)"
QDRANT_SEARCH_LIMIT = 10


@dataclass(frozen=True)
class Sample:
    name: str
    status: int  # 0 when no HTTP response arrived
    elapsed_ms: float
    error: str  # "" on success, otherwise the exception class name


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile; None when there is no value."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def summarize(samples: list[Sample]) -> dict[str, dict]:
    summary: dict[str, dict] = {}
    for name in sorted({s.name for s in samples}):
        mine = [s for s in samples if s.name == name]
        ok_ms = [s.elapsed_ms for s in mine if 200 <= s.status < 300]
        summary[name] = {
            "count": len(mine),
            "ok": len(ok_ms),
            "errors": len(mine) - len(ok_ms),
            "p50_ms": percentile(ok_ms, 50),
            "p95_ms": percentile(ok_ms, 95),
            "max_ms": max(ok_ms) if ok_ms else None,
        }
    return summary


def _check_scheme(url: str) -> None:
    if not url.startswith(("http://", "https://")):
        raise ValueError("only http:// and https:// URLs are allowed")


def _send(name: str, req: urllib.request.Request, timeout: float) -> Sample:
    started = time.perf_counter()
    status, error = 0, ""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        status, error = exc.code, "HTTPError"
        exc.close()
    except Exception as exc:  # network failure: keep the class name only, never the message
        error = type(exc).__name__
    elapsed_ms = (time.perf_counter() - started) * 1000
    if not error and not 200 <= status < 300:
        error = "HTTPStatus"
    return Sample(name, status, elapsed_ms, error)


def get_sample(name: str, url: str, timeout: float) -> Sample:
    _check_scheme(url)
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": USER_AGENT})
    return _send(name, req, timeout)


def qdrant_vector(base: str, collection: str, timeout: float) -> list[float]:
    """One stored vector, read with scroll: the probe vector for every search."""
    _check_scheme(base)
    body = json.dumps({"limit": 1, "with_vector": True, "with_payload": False}).encode()
    req = urllib.request.Request(
        f"{base.rstrip('/')}/collections/{collection}/points/scroll",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read())
    vector = data["result"]["points"][0]["vector"]
    if not isinstance(vector, list):
        raise ValueError("the collection has no unnamed vector to reuse")
    return vector


def qdrant_sample(base: str, collection: str, vector: list[float], timeout: float) -> Sample:
    body = json.dumps({"query": vector, "limit": QDRANT_SEARCH_LIMIT, "with_payload": False}).encode()
    req = urllib.request.Request(
        f"{base.rstrip('/')}/collections/{collection}/points/query",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    return _send("qdrant_query", req, timeout)


def run_load(
    targets: list[tuple[str, str]],
    requests: int,
    concurrency: int,
    timeout: float,
    qdrant: tuple[str, str] | None = None,
) -> list[Sample]:
    """Send `requests` requests, cycling over the GET targets (and the Qdrant search, if given)."""
    probe = qdrant_vector(qdrant[0], qdrant[1], timeout) if qdrant else None
    jobs = []
    kinds = [("get", name, url) for name, url in targets]
    if probe is not None:
        kinds.append(("qdrant", "", ""))
    for i in range(requests):
        kind, name, url = kinds[i % len(kinds)]
        if kind == "get":
            jobs.append(lambda n=name, u=url: get_sample(n, u, timeout))
        else:
            jobs.append(lambda: qdrant_sample(qdrant[0], qdrant[1], probe, timeout))
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futures = [pool.submit(job) for job in jobs]
        return [f.result() for f in futures]


def write_csv(path: str, samples: list[Sample]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["name", "status", "elapsed_ms", "error"])
        for s in samples:
            writer.writerow([s.name, s.status, f"{s.elapsed_ms:.1f}", s.error])


def _parse_get(values: list[str]) -> list[tuple[str, str]]:
    targets = []
    for item in values:
        name, sep, url = item.partition("=")
        if not sep or not name:
            raise argparse.ArgumentTypeError(f"--get expects NAME=URL, got {name!r}")
        targets.append((name, url))
    return targets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--get", action="append", default=[], metavar="NAME=URL")
    parser.add_argument("--qdrant", metavar="URL", help="Qdrant base URL, e.g. http://127.0.0.1:6333")
    parser.add_argument("--collection", help="Qdrant collection to search (with --qdrant)")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--out", help="CSV file, one row per request")
    args = parser.parse_args(argv)

    try:
        targets = _parse_get(args.get)
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    qdrant = (args.qdrant, args.collection) if args.qdrant else None
    if qdrant and not args.collection:
        parser.error("--qdrant needs --collection")
    if not targets and not qdrant:
        parser.error("give at least one --get or --qdrant target")
    if args.requests < 1 or args.concurrency < 1:
        parser.error("--requests and --concurrency must be at least 1")

    started = time.time()
    samples = run_load(targets, args.requests, args.concurrency, args.timeout, qdrant)
    if args.out:
        write_csv(args.out, samples)
    report = {
        "requests": len(samples),
        "concurrency": args.concurrency,
        "wall_s": round(time.time() - started, 1),
        "by_target": summarize(samples),
    }
    print(json.dumps(report, indent=2))
    return 0 if all(200 <= s.status < 300 for s in samples) else 1


if __name__ == "__main__":
    sys.exit(main())
