#!/usr/bin/env python3
"""Check that every GitHub Action in the given workflow files is pinned to a full commit SHA (read-only, stdlib only).

  python3 scripts/check_action_pins.py .github/workflows/*.yml

A reference is accepted only as  owner/repo[/path]@<40 hex>  followed by a comment with the human version
(e.g. `# v4.4.0`: the exact release, not a major tag). Local actions (./path) and docker:// references are not GitHub Actions and are not checked here.
Exit 0 = every reference is pinned; exit 1 = at least one is not (the list is printed). Never contacts GitHub.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

USES = re.compile(r"^\s*-?\s*uses:\s*(?P<ref>\S+)(?P<comment>\s+#.*)?\s*$")
PINNED = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
# The comment must name the exact release (v4.4.0), not a major tag (v4): a major tag moves, the comment is the audit trail.
EXACT_VERSION = re.compile(r"#\s*v\d+\.\d+\.\d+\b")


def scan(lines: list[str], name: str = "<text>") -> list[tuple[str, int, str, bool]]:
    """Return (file, line number, reference, pinned) for every GitHub Action reference."""
    found = []
    for number, line in enumerate(lines, 1):
        match = USES.match(line)
        if not match:
            continue
        ref = match.group("ref").strip("'\"")
        if ref.startswith(("./", "docker://")):
            continue
        has_version_comment = bool(EXACT_VERSION.search(match.group("comment") or ""))
        pinned = bool(PINNED.match(ref)) and has_version_comment
        found.append((name, number, ref, pinned))
    return found


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    rows = []
    for arg in argv:
        path = Path(arg)
        rows.extend(scan(path.read_text(encoding="utf-8").splitlines(), str(path)))
    unpinned = [r for r in rows if not r[3]]
    for name, number, ref, pinned in rows:
        print(f"{'OK     ' if pinned else 'UNPINNED'} {name}:{number} {ref}")
    print(f"{len(rows) - len(unpinned)} pinned, {len(unpinned)} not pinned")
    return 0 if not unpinned else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
