"""TMDb proxy for the frontend: allowlist, key kept on the server, no network (urlopen is faked)."""
from __future__ import annotations

import io
import urllib.error
import urllib.parse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from web_api import tmdb_proxy
from web_api.routes.tmdb import router

SECRET = "test-key-123"
BASE = "https://tmdb.example/3"


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def upstream(monkeypatch):
    """Records each URL the proxy would send and answers with a fixed body."""
    calls: list[str] = []
    state = {"body": b'{"results": []}', "error": None}

    def fake_urlopen(url, timeout):
        calls.append(url)
        if state["error"] is not None:
            raise state["error"]
        return FakeResponse(state["body"])

    monkeypatch.setattr(tmdb_proxy.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("VUE_APP_TMDB_API_KEY", SECRET)
    monkeypatch.setenv("VUE_APP_TMDB_BASE_URL", BASE)
    return calls, state


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_allowed_request_is_forwarded_with_the_key(client, upstream):
    calls, _ = upstream
    response = client.get(
        "/tmdb/search/movie", params={"query": "Mare dentro", "language": "it-IT"}
    )
    assert response.status_code == 200
    assert response.json() == {"results": []}
    assert response.headers["cache-control"] == "private, max-age=300"
    [url] = calls
    parsed = urllib.parse.urlsplit(url)
    assert parsed.path == "/3/search/movie"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {"query": ["Mare dentro"], "language": ["it-IT"], "api_key": [SECRET]}


def test_every_frontend_endpoint_is_allowed(client, upstream):
    calls, _ = upstream
    paths = [
        ("/tmdb/movie/popular", {"language": "en-US", "page": "1"}),
        ("/tmdb/tv/popular", {"language": "it-IT", "page": "1"}),
        ("/tmdb/trending/movie/day", {"language": "en-US", "page": "1"}),
        ("/tmdb/discover/tv", {"language": "de-DE", "with_genres": "18|9648", "sort_by": "popularity.desc", "page": "1"}),
        ("/tmdb/movie/603/videos", {"language": "en-US"}),
        ("/tmdb/tv/1399/videos", {"language": "fr-FR"}),
        ("/tmdb/search/tv", {"query": "Dark", "language": "en-US"}),
    ]
    for path, params in paths:
        assert client.get(path, params=params).status_code == 200, path
    assert len(calls) == len(paths)


@pytest.mark.parametrize(
    "path",
    [
        "/tmdb/account",
        "/tmdb/movie/603",
        "/tmdb/movie/603/videos/extra",
        "/tmdb/../admin",
        "/tmdb/search/person",
    ],
)
def test_unknown_endpoints_are_refused_before_any_request(client, upstream, path):
    calls, _ = upstream
    response = client.get(path, params={"query": "x"})
    assert response.status_code in (400, 404)
    assert calls == []


@pytest.mark.parametrize(
    "params",
    [
        {"api_key": "attacker"},
        {"language": "it-IT", "append_to_response": "credits"},
        {"language": "../../x"},
        {"page": "99999"},
        {"sort_by": "revenue.desc"},
        {"query": "bad\x01control"},
    ],
)
def test_bad_parameters_are_refused(client, upstream, params):
    calls, _ = upstream
    response = client.get("/tmdb/discover/movie", params=params)
    assert response.status_code == 400
    assert calls == []


def test_search_requires_a_query(client, upstream):
    calls, _ = upstream
    response = client.get("/tmdb/search/movie", params={"language": "it-IT"})
    assert response.status_code == 400
    assert calls == []


def test_client_never_sees_the_key_or_upstream_url(client, upstream):
    _, state = upstream
    state["error"] = urllib.error.HTTPError(
        "https://tmdb.example/3/search/movie?api_key=" + SECRET, 401, "Unauthorized", {}, None
    )
    response = client.get("/tmdb/search/movie", params={"query": "x"})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "tmdb_unavailable"
    assert SECRET not in response.text
    assert "tmdb.example" not in response.text


def test_missing_key_returns_503_without_calling_upstream(client, upstream, monkeypatch):
    calls, _ = upstream
    monkeypatch.delenv("VUE_APP_TMDB_API_KEY")
    response = client.get("/tmdb/movie/popular", params={"language": "en-US"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "tmdb_not_configured"
    assert calls == []


def test_oversized_response_is_refused(client, upstream):
    _, state = upstream
    state["body"] = b"x" * (tmdb_proxy.MAX_RESPONSE_BYTES + 10)
    response = client.get("/tmdb/movie/popular", params={"language": "en-US"})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "tmdb_too_large"


def test_check_returns_only_allowed_parameters():
    clean = tmdb_proxy.check("movie/popular", {"language": "it-IT", "page": "2"})
    assert clean == {"language": "it-IT", "page": "2"}
