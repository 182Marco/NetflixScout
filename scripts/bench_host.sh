#!/usr/bin/env bash
# Read-only sampler for the benchmark on the real server (plan section 34). It only READS: free, df, uptime and
# `docker stats --no-stream`. It never starts, stops, pulls or writes anything except the CSV named by OUT.
#   OUT=/root/bench.csv SAMPLES=60 INTERVAL=10 scripts/bench_host.sh
set -euo pipefail

OUT="${OUT:?set OUT to the CSV file to append to}"
SAMPLES="${SAMPLES:-60}"
INTERVAL="${INTERVAL:-10}"
DATA_PATH="${DATA_PATH:-/srv/data}"
[[ "$SAMPLES" =~ ^[0-9]+$ && "$INTERVAL" =~ ^[0-9]+$ ]] || { echo "SAMPLES and INTERVAL must be integers" >&2; exit 2; }

if [[ ! -s "$OUT" ]]; then
  echo "timestamp_utc,mem_used_mib,mem_available_mib,swap_used_mib,load1,data_used_pct,container,cpu_pct,mem_usage,mem_pct" > "$OUT"
fi

for ((i = 1; i <= SAMPLES; i++)); do
  if [[ $i -gt 1 ]]; then sleep "$INTERVAL"; fi
  ts="$(date -u +%FT%TZ)"
  read -r _ total used _ _ avail < <(free -m | awk '/^Mem:/ {print "Mem:", $2, $3, $4, $5, $7}')
  swap_used="$(free -m | awk '/^Swap:/ {print $3}')"
  if [[ -r /proc/loadavg ]]; then load1="$(awk '{print $1}' /proc/loadavg)"; else load1="$(LC_ALL=C sysctl -n vm.loadavg | awk '{print $2}')"; fi
  load1="${load1//,/.}"
  data_pct="$(df -P "$DATA_PATH" 2>/dev/null | awk 'NR==2 {gsub("%","",$5); print $5}' || true)"
  docker stats --no-stream --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}},{{.MemPerc}}' | while IFS=, read -r name cpu usage pct; do
    printf '%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n' "$ts" "$used" "$avail" "$swap_used" "$load1" "${data_pct:-}" \
      "$name" "${cpu%\%}" "$usage" "${pct%\%}" >> "$OUT"
  done
done
echo "wrote $SAMPLES samples to $OUT"
