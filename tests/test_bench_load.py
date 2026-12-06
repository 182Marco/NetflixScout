"""Offline tests for scripts/bench_load.py: a local HTTP server stands in for the app and for Qdrant."""

from __future__ import annotations

import csv
import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bench_load as bl  # noqa: E402

VECTOR = [0.5, -0.25, 0.125]


class _Fake(BaseHTTPRequestHandler):
    seen: list[tuple[str, str, bytes]] = []

    def log_message(self, *args):  # keep test output quiet
        pass

    def _reply(self, code: int, payload: dict | None = None) -> None:
        body = json.dumps(payload or {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        _Fake.seen.append(("GET", self.path, b""))
        self._reply(500 if self.path.startswith("/fail") else 200, {"status": "ok"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        _Fake.seen.append(("POST", self.path, body))
        if self.path.endswith("/points/scroll"):
            self._reply(200, {"result": {"points": [{"id": 1, "vector": VECTOR}]}})
        elif self.path.endswith("/points/query"):
            self._reply(200, {"result": {"points": []}})
        else:
            self._reply(404, {})


@pytest.fixture()
def server():
    _Fake.seen = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Fake)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]  # nothing listens here once the socket is closed


def test_percentile_uses_nearest_rank():
    values = [10.0, 20.0, 30.0, 40.0]
    assert bl.percentile(values, 50) == 20.0
    assert bl.percentile(values, 95) == 40.0
    assert bl.percentile([7.0], 95) == 7.0
    assert bl.percentile([], 50) is None


def test_summary_separates_ok_from_errors():
    samples = [
        bl.Sample("home", 200, 10.0, ""),
        bl.Sample("home", 200, 30.0, ""),
        bl.Sample("home", 500, 5.0, "HTTPError"),
        bl.Sample("ready", 0, 1.0, "URLError"),
    ]
    summary = bl.summarize(samples)
    assert summary["home"] == {"count": 3, "ok": 2, "errors": 1, "p50_ms": 10.0, "p95_ms": 30.0, "max_ms": 30.0}
    assert summary["ready"]["errors"] == 1 and summary["ready"]["p50_ms"] is None


def test_get_only_hits_the_given_paths_and_reports_200(server):
    samples = bl.run_load([("home", f"{server}/"), ("ready", f"{server}/ready")], requests=6, concurrency=3, timeout=5)
    assert len(samples) == 6 and all(s.status == 200 and s.error == "" for s in samples)
    assert {method for method, _, _ in _Fake.seen} == {"GET"}


def test_http_500_is_an_error_not_a_success(server):
    sample = bl.get_sample("fail", f"{server}/fail", timeout=5)
    assert sample.status == 500 and sample.error == "HTTPError"


def test_network_failure_keeps_only_the_exception_name(server):
    url = f"http://127.0.0.1:{_closed_port()}/secret-path?token=abc"
    sample = bl.get_sample("down", url, timeout=2)
    assert sample.status == 0 and sample.error
    assert "secret" not in sample.error and "token" not in sample.error


def test_only_http_schemes_are_accepted():
    with pytest.raises(ValueError):
        bl.get_sample("x", "file:///etc/passwd", timeout=1)


def test_qdrant_mode_reads_one_vector_then_searches_with_it(server):
    samples = bl.run_load([], requests=4, concurrency=2, timeout=5, qdrant=(server, "wikipedia_series_it_v1"))
    assert all(s.name == "qdrant_query" and s.status == 200 for s in samples)
    scrolls = [p for p in _Fake.seen if p[1].endswith("/points/scroll")]
    queries = [p for p in _Fake.seen if p[1].endswith("/points/query")]
    assert len(scrolls) == 1  # the vector is read once, not per request
    assert len(queries) == 4
    body = json.loads(queries[0][2])
    assert body["query"] == VECTOR and body["limit"] == bl.QDRANT_SEARCH_LIMIT and body["with_payload"] is False


def test_mixed_targets_cycle_in_order(server):
    samples = bl.run_load(
        [("home", f"{server}/")], requests=4, concurrency=1, timeout=5, qdrant=(server, "c")
    )
    assert [s.name for s in samples] == ["home", "qdrant_query", "home", "qdrant_query"]


def test_csv_has_no_url_and_no_body(tmp_path, server):
    samples = bl.run_load([("home", f"{server}/?api_key=SECRET")], requests=2, concurrency=1, timeout=5)
    out = tmp_path / "bench.csv"
    bl.write_csv(str(out), samples)
    text = out.read_text(encoding="utf-8")
    assert "SECRET" not in text and "api_key" not in text
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [r["name"] for r in rows] == ["home", "home"] and rows[0]["status"] == "200"


def test_main_exit_code_and_arguments(server, capsys):
    assert bl.main(["--get", f"home={server}/", "--requests", "2", "--concurrency", "2"]) == 0
    capsys.readouterr()
    assert bl.main(["--get", f"fail={server}/fail", "--requests", "1"]) == 1
    capsys.readouterr()
    with pytest.raises(SystemExit):
        bl.main([])  # no target at all
    with pytest.raises(SystemExit):
        bl.main(["--get", "no-equals-sign"])
    with pytest.raises(SystemExit):
        bl.main(["--qdrant", server])  # --collection missing


def test_the_script_has_no_write_calls_to_qdrant():
    text = (ROOT / "scripts" / "bench_load.py").read_text(encoding="utf-8")
    for verb in ("/upsert", "/delete", "create_collection", "set_payload", 'method="PUT"', 'method="DELETE"'):
        assert verb not in text
