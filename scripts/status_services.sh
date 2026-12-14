#!/bin/sh
# Shows which NetflixScout services are running (Qdrant 6333, backend 8000/8001, frontend 8080).
#
#   ./scripts/status_services.sh        exit 0 = nothing running (all stopped), exit 1 = something is still running
#   PORTS="6333 8000" ./scripts/status_services.sh   to check other ports
set -u
PORTS="${PORTS:-6333 8000 8001 8080}"
running=0
for p in $PORTS; do
  line=$(lsof -nP -iTCP:"$p" -sTCP:LISTEN 2>/dev/null | awk 'NR==2 {print $1" (pid "$2")"}')
  if [ -n "$line" ]; then
    echo "port $p: RUNNING  $line"; running=1
    case "$p" in 8000|8001)  # what the RUNNING process was started with (its own environment, not .env): the original-language database or the reference one
      pid=$(lsof -nP -iTCP:"$p" -sTCP:LISTEN 2>/dev/null | awk 'NR==2 {print $2}')
      if ps eww -p "$pid" 2>/dev/null | tr ' ' '\n' | grep -qx "CINEMA_DB_ORIGINAL_LANGUAGE=1"; then echo "         cinema database: candidate 7 (original language ON)"; else echo "         cinema database: reference (original language OFF)"; fi ;;
    esac
  else echo "port $p: free"; fi
done
if [ "$running" -eq 0 ]; then echo "=> all stopped"; else echo "=> something is still running (nf-stop to stop it)"; fi
exit "$running"
