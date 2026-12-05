#!/usr/bin/env bash
# Deploy the production stack on the VM. Run by the CD job (.github/workflows/cd-release.yml) over SSH:
#
#   DOMAIN=example.org scripts/deploy_remote.sh IMAGE_TAG
#
# IMAGE_TAG is the tag of both images (backend and frontend): the commit that CI tested.
#
# What it does:
# - writes BACKEND_TAG, FRONTEND_TAG and DOMAIN to $ROOT/deploy.env, pulls the images, starts them with `up -d`;
# - waits until the site and the backend readiness answer 200 through Caddy;
# - if the new tag does not become healthy, starts the tag of the last successful deploy again ($ROOT/state/current.env).
#
# What it never does: `down`, `down -v`, deleting volumes or host data. The Qdrant storage and the cinema database
# live under $ROOT and are not part of any image.
#
# Environment (all optional except DOMAIN):
#   DOMAIN                  public host name served by Caddy (required)
#   NETFLIXSCOUT_ROOT       host data root, default /srv/netflixscout
#   HEALTH_ATTEMPTS         healthcheck tries, default 30
#   HEALTH_SLEEP            seconds between tries, default 10
#   HEALTH_BACKEND_URL      default https://$DOMAIN/api/ready
#   HEALTH_FRONTEND_URL     default https://$DOMAIN/
set -euo pipefail

usage() {
  echo "usage: DOMAIN=example.org $0 IMAGE_TAG" >&2
  exit 2
}

[[ $# -eq 1 && -n "$1" ]] || usage
TAG="$1"
case "$TAG" in
  *[!A-Za-z0-9._-]*) echo "invalid tag: only letters, digits, dot, underscore and dash" >&2; exit 2 ;;
esac
: "${DOMAIN:?set DOMAIN, the public host name served by Caddy}"

ROOT="${NETFLIXSCOUT_ROOT:-/srv/netflixscout}"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="$ROOT/state"
CURRENT="$STATE_DIR/current.env"
DEPLOY_ENV="$ROOT/deploy.env"
ATTEMPTS="${HEALTH_ATTEMPTS:-30}"
SLEEP_SECONDS="${HEALTH_SLEEP:-10}"
BACKEND_URL="${HEALTH_BACKEND_URL:-https://$DOMAIN/api/ready}"
FRONTEND_URL="${HEALTH_FRONTEND_URL:-https://$DOMAIN/}"

mkdir -p "$STATE_DIR"

compose() {
  docker compose --project-directory "$APP_DIR" -f "$APP_DIR/docker-compose.prod.yml" --env-file "$DEPLOY_ENV" "$@"
}

# the tag of the last deploy that became healthy, empty on the first deploy
last_good_tag() {
  if [[ -f "$CURRENT" ]]; then
    sed -n 's/^TAG=//p' "$CURRENT"
  fi
}

# write the tags and start the stack with that tag
start() {
  printf 'BACKEND_TAG=%s\nFRONTEND_TAG=%s\nDOMAIN=%s\n' "$1" "$1" "$DOMAIN" > "$DEPLOY_ENV"
  compose pull
  compose up -d --remove-orphans
}

# true when the site and the backend readiness answer 200, within ATTEMPTS tries
healthy() {
  local i
  for ((i = 1; i <= ATTEMPTS; i++)); do
    if curl -fsS -o /dev/null --max-time 10 "$BACKEND_URL" && curl -fsS -o /dev/null --max-time 10 "$FRONTEND_URL"; then
      return 0
    fi
    echo "waiting for the site ($i/$ATTEMPTS)"
    sleep "$SLEEP_SECONDS"
  done
  return 1
}

PREVIOUS="$(last_good_tag)"
echo "deploying $TAG (last healthy: ${PREVIOUS:-none})"

if start "$TAG" && healthy; then
  printf 'TAG=%s\n' "$TAG" > "$CURRENT"
  echo "deploy ok: $TAG"
  exit 0
fi

echo "deploy of $TAG did not become healthy" >&2
if [[ -n "$PREVIOUS" ]]; then
  echo "rolling back to $PREVIOUS" >&2
  if start "$PREVIOUS" && healthy; then
    echo "rollback ok: $PREVIOUS is serving again" >&2
  else
    echo "rollback to $PREVIOUS did not become healthy: check the VM with docker compose ps" >&2
  fi
else
  echo "no earlier healthy deploy to roll back to" >&2
fi
exit 1
