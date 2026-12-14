#!/bin/sh
# Starts the NetflixScout backend API (uvicorn, one worker) on 127.0.0.1:8000. Qdrant must already be running.
#
#   ./scripts/start_backend.sh        (Ctrl+C stops it; PORT=8001 ./scripts/start_backend.sh uses another port)
#
# Refuses to start if the port is already taken (a backend, or anything else, is listening there).
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-8000}"
# Original-language filter and awards ranking (candidate 7, TMDb original language): ON by default when the candidate passes its checks (schema 5 and the
# verified data digest, `python -m tool.cinema_db.experimental`). Never forced: a CINEMA_DB_ORIGINAL_LANGUAGE set by the caller (0 = off) wins, a caller's
# CINEMA_DB_PATH or CINEMA_DB_ENABLED=0 keeps the reference database, and a candidate that fails its checks leaves the flag unset (reference candidate 6).
if [ -z "${CINEMA_DB_ORIGINAL_LANGUAGE+x}" ]; then
  if [ -n "${CINEMA_DB_PATH:-}" ] || [ "${CINEMA_DB_ENABLED:-}" = "0" ]; then
    echo "Original-language database NOT selected: CINEMA_DB_PATH or CINEMA_DB_ENABLED=0 is set (reference database)." >&2
  elif [ -x "$ROOT/.venv/bin/python" ] && CANDIDATE="$(cd "$ROOT" && .venv/bin/python -m tool.cinema_db.experimental ${CINEMA_DB_EXPERIMENTAL_PATH:+"$CINEMA_DB_EXPERIMENTAL_PATH"} 2>&1)"; then
    export CINEMA_DB_ORIGINAL_LANGUAGE=1
    echo "Original-language database: candidate 7 verified ($CANDIDATE); CINEMA_DB_ORIGINAL_LANGUAGE=1." >&2
  else
    echo "Original-language database NOT selected, using the reference database: ${CANDIDATE:-.venv missing}" >&2
  fi
fi
if [ "${START_BACKEND_DRY_RUN:-}" = "1" ]; then  # decisions only (used by tests/test_start_backend_script.py): nothing is started
  echo "CINEMA_DB_ORIGINAL_LANGUAGE=${CINEMA_DB_ORIGINAL_LANGUAGE:-unset}"
  exit 0
fi
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $PORT is already in use:" >&2
  lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >&2
  echo "Stop it first (scripts/stop_services.sh) or choose another port with PORT=...." >&2
  exit 1
fi
if ! curl -s -m 3 http://127.0.0.1:6333/collections >/dev/null 2>&1; then
  echo "Qdrant does not answer on 127.0.0.1:6333: start it first (scripts/start_qdrant.sh)." >&2
  exit 1
fi
# Pages allowed to call the API from the browser (CORS). The built-in defaults (localhost:8080 and :5173) stay in the
# list; 127.0.0.1 and port 8081 are added. A WEB_API_CORS_ORIGINS set by the caller wins and replaces this list.
export WEB_API_CORS_ORIGINS="${WEB_API_CORS_ORIGINS:-http://localhost:8080,http://localhost:5173,http://localhost:8081,http://127.0.0.1:8080,http://127.0.0.1:5173,http://127.0.0.1:8081}"
cd "$ROOT"
[ -x .venv/bin/uvicorn ] || { echo ".venv/bin/uvicorn not found: create the virtualenv (see README)." >&2; exit 1; }
exec .venv/bin/uvicorn web_api.main:app --host 127.0.0.1 --port "$PORT"
