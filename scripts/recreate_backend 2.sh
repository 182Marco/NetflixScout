#!/usr/bin/env bash
# Recreate ONLY the NetflixScout backend container, with the image it is told to run. Run ON THE SERVER, as root.
#
#   scripts/recreate_backend.sh                         backend image from $ROOT/deploy.env (after a scripted release)
#   BACKEND_IMAGE=netflixscout-backend:tmdb-proxy-fcdf778 scripts/recreate_backend.sh   explicit image (manual rollback)
#
# Never touches qdrant or the edge: `up --no-deps backend` starts and recreates only the backend. No `down`, no volumes.
# Waits until the backend reports healthy. Prints no environment values.
#
# Environment:
#   NETFLIXSCOUT_ROOT   default /srv/netflixscout (deploy.env, .env)
#   APP_DIR             default $ROOT/app (docker-compose.prod.yml)
#   BACKEND_IMAGE       overrides the image of deploy.env
#   HEALTH_ATTEMPTS     default 30, one check every 2 s
set -euo pipefail

die() { echo "recreate_backend: $*" >&2; exit 1; }

ROOT="${NETFLIXSCOUT_ROOT:-/srv/netflixscout}"
APP_DIR="${APP_DIR:-$ROOT/app}"
COMPOSE_FILE="$APP_DIR/docker-compose.prod.yml"
DEPLOY_ENV="$ROOT/deploy.env"
ENV_FOR_COMPOSE="$ROOT/.backend-only.env"
ATTEMPTS="${HEALTH_ATTEMPTS:-30}"
CONTAINER="netflixscout-backend-1"

[[ $# -eq 0 ]] || die "takes no arguments: it recreates the backend and nothing else"
[[ -f "$COMPOSE_FILE" ]] || die "$COMPOSE_FILE not found"

if [[ -n "${BACKEND_IMAGE:-}" ]]; then
  backend="$BACKEND_IMAGE"
elif [[ -f "$DEPLOY_ENV" ]]; then
  backend="$(sed -n 's/^BACKEND_IMAGE=//p' "$DEPLOY_ENV")"
else
  die "no BACKEND_IMAGE: set it, or create $DEPLOY_ENV with a release"
fi
[[ -n "$backend" ]] || die "BACKEND_IMAGE is empty"

# the compose file refuses to render without FRONTEND_IMAGE, even for one service: the frontend is never started here
if [[ -f "$DEPLOY_ENV" ]] && grep -q '^FRONTEND_IMAGE=' "$DEPLOY_ENV"; then
  frontend="$(sed -n 's/^FRONTEND_IMAGE=//p' "$DEPLOY_ENV")"
else
  frontend="$backend"
fi

umask 077
{
  printf 'BACKEND_IMAGE=%s\n' "$backend"
  printf 'FRONTEND_IMAGE=%s\n' "$frontend"
} > "$ENV_FOR_COMPOSE"
chmod 600 "$ENV_FOR_COMPOSE"

compose() {
  docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FOR_COMPOSE" "$@"
}

compose config --quiet || die "the compose file does not render with this image: nothing was started"

# the only container action: the backend, without its dependencies, recreated from the new image
compose up -d --no-deps --force-recreate backend

for ((i = 1; i <= ATTEMPTS; i++)); do
  status="$(docker inspect --format '{{.State.Health.Status}}' "$CONTAINER" 2>/dev/null || echo missing)"
  if [[ "$status" == "healthy" ]]; then
    echo "backend healthy ($CONTAINER). qdrant and the edge were not touched."
    exit 0
  fi
  sleep 2
done
die "backend not healthy after $ATTEMPTS checks (status: $status). Check: docker logs $CONTAINER --tail 50"
