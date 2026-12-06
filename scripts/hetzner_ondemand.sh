#!/usr/bin/env bash
# On-demand lifecycle of the production VM on Hetzner Cloud (plan: DEPLOYMENT_HETZNER_PLAN.md, sections 21bis, 22, 31, 32).
#
#   scripts/hetzner_ondemand.sh status     server present or absent, its state, and the data Volume's attachment
#   scripts/hetzner_ondemand.sh wake       create the server, attach the data Volume, wait until /api/ready answers
#   scripts/hetzner_ondemand.sh sleep      stop the stack, snapshot the system disk and CHECK it exists, unmount and
#                                          DETACH the data Volume (verified), then DELETE the server. The Volume is never deleted.
#   scripts/hetzner_ondemand.sh snapshot   stop the stack, snapshot the system disk, start the stack again, keep only the newest
#
# Where the data lives: the Volume (HCLOUD_VOLUME_ID, Helsinki hel1) is mounted on the server at /srv/data (by UUID, see
# deploy/host/). The system disk keeps only what is cheap to recreate or is a secret: the .env file, the deploy files, the
# host configuration. The snapshot therefore stays small; the Volume is the only copy of the data.
#
# Safety rules (tested offline in tests/test_hetzner_ondemand.py):
#   - a server is deleted only after: stack stopped, snapshot succeeded and listed, Volume unmounted and detached (verified);
#   - if any step fails the server is kept (and the stack started again when possible);
#   - the Volume is never deleted, formatted or resized by this script;
#   - the old snapshots are pruned only after the new one is confirmed, and never without the id of the one to keep.
#
# Environment:
#   HCLOUD_TOKEN          API token with Read & Write (only in your shell, never in a file of the repository)
#   HCLOUD_SSH_KEY_ID     id of the SSH key that goes on the new server (the deploy key)
#   HCLOUD_FIREWALL_ID    id of the Cloud Firewall (22 from your IP, 80 and 443 from anywhere)
#   HCLOUD_PRIMARY_IP_ID  id of the Primary IPv4 (created once, in the console)
#   HCLOUD_VOLUME_ID      id of the data Volume (10 GB, hel1); must be in the same location as the server
#   HOST_SSH              ssh target of the VM, for example deploy@203.0.113.10 (needed by sleep and snapshot)
#   HOST_SSH_KEY          path of the deploy private key on this machine (optional, ssh default otherwise)
#   DOMAIN                public host name, used by wake to wait for /api/ready
# Optional: HCLOUD_SERVER_NAME (default netflixscout), HCLOUD_SERVER_TYPE (default cpx22), HCLOUD_LOCATION (default hel1),
#   WAKE_ATTEMPTS (default 30), WAKE_SLEEP (default 10), NETFLIXSCOUT_ROOT (default /srv/netflixscout).
set -euo pipefail

API="https://api.hetzner.cloud/v1"
SNAPSHOT_DESCRIPTION="netflixscout-ondemand"
NAME="${HCLOUD_SERVER_NAME:-netflixscout}"
TYPE="${HCLOUD_SERVER_TYPE:-cpx22}"
LOCATION="${HCLOUD_LOCATION:-hel1}"
ATTEMPTS="${WAKE_ATTEMPTS:-30}"
SLEEP_SECONDS="${WAKE_SLEEP:-10}"
ROOT="${NETFLIXSCOUT_ROOT:-/srv/netflixscout}"
APP_DIR="$ROOT/app"
DATA_MOUNT="/srv/data"

die() {
  echo "error: $*" >&2
  exit 1
}

# JSON helper (no jq on the machine): `py 'expression'` reads the JSON document on stdin as `d`
py() {
  python3 -c 'import json,sys; d=json.load(sys.stdin); exec(sys.argv[1])' "$1"
}

# one API call; prints the body, dies with the HTTP status on a non-2xx answer. The token goes through a config file
# (curl -K) so it never appears in the process list.
api() {
  local method="$1" path="$2" body="${3:-}" out status tmp
  [[ -n "${HCLOUD_TOKEN:-}" ]] || die "set HCLOUD_TOKEN"
  tmp="$(mktemp)"
  chmod 600 "$tmp"
  printf 'header = "Authorization: Bearer %s"\n' "$HCLOUD_TOKEN" > "$tmp"
  if [[ -n "$body" ]]; then
    out="$(curl -sS -K "$tmp" -X "$method" -H 'Content-Type: application/json' -d "$body" -w '\n%{http_code}' "$API$path")" || true
  else
    out="$(curl -sS -K "$tmp" -X "$method" -w '\n%{http_code}' "$API$path")" || true
  fi
  rm -f "$tmp"
  status="${out##*$'\n'}"
  out="${out%$'\n'*}"
  case "$status" in
    2*) printf '%s' "$out" ;;
    *) die "Hetzner API $method $path answered HTTP $status: $out" ;;
  esac
}

# id of the server, empty when it does not exist
server_id() {
  api GET "/servers?name=$NAME" | py 'print(d["servers"][0]["id"] if d["servers"] else "")'
}

# waits until an action is finished; dies on error
wait_action() {
  local id="$1" i status
  for ((i = 1; i <= ATTEMPTS * 6; i++)); do
    status="$(api GET "/actions/$id" | py 'print(d["action"]["status"])')"
    case "$status" in
      success) return 0 ;;
      error) die "action $id failed" ;;
    esac
    sleep "$SLEEP_SECONDS"
  done
  die "action $id did not finish in time"
}

# id of the newest snapshot made by this script, empty when none
latest_snapshot() {
  api GET "/images?type=snapshot&sort=created:desc" \
    | py 'print(next((i["id"] for i in d["images"] if i.get("description") == "'"$SNAPSHOT_DESCRIPTION"'"), ""))'
}

# id of the server a Volume is attached to, empty when detached
volume_server() {
  api GET "/volumes/$HCLOUD_VOLUME_ID" | py 'print((d["volume"]["server"] or ""))'
}

# run a command on the VM. HOST_SSH is required for these.
remote() {
  [[ -n "${HOST_SSH:-}" ]] || die "set HOST_SSH to the ssh target of the VM"
  local key_args=()
  if [[ -n "${HOST_SSH_KEY:-}" ]]; then
    key_args=(-i "$HOST_SSH_KEY")
  fi
  ssh "${key_args[@]+"${key_args[@]}"}" -o StrictHostKeyChecking=yes "$HOST_SSH" "$1"
}

stack() {
  # $1 = stop | up
  local action="$1"
  local compose="docker compose -f $APP_DIR/docker-compose.prod.yml --env-file $ROOT/deploy.env"
  if [[ "$action" == stop ]]; then
    remote "$compose stop"
  else
    remote "$compose up -d"
  fi
}

# mounts the data Volume on the VM (by UUID, the host script refuses to format or to create a filesystem) and starts
# docker if it was held back by the mount requirement
mount_data() {
  remote "sudo /usr/local/sbin/netflixscout-data-mount"
}

# unmounts the data Volume on the VM. The host script syncs, refuses a busy mount and never formats anything.
unmount_data() {
  remote "sudo /usr/local/sbin/netflixscout-data-umount"
}

# attaches the data Volume to the server $1 and waits for the action
attach_volume() {
  local server="$1" action
  action="$(api POST "/volumes/$HCLOUD_VOLUME_ID/actions/attach" \
    "$(python3 -c 'import json,sys; print(json.dumps({"server": int(sys.argv[1]), "automount": False}))' "$server")" \
    | py 'print(d["action"]["id"])')"
  wait_action "$action"
}

# detaches the Volume and checks that it is really detached: the server is deleted only after this
detach_volume() {
  local action server
  server="$(volume_server)"
  [[ -n "$server" ]] || { echo "volume already detached"; return 0; }
  action="$(api POST "/volumes/$HCLOUD_VOLUME_ID/actions/detach" "{}" | py 'print(d["action"]["id"])')"
  wait_action "$action"
  server="$(volume_server)"
  [[ -z "$server" ]] || die "volume $HCLOUD_VOLUME_ID still attached to server $server: nothing deleted"
  echo "volume $HCLOUD_VOLUME_ID detached (not deleted)"
}

wait_ready() {
  local i
  for ((i = 1; i <= ATTEMPTS; i++)); do
    if curl -fsS -o /dev/null --max-time 10 "https://${DOMAIN:?set DOMAIN}/api/ready"; then
      echo "ready: https://$DOMAIN/api/ready answers"
      return 0
    fi
    echo "waiting for /api/ready ($i/$ATTEMPTS)"
    sleep "$SLEEP_SECONDS"
  done
  die "/api/ready did not answer in time"
}

# body of the create_image request: a snapshot with our description
snapshot_body() {
  python3 -c 'import json,sys; print(json.dumps({"type":"snapshot","description":sys.argv[1]}))' "$SNAPSHOT_DESCRIPTION"
}

# creates a snapshot of the server $1 and prints its id. Dies unless the action succeeded AND the snapshot is listed,
# so a caller can delete the server only after a snapshot that really exists. The stack must be stopped by the caller.
make_snapshot() {
  local id="$1" action new
  action="$(api POST "/servers/$id/actions/create_image" "$(snapshot_body)" | py 'print(d["action"]["id"])')"
  echo "snapshot in progress (action $action)" >&2
  wait_action "$action"
  new="$(latest_snapshot)"
  [[ -n "$new" ]] || die "snapshot created but not listed: nothing deleted"
  printf '%s' "$new"
}

# deletes the snapshots made by this script except $1. Refuses to run without $1: it must never delete all of them.
prune_old_snapshots() {
  local keep="$1" old
  [[ -n "$keep" ]] || die "refusing to prune snapshots without the one to keep"
  for old in $(api GET "/images?type=snapshot" \
    | py 'print(" ".join(str(i["id"]) for i in d["images"] if i.get("description") == "'"$SNAPSHOT_DESCRIPTION"'" and str(i["id"]) != "'"$keep"'"))'); do
    api DELETE "/images/$old" > /dev/null
    echo "old snapshot $old deleted"
  done
}

cmd_status() {
  local id
  id="$(server_id)"
  if [[ -z "$id" ]]; then
    echo "absent (not billed)"
  else
    echo "present: server $id"
    api GET "/servers/$id" | py 'print("status:", d["server"]["status"])'
  fi
  if [[ -n "${HCLOUD_VOLUME_ID:-}" ]]; then
    local attached
    attached="$(volume_server)"
    echo "data volume $HCLOUD_VOLUME_ID: ${attached:+attached to server $attached}${attached:-detached}"
  fi
}

cmd_wake() {
  local id snapshot body
  : "${HCLOUD_VOLUME_ID:?set HCLOUD_VOLUME_ID: the data Volume must exist before the first wake}"
  id="$(server_id)"
  if [[ -n "$id" ]]; then
    echo "server already present: $id"
    if [[ -z "$(volume_server)" ]]; then
      attach_volume "$id"
      echo "data volume attached to the existing server"
    fi
  else
    : "${HCLOUD_SSH_KEY_ID:?set HCLOUD_SSH_KEY_ID}"
    : "${HCLOUD_FIREWALL_ID:?set HCLOUD_FIREWALL_ID}"
    : "${HCLOUD_PRIMARY_IP_ID:?set HCLOUD_PRIMARY_IP_ID}"
    [[ -z "$(api GET "/volumes/$HCLOUD_VOLUME_ID" | py 'print(d["volume"]["server"] or "")')" ]] \
      || die "volume $HCLOUD_VOLUME_ID is attached to another server: nothing created"
    snapshot="$(latest_snapshot)"
    [[ -n "$snapshot" ]] || die "no snapshot yet: run scripts/hetzner_ondemand.sh snapshot after the first deploy"
    body="$(python3 -c '
import json,sys
print(json.dumps({
  "name": sys.argv[1], "server_type": sys.argv[2], "location": sys.argv[3], "image": int(sys.argv[4]),
  "ssh_keys": [int(sys.argv[5])], "firewalls": [{"firewall": int(sys.argv[6])}],
  "public_net": {"enable_ipv4": True, "enable_ipv6": False, "ipv4": int(sys.argv[7])},
}))' "$NAME" "$TYPE" "$LOCATION" "$snapshot" "$HCLOUD_SSH_KEY_ID" "$HCLOUD_FIREWALL_ID" "$HCLOUD_PRIMARY_IP_ID")"
    local action
    action="$(api POST /servers "$body" | py 'print(d["action"]["id"])')"
    echo "creating the server from snapshot $snapshot (action $action)"
    wait_action "$action"
    id="$(server_id)"
    [[ -n "$id" ]] || die "server created but not found by name"
    attach_volume "$id"
    echo "data volume attached to server $id"
  fi
  # the Volume is now attached: mount it, then start the stack (docker waits for the mount, see deploy/host/)
  mount_data
  stack up
  wait_ready
}

cmd_sleep() {
  local id new
  id="$(server_id)"
  if [[ -z "$id" ]]; then
    echo "already absent"
    return 0
  fi
  stack stop
  if ! new="$(make_snapshot "$id")"; then
    stack up || true
    die "snapshot before deletion failed: the server is kept and the stack was started again"
  fi
  # the Volume leaves the server before the server is deleted: unmount (sync, no format), then detach and verify.
  # From here on a failure keeps the server and leaves the stack stopped: the data are safe, nothing was deleted.
  if ! unmount_data; then
    die "unmount of $DATA_MOUNT failed: server kept, stack stopped, volume still attached, nothing deleted"
  fi
  if ! detach_volume; then
    die "volume $HCLOUD_VOLUME_ID not detached: server kept, stack stopped, nothing deleted"
  fi
  api DELETE "/servers/$id" > /dev/null
  echo "server $id deleted after snapshot $new; the data Volume $HCLOUD_VOLUME_ID was detached and kept"
  prune_old_snapshots "$new"
}

cmd_snapshot() {
  local id new
  id="$(server_id)"
  [[ -n "$id" ]] || die "no server to snapshot: wake it first"
  stack stop
  if ! new="$(make_snapshot "$id")"; then
    stack up || true
    die "snapshot failed: the stack was started again"
  fi
  stack up
  echo "new snapshot: $new"
  prune_old_snapshots "$new"
}

case "${1:-}" in
  status) cmd_status ;;
  wake) cmd_wake ;;
  sleep) cmd_sleep ;;
  snapshot) cmd_snapshot ;;
  *) die "usage: $0 status|wake|sleep|snapshot" ;;
esac
