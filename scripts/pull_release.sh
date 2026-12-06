#!/usr/bin/env bash
# Pull-based release check of NetflixScout, run by the timer on the VM (deploy/host/netflixscout-release.timer).
# The VM reads the release manifest from GHCR with READ-ONLY credentials and deploys the digests it names. Nothing
# comes in over SSH, nothing is pushed from the VM, and no GitHub repository is touched.
#
# Steps:
#   1. take a lock (a second run does nothing);
#   2. pull the release image (its /bundle/release.json and deploy files), extract the bundle to a temporary directory;
#   3. validate release.json with the validator installed on the VM ($ROOT/bin/release_manifest.py), never with the copy
#      inside the release: a release cannot approve itself;
#   4. nothing to do if the digests are already the running ones;
#   5. nothing to do either if this exact release already failed (the timer must not retry it every five minutes);
#   6. install the bundle's deploy files (docker-compose.prod.yml, scripts/deploy_remote.sh) and deploy the digests.
#      deploy_remote.sh rolls back by itself to the last healthy digests if the new ones do not answer.
#
# Environment:
#   NETFLIXSCOUT_ROOT     default /srv/netflixscout
#   RELEASE_IMAGE         default ghcr.io/182marco/netflixscout-release:prod
#   DOMAIN                public host name (or in $ROOT/deploy.env after the first deploy)
#   RELEASE_VALIDATOR     default $ROOT/bin/release_manifest.py
# What it never does: `down`, volume or image removal, touching the data Volume, a `compose pull`.
set -euo pipefail

ROOT="${NETFLIXSCOUT_ROOT:-/srv/netflixscout}"
RELEASE_IMAGE="${RELEASE_IMAGE:-ghcr.io/182marco/netflixscout-release:prod}"
APP_DIR="$ROOT/app"
STATE_DIR="$ROOT/state"
VALIDATOR="${RELEASE_VALIDATOR:-$ROOT/bin/release_manifest.py}"
DEPLOY_ENV="$ROOT/deploy.env"
CURRENT="$STATE_DIR/current.env"
FAILED="$STATE_DIR/failed.env"

log() { echo "$(date -u +%FT%TZ) pull_release: $*"; }
die() { log "error: $*" >&2; exit 1; }

mkdir -p "$STATE_DIR"
exec 9> "$STATE_DIR/pull.lock"
flock -n 9 || { log "another check is running: nothing to do"; exit 0; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

docker pull "$RELEASE_IMAGE" > /dev/null || die "cannot pull the release image (credentials or network): nothing changed"

# a container is created only to read the bundle out of the image; the image has no entrypoint, so the command is a path
CID="$(docker create "$RELEASE_IMAGE" /bundle)"
docker cp "$CID:/bundle/." "$WORK/bundle" > /dev/null || { docker rm "$CID" > /dev/null; die "cannot read the bundle"; }
docker rm "$CID" > /dev/null

[[ -f "$WORK/bundle/release.json" ]] || die "the release has no release.json"
REFS="$(python3 "$VALIDATOR" validate "$WORK/bundle/release.json")" || die "release manifest rejected by $VALIDATOR"
BACKEND_REF="$(sed -n 1p <<< "$REFS")"
FRONTEND_REF="$(sed -n 2p <<< "$REFS")"
COMMIT="$(sed -n 3p <<< "$REFS")"

current_value() { [[ -f "$CURRENT" ]] && sed -n "s/^$1=//p" "$CURRENT" || true; }
if [[ "$BACKEND_REF" == "$(current_value BACKEND_IMAGE)" && "$FRONTEND_REF" == "$(current_value FRONTEND_IMAGE)" ]]; then
  log "up to date: $COMMIT is running"
  exit 0
fi

if [[ -f "$FAILED" ]] && [[ "$BACKEND_REF" == "$(sed -n 's/^BACKEND_IMAGE=//p' "$FAILED")" ]] \
   && [[ "$FRONTEND_REF" == "$(sed -n 's/^FRONTEND_IMAGE=//p' "$FAILED")" ]]; then
  log "this release already failed: waiting for a new one"
  exit 0
fi

DOMAIN="${DOMAIN:-$(sed -n 's/^DOMAIN=//p' "$DEPLOY_ENV" 2>/dev/null || true)}"
[[ -n "$DOMAIN" ]] || die "DOMAIN is not set"

# install the deploy files of the release (never the data, never the secrets); replaced atomically
mkdir -p "$APP_DIR/scripts"
for file in docker-compose.prod.yml scripts/deploy_remote.sh; do
  [[ -f "$WORK/bundle/$file" ]] || die "the release lacks $file"
  install -m 644 "$WORK/bundle/$file" "$APP_DIR/$file.new"
  mv "$APP_DIR/$file.new" "$APP_DIR/$file"
done
chmod 755 "$APP_DIR/scripts/deploy_remote.sh"

log "deploying $COMMIT"
if DOMAIN="$DOMAIN" "$APP_DIR/scripts/deploy_remote.sh" --digests "$BACKEND_REF" "$FRONTEND_REF" "sha-${COMMIT:0:12}"; then
  rm -f "$FAILED"
  log "deployed $COMMIT"
else
  printf 'BACKEND_IMAGE=%s\nFRONTEND_IMAGE=%s\nCOMMIT=%s\n' "$BACKEND_REF" "$FRONTEND_REF" "$COMMIT" > "$FAILED"
  die "release $COMMIT did not become healthy: the previous digests were restored by deploy_remote.sh"
fi
