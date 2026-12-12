"""`GET /ready` (web_api/readiness.py): 200 only when every enabled data dependency answers; no network, Qdrant is a fake."""
from __future__ import annotations

import tempfile
from pathlib import Path

import sqlite3
from types import SimpleNamespace

import app as app_module
import pytest
from fastapi.testclient import TestClient
from web_api.server import create_app
from web_api.settings import WebApiSettings
from web_api_support import FakeOrchestrator

FILM = "wikipedia_films_it_v3"
SERIES = "wikipedia_series_it_v1"


class FakeQdrant:
    """Stands for QdrantClient: `state` says which collections exist, how many points they hold, and whether the server is down."""

    state: dict = {}

    def __init__(self, *, url, timeout):
        self.url = url

    def get_collection(self, name):
        if self.state.get("down"):
            raise ConnectionError(f"connection refused at {self.url}")
        if name not in self.state["collections"]:
            raise ValueError("Not found: Collection doesn't exist")
        return SimpleNamespace(points_count=self.state["collections"][name], status=SimpleNamespace(value="green"))

    def close(self):
        pass


@pytest.fixture
def qdrant(monkeypatch):
    FakeQdrant.state = {"collections": {FILM: 41138, SERIES: 101706}, "down": False}
    monkeypatch.setattr("web_api.readiness.QdrantClient", FakeQdrant)
    return FakeQdrant.state


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "cinema.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE work (id INTEGER PRIMARY KEY)")
    return path


def _client(config_overrides: dict) -> TestClient:
    config = app_module.build_runtime_config(config_overrides)
    app = create_app(WebApiSettings(archive_path=str(Path(tempfile.mkdtemp(prefix="archive-")) / "archive.sqlite3")), {"config": config, "orchestrator": FakeOrchestrator()}, client=object())  # type: ignore[arg-type]
    return TestClient(app)


def test_ready_when_every_enabled_dependency_answers(qdrant, database) -> None:
    with _client({"cinema_db": {"db_path": str(database)}}) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["dependencies"] == {
        "film_index": {"ok": True, "points": 41138, "status": "green"},
        "series_index": {"ok": True, "points": 101706, "status": "green"},
        "cinema_db": {"ok": True},
    }


def test_not_ready_and_no_address_when_qdrant_is_down(qdrant, database) -> None:
    qdrant["down"] = True
    with _client({"cinema_db": {"db_path": str(database)}}) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["dependencies"]["film_index"] == {"ok": False, "error": "ConnectionError"}
    assert body["dependencies"]["cinema_db"] == {"ok": True}
    assert "127.0.0.1" not in response.text and "refused" not in response.text


def test_a_collection_that_is_missing_or_empty_is_not_ready(qdrant, database) -> None:
    qdrant["collections"] = {FILM: 0}
    with _client({"cinema_db": {"db_path": str(database)}}) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    deps = response.json()["dependencies"]
    assert deps["film_index"] == {"ok": False, "points": 0, "status": "green", "error": "empty"}
    assert deps["series_index"] == {"ok": False, "error": "ValueError"}


def test_a_file_that_is_not_sqlite_is_not_ready(qdrant, tmp_path) -> None:
    bogus = tmp_path / "not-a-database.sqlite3"
    bogus.write_bytes(b"this is text, not a database\n" * 10)
    with _client({"cinema_db": {"db_path": str(bogus)}}) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["dependencies"]["cinema_db"] == {"ok": False, "error": "not_sqlite"}


def test_a_missing_database_file_is_not_ready(qdrant, tmp_path) -> None:
    with _client({"cinema_db": {"db_path": str(tmp_path / "absent.sqlite3")}}) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["dependencies"]["cinema_db"] == {"ok": False, "error": "FileNotFoundError"}


def test_disabled_dependencies_are_not_checked(qdrant) -> None:
    qdrant["down"] = False
    with _client({"cinema_db": {"enabled": False}, "series_rag": {"enabled": False}}) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert set(response.json()["dependencies"]) == {"film_index"}


def test_readiness_follows_qdrant_when_it_comes_back_without_a_restart(qdrant, database) -> None:
    """A dependency that was down at start and recovers later: the next check sees it, with no restart of the backend."""
    with _client({"cinema_db": {"db_path": str(database)}}) as client:
        qdrant["down"] = True
        assert client.get("/ready").status_code == 503
        qdrant["down"] = False
        assert client.get("/ready").status_code == 200
        qdrant["down"] = True
        assert client.get("/ready").status_code == 503


def test_health_stays_a_liveness_check(qdrant) -> None:
    qdrant["down"] = True
    with _client({"cinema_db": {"enabled": False}}) as client:
        assert client.get("/health").json() == {"status": "ok"}
