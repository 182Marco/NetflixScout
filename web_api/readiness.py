"""Readiness of the backend's data dependencies: the answer to `GET /ready`, which the Docker healthcheck asks.

`/health` only says that the process answers. This says whether a turn could really read its data: every enabled
collection is reachable in Qdrant and holds points, and every enabled database file is a readable SQLite file that
answers a query. The check is read-only and cheap (no embedding, no model, no write), and it never reports the
addresses or the messages of the exceptions (only their type names)."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient

SQLITE_HEADER = b"SQLite format 3\x00"
PROBE_TIMEOUT_SECONDS = 3
REPO_ROOT = Path(__file__).resolve().parents[1]


def check(config: dict[str, Any]) -> tuple[bool, dict[str, dict[str, Any]]]:
    """(ready, dependencies). `ready` is true only if every dependency the configuration enables is usable."""
    rag = config.get("rag") or {}
    qdrant_url = ((rag.get("vectorstore") or {}).get("qdrant") or {}).get("url")
    dependencies: dict[str, dict[str, Any]] = {
        "film_index": _collection(qdrant_url, (rag.get("vectorstore") or {}).get("collection")),
    }
    series = config.get("series_rag") or {}
    if series.get("enabled"):
        dependencies["series_index"] = _collection(series.get("url") or qdrant_url, series.get("collection"))
    cinema = config.get("cinema_db") or {}
    if cinema.get("enabled"):
        dependencies["cinema_db"] = _sqlite(cinema.get("db_path"))
    return all(dep["ok"] for dep in dependencies.values()), dependencies


def _collection(url: str | None, name: str | None) -> dict[str, Any]:
    if not url or not name:
        return {"ok": False, "error": "not_configured"}
    client = QdrantClient(url=url, timeout=PROBE_TIMEOUT_SECONDS)
    try:
        info = client.get_collection(name)
    except Exception as exc:  # noqa: BLE001  (connection refused, timeout, unknown collection: the client's types vary)
        return {"ok": False, "error": type(exc).__name__}
    finally:
        client.close()
    points = int(info.points_count or 0)
    status = getattr(info.status, "value", info.status)
    # A collection with no points is not usable for a search, whatever the server reports about it.
    return {"ok": points > 0, "points": points, "status": str(status), **({"error": "empty"} if points == 0 else {})}


def _sqlite(path: str | None) -> dict[str, Any]:
    if not path:
        return {"ok": False, "error": "not_configured"}
    file = Path(path) if Path(path).is_absolute() else REPO_ROOT / path
    try:
        with file.open("rb") as handle:
            if handle.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
                return {"ok": False, "error": "not_sqlite"}
        # Read-only and immutable, as the cinema tool opens it: no lock or journal is written next to the file.
        connection = sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            connection.close()
    except (OSError, sqlite3.Error) as exc:
        return {"ok": False, "error": type(exc).__name__}
    return {"ok": True}
