#!/usr/bin/env bash
# Deploy the NetflixScout application stack on the VM. Two entry points, both pinned by digest:
#
#   scripts/deploy_remote.sh --digests BACKEND_REF FRONTEND_REF LABEL   (used by scripts/pull_release.sh)
#       BACKEND_REF / FRONTEND_REF are ghcr.io/...@sha256:<64 hex> taken from a validated release manifest.
#   DOMAIN=example.org scripts/deploy_remote.sh IMAGE_TAG                (manual: resolves the tag to its digest first)
#
# What it does, both modes:
# - pulls each digest reference (a tag is never run) and checks that Docker reports it as a repo digest;
# - writes BACKEND_IMAGE and FRONTEND_IMAGE to $ROOT/deploy.env: the compose file runs only those;
# - starts the stack with `up -d` (no `compose pull` by tag);
# - waits until the site and the backend readiness answer 200 through the edge proxy;
# - if the new digests do not become healthy, starts the digests of the last successful deploy again ($ROOT/state/current.env).
#
# What it never does: `down`, `down -v`, `docker rm`, `docker volume`, `docker image prune`, touching the data Volume or
# host data. The Qdrant storage and the cinema database are on the data Volume and are not part of any image.
#
# Environment (all optional except DOMAIN):
#   DOMAIN                  public host name of NetflixScout, served by the edge proxy (required)
#   NETFLIXSCOUT_ROOT       system-disk root, default /srv/netflixscout (deploy.env, state/, .env)
#   BACKEND_REPO            default ghcr.io/182marco/netflixscout-backend   (tag mode only)
#   FRONTEND_REPO           default ghcr.io/182marco/marco-m-netflix        (tag mode only)
#   HEALTH_ATTEMPTS         healthcheck tries, default 30
#   HEALTH_SLEEP            seconds between tries, default 10
#   HEALTH_BACKEND_URL      default https://$DOMAIN/api/ready
#   HEALTH_FRONTEND_URL     default https://$DOMAIN/
set -euo pipefail

usage() {
  echo "usage: DOMAIN=example.org $0 IMAGE_TAG | $0 --digests BACKEND_REF FRONTEND_REF LABEL" >&2
  exit 2
}

MODE="tag"
if [[ "${1:-}" == "--digests" ]]; then
  [[ $# -eq 4 ]] || usage
  MODE="digests"
  BACKEND_REF="$2"
  FRONTEND_REF="$3"
  TAG="$4"
  [[ "$BACKEND_REF" =~ ^ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]] || { echo "BACKEND_REF is not a digest reference" >&2; exit 2; }
  [[ "$FRONTEND_REF" =~ ^ghcr\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$ ]] || { echo "FRONTEND_REF is not a digest reference" >&2; exit 2; }
else
  [[ $# -eq 1 && -n "$1" ]] || usage
  TAG="$1"
  case "$TAG" in
    *[!A-Za-z0-9._-]*) echo "invalid tag: only letters, digits, dot, underscore and dash" >&2; exit 2 ;;
  esac
fi
case "$TAG" in
  *[!A-Za-z0-9._-]*) echo "invalid label: only letters, digits, dot, underscore and dash" >&2; exit 2 ;;
esac
: "${DOMAIN:?set DOMAIN, the public host name served by the edge proxy}"

ROOT="${NETFLIXSCOUT_ROOT:-/srv/netflixscout}"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="$ROOT/state"
CURRENT="$STATE_DIR/current.env"
DEPLOY_ENV="$ROOT/deploy.env"
BACKEND_REPO="${BACKEND_REPO:-ghcr.io/182marco/netflixscout-backend}"
FRONTEND_REPO="${FRONTEND_REPO:-ghcr.io/182marco/marco-m-netflix}"
ATTEMPTS="${HEALTH_ATTEMPTS:-30}"
SLEEP_SECONDS="${HEALTH_SLEEP:-10}"
BACKEND_URL="${HEALTH_BACKEND_URL:-https://$DOMAIN/api/ready}"
FRONTEND_URL="${HEALTH_FRONTEND_URL:-https://$DOMAIN/}"

mkdir -p "$STATE_DIR"

compose() {
  docker compose --project-directory "$APP_DIR" -f "$APP_DIR/docker-compose.prod.yml" --env-file "$DEPLOY_ENV" "$@"
}

# pulls a reference and prints the digest reference it resolved to. A digest reference must be among the RepoDigests
# Docker reports for it; a tag must report at least one digest (the first one is used). Dies otherwise.
pull_digest() {
  local ref="$1" out digest=""
  docker pull "$ref" >/dev/null
  out="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$ref" 2>/dev/null || true)"
  if [[ "$ref" == *@sha256:* ]]; then
    grep -qxF "$ref" <<< "$out" && digest="$ref"
  else
    digest="$(grep -m1 '@sha256:' <<< "$out" || true)"
  fi
  [[ -n "$digest" ]] || { echo "no digest reported for $ref: refusing to deploy" >&2; return 1; }
  printf '%s' "$digest"
}

# writes deploy.env atomically: the two digests are what the compose file runs
write_env() {
  local backend="$1" frontend="$2" label="$3" tmp
  tmp="$(mktemp "$ROOT/.deploy.env.XXXXXX")"
  printf 'BACKEND_TAG=%s\nFRONTEND_TAG=%s\nBACKEND_IMAGE=%s\nFRONTEND_IMAGE=%s\nDOMAIN=%s\n' \
    "$label" "$label" "$backend" "$frontend" "$DOMAIN" > "$tmp"
  chmod 644 "$tmp"
  mv "$tmp" "$DEPLOY_ENV"
}

# the record of the last healthy deploy: label and digests, empty on the first deploy
last_good_value() {
  [[ -f "$CURRENT" ]] || return 0
  sed -n "s/^$1=//p" "$CURRENT"
}

# pulls both digests, writes deploy.env and starts the stack; sets DIGEST_BACKEND / DIGEST_FRONTEND
deploy_digests_new() {
  DIGEST_BACKEND="$(pull_digest "$1")" || return 1
  DIGEST_FRONTEND="$(pull_digest "$2")" || return 1
  write_env "$DIGEST_BACKEND" "$DIGEST_FRONTEND" "$3"
  compose up -d --remove-orphans
}

# starts digests already recorded (rollback): no pull, the images are already on the VM
deploy_digests_recorded() {
  write_env "$1" "$2" "$3"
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

record() {
  local tmp
  tmp="$(mktemp "$STATE_DIR/.current.XXXXXX")"
  printf 'TAG=%s\nBACKEND_IMAGE=%s\nFRONTEND_IMAGE=%s\n' "$1" "$2" "$3" > "$tmp"
  mv "$tmp" "$CURRENT"
}

PREVIOUS_TAG="$(last_good_value TAG)"
PREVIOUS_BACKEND="$(last_good_value BACKEND_IMAGE)"
PREVIOUS_FRONTEND="$(last_good_value FRONTEND_IMAGE)"
echo "deploying $TAG ($MODE; last healthy: ${PREVIOUS_TAG:-none})"

if [[ "$MODE" == "digests" ]]; then
  NEW_BACKEND="$BACKEND_REF"
  NEW_FRONTEND="$FRONTEND_REF"
  attempt_new() { deploy_digests_new "$NEW_BACKEND" "$NEW_FRONTEND" "$TAG"; }
else
  BACKEND_REF="$BACKEND_REPO:$TAG"
  FRONTEND_REF="$FRONTEND_REPO:$TAG"
  attempt_new() { deploy_digests_new "$BACKEND_REF" "$FRONTEND_REF" "$TAG"; }
fi

if attempt_new && healthy; then
  record "$TAG" "$DIGEST_BACKEND" "$DIGEST_FRONTEND"
  echo "deploy ok: $TAG ($DIGEST_BACKEND, $DIGEST_FRONTEND)"
  exit 0
fi

echo "deploy of $TAG did not become healthy" >&2
if [[ -n "$PREVIOUS_BACKEND" && -n "$PREVIOUS_FRONTEND" ]]; then
  echo "rolling back to $PREVIOUS_TAG by digest" >&2
  if deploy_digests_recorded "$PREVIOUS_BACKEND" "$PREVIOUS_FRONTEND" "$PREVIOUS_TAG" && healthy; then
    echo "rollback ok: $PREVIOUS_TAG is serving again" >&2
  else
    echo "rollback to $PREVIOUS_TAG did not become healthy: check the VM with docker compose ps" >&2
  fi
else
  echo "no earlier healthy deploy to roll back to" >&2
fi
exit 1
