#!/usr/bin/env python3
"""Release manifest of NetflixScout: create it in CI and validate it on the VM (pure functions, stdlib only).

The manifest is /release.json inside the release image (GHCR, private). It names the images BY DIGEST and the commit
they were built from. The VM reads it with read-only credentials and refuses anything that is not exactly this shape.

Format (schema 1):
  {
    "schema": 1,
    "project": "netflixscout",
    "commit": "<40 hex, the commit CI tested>",
    "built_at": "<UTC, ISO 8601, ends with Z>",
    "images": {
      "backend":  "ghcr.io/182marco/netflixscout-backend@sha256:<64 hex>",
      "frontend": "ghcr.io/182marco/marco-m-netflix@sha256:<64 hex>"
    }
  }

Commands:
  release_manifest.py create --commit SHA --backend REF --frontend REF --out FILE
  release_manifest.py validate FILE            prints BACKEND_REF, FRONTEND_REF, COMMIT (one per line), exit 1 if invalid
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT = "netflixscout"
SCHEMA = 1
REPOS = {
    "backend": "ghcr.io/182marco/netflixscout-backend",
    "frontend": "ghcr.io/182marco/marco-m-netflix",
}
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_REF_RE = re.compile(r"^ghcr\.io/[a-z0-9._-]+/[a-z0-9._-]+@sha256:[0-9a-f]{64}$")
BUILT_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class ManifestError(ValueError):
    """The manifest is not a valid release of this project."""


@dataclass(frozen=True)
class ReleaseRefs:
    backend: str
    frontend: str
    commit: str


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise ManifestError(message)


def validate(data: object) -> ReleaseRefs:
    """Checks the shape, the project, the commit and the image references. Never trusts a tag."""
    _expect(isinstance(data, dict), "manifest is not a JSON object")
    _expect(set(data) == {"schema", "project", "commit", "built_at", "images"}, f"unexpected keys: {sorted(data)}")
    _expect(data["schema"] == SCHEMA, f"unsupported schema {data['schema']!r}")
    _expect(data["project"] == PROJECT, f"manifest is for project {data['project']!r}, not {PROJECT!r}")
    _expect(isinstance(data["commit"], str) and COMMIT_RE.match(data["commit"]) is not None, "commit is not a 40-hex sha")
    _expect(isinstance(data["built_at"], str) and BUILT_AT_RE.match(data["built_at"]) is not None, "built_at is not UTC ISO 8601")
    images = data["images"]
    _expect(isinstance(images, dict) and set(images) == {"backend", "frontend"}, "images must hold exactly backend and frontend")
    refs = {}
    for name in ("backend", "frontend"):
        ref = images[name]
        _expect(isinstance(ref, str) and DIGEST_REF_RE.match(ref) is not None, f"{name} is not a ghcr.io digest reference")
        repo = ref.split("@", 1)[0]
        _expect(repo == REPOS[name], f"{name} comes from {repo!r}, expected {REPOS[name]!r}")
        refs[name] = ref
    return ReleaseRefs(backend=refs["backend"], frontend=refs["frontend"], commit=data["commit"])


def create(commit: str, backend: str, frontend: str, built_at: str | None = None) -> dict:
    data = {
        "schema": SCHEMA,
        "project": PROJECT,
        "commit": commit,
        "built_at": built_at or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "images": {"backend": backend, "frontend": frontend},
    }
    validate(data)  # a manifest that would not be accepted is never written
    return data


def _load(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ManifestError(f"cannot read {path}: {error.__class__.__name__}") from None


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("create")
    c.add_argument("--commit", required=True)
    c.add_argument("--backend", required=True)
    c.add_argument("--frontend", required=True)
    c.add_argument("--out", required=True, type=Path)
    v = sub.add_parser("validate")
    v.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            data = create(args.commit, args.backend, args.frontend)
            args.out.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(f"manifest written: {args.out}")
            return 0
        refs = validate(_load(args.file))
        print(refs.backend)
        print(refs.frontend)
        print(refs.commit)
        return 0
    except ManifestError as error:
        print(f"invalid release manifest: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
