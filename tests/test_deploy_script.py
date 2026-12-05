"""scripts/deploy_remote.sh: deploy, healthcheck and rollback, with fake docker and curl (offline, no network)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deploy_remote.sh"

DOCKER_STUB = """#!/usr/bin/env bash
# fake docker: records every call; `docker compose ...` is the only form the script uses
echo "$*" >> "$STUB_LOG"
exit 0
"""

# fake curl: the new tag (STUB_BAD_TAG) never answers; every other tag answers 200
CURL_STUB = """#!/usr/bin/env bash
if grep -q "BACKEND_TAG=${STUB_BAD_TAG:-__none__}\\$" "$NETFLIXSCOUT_ROOT/deploy.env" 2>/dev/null; then
  exit 22
fi
exit 0
"""


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", DOCKER_STUB), ("curl", CURL_STUB)):
        stub = bin_dir / name
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
    root = tmp_path / "srv"
    root.mkdir()
    log = tmp_path / "docker.log"
    values = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "NETFLIXSCOUT_ROOT": str(root),
        "STUB_LOG": str(log),
        "DOMAIN": "example.test",
        "HEALTH_ATTEMPTS": "2",
        "HEALTH_SLEEP": "0",
    }
    return {"values": values, "root": root, "log": log}


def _run(env, *args, **extra):
    values = {**env["values"], **extra}
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=values,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _calls(env) -> list[str]:
    return env["log"].read_text(encoding="utf-8").splitlines() if env["log"].exists() else []


def _current(env) -> str:
    return (env["root"] / "state" / "current.env").read_text(encoding="utf-8")


def test_first_deploy_that_is_healthy_is_recorded(env):
    result = _run(env, "good1")

    assert result.returncode == 0, result.stderr
    assert _current(env) == "TAG=good1\n"
    assert "BACKEND_TAG=good1" in (env["root"] / "deploy.env").read_text(encoding="utf-8")


def test_a_new_tag_that_does_not_answer_rolls_back_to_the_last_healthy_one(env):
    assert _run(env, "good1").returncode == 0

    result = _run(env, "bad2", STUB_BAD_TAG="bad2")

    assert result.returncode == 1
    assert "rolling back to good1" in result.stderr
    assert "rollback ok: good1" in result.stderr
    assert _current(env) == "TAG=good1\n"
    assert "BACKEND_TAG=good1" in (env["root"] / "deploy.env").read_text(encoding="utf-8")
    # first deploy, the failed one, then the rollback: three `up -d`
    assert sum("up -d" in call for call in _calls(env)) == 3


def test_a_failing_first_deploy_has_nothing_to_roll_back_to(env):
    result = _run(env, "bad1", STUB_BAD_TAG="bad1")

    assert result.returncode == 1
    assert "no earlier healthy deploy" in result.stderr
    assert not (env["root"] / "state" / "current.env").exists()


def test_the_script_never_stops_the_stack_or_removes_volumes(env):
    assert _run(env, "good1").returncode == 0
    assert _run(env, "bad2", STUB_BAD_TAG="bad2").returncode == 1

    for call in _calls(env):
        words = call.split()
        assert "down" not in words, call
        assert "-v" not in words and "--volumes" not in words, call
        assert "rm" not in words, call


def test_without_a_tag_it_prints_usage_and_does_nothing(env):
    result = _run(env)

    assert result.returncode == 2
    assert "usage" in result.stderr
    assert _calls(env) == []


def test_a_tag_with_a_slash_is_refused(env):
    result = _run(env, "ghcr.io/x:y")

    assert result.returncode == 2
    assert _calls(env) == []


def test_without_domain_it_refuses_to_start(env):
    values = {k: v for k, v in env["values"].items() if k != "DOMAIN"}
    result = subprocess.run(
        ["bash", str(SCRIPT), "good1"],
        env=values,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode != 0
    assert "DOMAIN" in result.stderr
    assert _calls(env) == []
