"""`scripts/start_backend.sh` decides CINEMA_DB_ORIGINAL_LANGUAGE before starting (dry run: nothing is started, no network).

The candidate check is the real one (`python -m tool.cinema_db.experimental`): the flag is exported only when candidate 7 passes it; a value or a conflicting
variable given by the caller is never overridden. The real-file cases are skipped when candidate 7 is not on this machine.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tool.cinema_db import experimental

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = experimental.DEFAULT_PATH


def _run(**env: str) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CINEMA_DB", "START_BACKEND"))}
    return subprocess.run(["sh", str(ROOT / "scripts" / "start_backend.sh")], env={**base, "START_BACKEND_DRY_RUN": "1", **env}, capture_output=True, text=True, timeout=60)


needs_candidate = pytest.mark.skipif(not CANDIDATE.is_file(), reason="candidate 7 is not on this machine")


@needs_candidate
def test_a_verified_candidate_turns_the_flag_on():
    result = _run()
    assert result.returncode == 0 and "CINEMA_DB_ORIGINAL_LANGUAGE=1" in result.stdout


def test_a_candidate_that_fails_its_checks_leaves_the_flag_unset(tmp_path: Path):
    bogus = tmp_path / "not_a_database.sqlite3"
    bogus.write_text("x")
    result = _run(CINEMA_DB_EXPERIMENTAL_PATH=str(bogus))
    assert result.returncode == 0 and "CINEMA_DB_ORIGINAL_LANGUAGE=unset" in result.stdout and "NOT selected" in result.stderr


@needs_candidate
def test_the_caller_wins():
    assert "CINEMA_DB_ORIGINAL_LANGUAGE=0" in _run(CINEMA_DB_ORIGINAL_LANGUAGE="0").stdout
    assert "unset" in _run(CINEMA_DB_ENABLED="0").stdout
    assert "unset" in _run(CINEMA_DB_PATH="/somewhere/else.sqlite3").stdout


def test_the_check_command_reports_a_missing_file(tmp_path: Path):
    result = subprocess.run([str(ROOT / ".venv" / "bin" / "python"), "-m", "tool.cinema_db.experimental", str(tmp_path / "missing.sqlite3")], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 1 and "does not exist" in result.stdout
