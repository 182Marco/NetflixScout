"""Read-only proxy to TMDb for the frontend: the API key stays on the server.

The browser used to call TMDb with the key compiled into the JavaScript bundle, where anyone can
read it. Now it calls `GET /tmdb/<endpoint>` on this backend, which adds the key. Only the GET
endpoints the frontend uses are allowed, and only their parameters: anything else is refused
before a request leaves the server. Pure functions here; the route is in `routes/tmdb.py`.
"""
from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping

DEFAULT_BASE_URL = "https://api.themoviedb.org/3"
TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 2_000_000

# The endpoints the frontend calls (src/features/auth/api/tmdbApi.js), as paths under the TMDb base.
ALLOWED_PATHS = (
    re.compile(r"(movie|tv)/popular"),
    re.compile(r"trending/(movie|tv)/day"),
    re.compile(r"discover/(movie|tv)"),
    re.compile(r"(movie|tv)/\d{1,12}/videos"),
    re.compile(r"search/(movie|tv)"),
)

# Parameters the frontend sends. Any other name, or a value that does not match, is refused.
ALLOWED_PARAMS = {
    "language": re.compile(r"[a-z]{2}-[A-Z]{2}"),
    "page": re.compile(r"\d{1,2}"),
    "with_genres": re.compile(r"[0-9|,]{1,80}"),
    "sort_by": re.compile(r"popularity\.desc"),
    "query": re.compile(r"[^\x00-\x1f\x7f]{1,200}"),
}


class ProxyError(Exception):
    """A refusal or an upstream failure, with the HTTP status and a stable code for the client."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


def check(path: str, params: Mapping[str, str]) -> dict[str, str]:
    """The parameters to send, or `ProxyError`. Nothing is sent before this passes."""
    if not any(rule.fullmatch(path) for rule in ALLOWED_PATHS):
        raise ProxyError(404, "not_found", "unknown TMDb endpoint")
    clean: dict[str, str] = {}
    for name, value in params.items():
        rule = ALLOWED_PARAMS.get(name)
        if rule is None or not rule.fullmatch(value):
            raise ProxyError(400, "bad_parameter", f"parameter not allowed: {name}")
        clean[name] = value
    if path.startswith("search/") and "query" not in clean:
        raise ProxyError(400, "bad_parameter", "query is required")
    return clean


def upstream_url(base_url: str, path: str, params: Mapping[str, str], api_key: str) -> str:
    query = urllib.parse.urlencode({**params, "api_key": api_key})
    return f"{base_url.rstrip('/')}/{path}?{query}"


def fetch(base_url: str, path: str, params: Mapping[str, str], api_key: str) -> bytes:
    """The TMDb response body. Errors never carry the URL (it holds the key) and never chain it."""
    url = upstream_url(base_url, path, params, api_key)
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ProxyError(502, "tmdb_unavailable", "TMDb did not answer") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise ProxyError(502, "tmdb_too_large", "TMDb response too large") from None
    return body
