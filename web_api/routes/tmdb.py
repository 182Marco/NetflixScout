"""`GET /tmdb/<endpoint>`: the TMDb proxy for the frontend (see `web_api/tmdb_proxy.py`).

The key is read here, per request, from the environment of this process (`VUE_APP_TMDB_API_KEY`,
the same name the backend already uses in `.env`). It is never logged and never returned.
"""
from __future__ import annotations

import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from .. import tmdb_proxy

router = APIRouter()


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


@router.get("/tmdb/{path:path}")
def tmdb(path: str, request: Request) -> Response:
    api_key = os.environ.get("VUE_APP_TMDB_API_KEY", "").strip()
    if not api_key:
        return _error(503, "tmdb_not_configured", "TMDb key not set on the server")
    base_url = os.environ.get("VUE_APP_TMDB_BASE_URL", "").strip() or tmdb_proxy.DEFAULT_BASE_URL
    try:
        params = tmdb_proxy.check(path, dict(request.query_params))
        body = tmdb_proxy.fetch(base_url, path, params, api_key)
    except tmdb_proxy.ProxyError as exc:
        return _error(exc.status, exc.code, exc.message)
    return Response(
        content=body,
        media_type="application/json",
        headers={"Cache-Control": "private, max-age=300"},
    )
