"""Regression: the TMDb key must never reach the frontend build (it would sit in the public bundle)."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_release_workflow_passes_no_tmdb_build_arg():
    text = (ROOT / ".github/workflows/cd-release.yml").read_text(encoding="utf-8")
    assert "VUE_APP_TMDB" not in text


def test_dev_compose_passes_no_tmdb_build_arg():
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    frontend = text.split("  frontend:", 1)[1].split("\n  ", 1)[0]
    assert "VUE_APP_TMDB" not in frontend
