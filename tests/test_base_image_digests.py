"""Every base image the project builds on or runs is pinned by digest, not by a tag that can move (offline, reads files)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}")


def _from_lines(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip().upper().startswith("FROM ")]


def _compose_images(path: Path) -> list[str]:
    images = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s+image:\s*(\S+)", line)
        if match:
            images.append(match.group(1))
    return images


def test_every_dockerfile_from_is_pinned_by_digest():
    dockerfiles = [ROOT / "Dockerfile", ROOT / "deploy" / "release" / "Dockerfile"]
    for path in dockerfiles:
        for line in _from_lines(path):
            if "scratch" in line:
                continue  # the empty base of the release artifact has no tag to move
            assert DIGEST.search(line), f"{path.name}: {line}"


def test_every_compose_image_is_pinned_by_digest_or_comes_from_the_deploy_env():
    for path in [ROOT / "docker-compose.prod.yml", ROOT / "deploy" / "edge" / "docker-compose.edge.yml"]:
        for image in _compose_images(path):
            if image.startswith("${"):
                continue  # BACKEND_IMAGE and FRONTEND_IMAGE: written by deploy_remote.sh as ghcr.io/...@sha256:...
            assert DIGEST.search(image), f"{path.name}: {image}"


def test_the_backend_base_image_is_the_verified_digest():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34" in text
