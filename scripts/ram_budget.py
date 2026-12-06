#!/usr/bin/env python3
"""Sum the memory caps (mem_limit) of one or more Compose files and compare them with a host budget.

Read-only: it parses the files, runs nothing, pulls nothing. The caps are ceilings, not usage: real use is measured
with scripts/bench_host.sh on the server. The reserve is an ASSUMPTION for the operating system, Docker and the kernel.

  python3 scripts/ram_budget.py --compose docker-compose.prod.yml --compose deploy/edge/docker-compose.edge.yml \
      --host-mib 8192 --reserve-mib 1536
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

UNITS = {"b": 1 / (1024 * 1024), "k": 1 / 1024, "m": 1, "g": 1024, "t": 1024 * 1024}


def to_mib(value) -> float:
    if isinstance(value, (int, float)):
        return float(value) / (1024 * 1024)
    text = str(value).strip().lower()
    number, unit = text.rstrip("bkmgt"), text[len(text.rstrip("bkmgt")):] or "b"
    if unit not in UNITS:
        raise ValueError(f"unknown memory unit in {value!r}")
    return float(number) * UNITS[unit[0]]


def caps(path: Path) -> dict[str, float | None]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    services = doc.get("services") or {}
    return {name: (to_mib(s["mem_limit"]) if s.get("mem_limit") else None) for name, s in services.items()}


def report(files: list[Path], host_mib: float, reserve_mib: float) -> tuple[str, bool]:
    lines, total, missing = [], 0.0, []
    for path in files:
        lines.append(f"{path}")
        for name, cap in caps(path).items():
            lines.append(f"  {name:<12} {'NO CAP' if cap is None else f'{cap:8.0f} MiB'}")
            if cap is None:
                missing.append(f"{path.name}:{name}")
            else:
                total += cap
    available = host_mib - reserve_mib
    headroom = available - total
    lines.append(f"sum of caps            {total:8.0f} MiB")
    lines.append(f"host                   {host_mib:8.0f} MiB")
    lines.append(f"reserve (ASSUMED)      {reserve_mib:8.0f} MiB")
    lines.append(f"left for the stack     {available:8.0f} MiB")
    lines.append(f"headroom if all caps hit {headroom:8.0f} MiB")
    ok = not missing and headroom >= 0
    if missing:
        lines.append("services without a cap: " + ", ".join(missing))
    return "\n".join(lines), ok


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--compose", action="append", required=True, type=Path)
    parser.add_argument("--host-mib", type=float, default=8192)
    parser.add_argument("--reserve-mib", type=float, default=1536)
    args = parser.parse_args(argv)
    text, ok = report(args.compose, args.host_mib, args.reserve_mib)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
