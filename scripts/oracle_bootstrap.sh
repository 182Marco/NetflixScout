#!/usr/bin/env bash
# One-time setup of the Oracle Always Free VM (Ubuntu 24.04, ARM). Run it ON the VM, as the default user:
#
#   sudo bash scripts/oracle_bootstrap.sh
#
# Safe to run again: each step checks before it changes anything. It does NOT log in to GHCR (that needs a token,
# see docs in .claude/plans/GITHUB_ACTIONS_IMPLEMENTATION_PLAN.md, step O5) and it does NOT copy data.
#
# Oracle's Ubuntu images ship with iptables rules that reject everything except SSH, so ports 80 and 443 are opened
# in the OS firewall as well as in the cloud security list (which is set in the Oracle console).
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "run with sudo" >&2
  exit 1
fi

ROOT="${NETFLIXSCOUT_ROOT:-/srv/netflixscout}"
SWAP_SIZE="${SWAP_SIZE:-4G}"
DEPLOY_USER="${SUDO_USER:-ubuntu}"

echo "== packages"
if ! command -v docker >/dev/null 2>&1; then
  apt-get update -y
  DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-v2 iptables-persistent curl
fi
systemctl enable --now docker
if id -nG "$DEPLOY_USER" | grep -qw docker; then
  echo "$DEPLOY_USER already in the docker group"
else
  usermod -aG docker "$DEPLOY_USER"
  echo "added $DEPLOY_USER to the docker group (takes effect at the next login)"
fi

echo "== swap (the VM has 12 GB or less of RAM; Qdrant may need headroom)"
if swapon --show | grep -q .; then
  echo "swap already on"
else
  fallocate -l "$SWAP_SIZE" /swapfile
  chmod 600 /swapfile
  mkswap /swapfile >/dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "swap $SWAP_SIZE created"
fi

echo "== OS firewall: HTTP and HTTPS"
for port in 80 443; do
  if iptables -C INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT 2>/dev/null; then
    echo "port $port already open"
  else
    # before the REJECT rule that Oracle's image puts at the end of INPUT
    reject_line="$(iptables -L INPUT --line-numbers -n | awk '/REJECT|reject-with/ {print $1; exit}')"
    if [[ -n "$reject_line" ]]; then
      iptables -I INPUT "$reject_line" -p tcp --dport "$port" -m state --state NEW -j ACCEPT
    else
      iptables -A INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT
    fi
    echo "port $port opened"
  fi
done
netfilter-persistent save >/dev/null
echo "rules saved (netfilter-persistent)"

echo "== directories"
install -d -m 0755 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$ROOT" "$ROOT/app" "$ROOT/data" "$ROOT/state"
install -d -m 0755 "$ROOT/qdrant_storage" "$ROOT/caddy/data" "$ROOT/caddy/config"
echo "layout ready under $ROOT:"
ls -la "$ROOT"

echo "== done"
echo "next: put the .env (never in git) at $ROOT/.env, the data under $ROOT/data and $ROOT/qdrant_storage, then the CD job runs"
