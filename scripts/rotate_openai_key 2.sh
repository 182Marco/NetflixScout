#!/usr/bin/env bash
# Replace OPENAI_API_KEY in the system-disk env file of NetflixScout. Run ON THE SERVER, as root.
#
#   scripts/rotate_openai_key.sh            key typed at a hidden prompt (preferred: nothing lands in shell history)
#   printf '%s\n' "$KEY" | scripts/rotate_openai_key.sh     one line on stdin (only when the key is already in a file you own)
#
# The key is never printed, echoed, logged or passed on the command line. The value of the file is never shown.
# Writes a backup of the previous file (mode 600, same directory) and replaces the file atomically.
# It restarts nothing: afterwards run scripts/recreate_backend.sh (only the backend, never Qdrant).
#
# Environment: NETFLIXSCOUT_ROOT (default /srv/netflixscout).
set -euo pipefail

die() { echo "rotate_openai_key: $*" >&2; exit 1; }

ROOT="${NETFLIXSCOUT_ROOT:-/srv/netflixscout}"
ENV_FILE="$ROOT/.env"
[[ -f "$ENV_FILE" ]] || die "$ENV_FILE does not exist: nothing to replace"
[[ "$(basename "$ENV_FILE")" == ".env" ]] || die "unexpected env file"

umask 077

if [[ -t 0 ]]; then
  read -rs -p "New OpenAI key (input hidden): " KEY
  echo >&2
else
  IFS= read -r KEY || true
fi

# shape check only: OpenAI keys start with sk- and contain no spaces. The value is not printed on failure.
if ! [[ "${KEY:-}" =~ ^sk-[A-Za-z0-9_-]{20,}$ ]]; then
  die "the value does not look like an OpenAI key (expected sk-..., no spaces): nothing was changed"
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup="$ENV_FILE.bak-$stamp"
cp -p "$ENV_FILE" "$backup"
chmod 600 "$backup"

tmp="$(mktemp "$ROOT/.env.XXXXXX")"
chmod 600 "$tmp"
# the key goes through ENVIRON, never through awk -v (which would interpret escapes) nor the command line
NEW_KEY="$KEY" awk '
  BEGIN { key = ENVIRON["NEW_KEY"]; done = 0 }
  /^OPENAI_API_KEY=/ { if (!done) { print "OPENAI_API_KEY=" key; done = 1 }; next }
  { print }
  END { if (!done) print "OPENAI_API_KEY=" key }
' "$ENV_FILE" > "$tmp"

count="$(grep -c '^OPENAI_API_KEY=' "$tmp" || true)"
if [[ "$count" != "1" ]]; then
  rm -f "$tmp"
  die "the new file would have $count OPENAI_API_KEY lines: nothing was changed (backup kept: $backup)"
fi

mv "$tmp" "$ENV_FILE"
chmod 600 "$ENV_FILE"
unset KEY

echo "OPENAI_API_KEY replaced in $ENV_FILE (value not shown)."
echo "previous file kept as $backup (mode 600): delete it once the chat answers, it contains the old key."
echo "next: scripts/recreate_backend.sh"
