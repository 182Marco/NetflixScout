"""scripts/deploy_remote.sh: deploy by digest, healthcheck and rollback, with fake docker and curl (offline, no network)."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deploy_remote.sh"

# fake docker: records every call. `docker image inspect REF` prints a digest derived from REF, like RepoDigests does;
# STUB_NO_DIGEST makes it print nothing (a tag Docker cannot pin). Nothing else in the script touches Docker.
DOCKER_STUB = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
if [[ "$1" == image && "$2" == inspect ]]; then
  [[ -n "${STUB_NO_DIGEST:-}" ]] && exit 0
  ref="${@: -1}"
  digest="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "$ref")"
  if [[ "$ref" == *@sha256:* ]]; then echo "$ref"; else printf '%s@sha256:%s\\n' "${ref%%:*}" "$digest"; fi
fi
exit 0
"""

# fake curl: the new tag (STUB_BAD_TAG) never answers; every other tag answers 200
CURL_STUB = """#!/usr/bin/env bash
if grep -q "BACKEND_TAG=${STUB_BAD_TAG:-__none__}\\$" "$NETFLIXSCOUT_ROOT/deploy.env" 2>/dev/null; then
  exit 22
fi
exit 0
"""

DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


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


def _current(env) -> dict[str, str]:
    text = (env["root"] / "state" / "current.env").read_text(encoding="utf-8")
    return dict(line.split("=", 1) for line in text.splitlines())


def _deploy_env(env) -> dict[str, str]:
    text = (env["root"] / "deploy.env").read_text(encoding="utf-8")
    return dict(line.split("=", 1) for line in text.splitlines())


def _compose_up_count(env) -> int:
    return sum(1 for c in _calls(env) if c.startswith("compose ") and " up -d" in c)


def test_first_deploy_that_is_healthy_is_recorded_by_digest(env):
    result = _run(env, "good1")

    assert result.returncode == 0, result.stderr
    deploy = _deploy_env(env)
    assert DIGEST.search(deploy["BACKEND_IMAGE"]), deploy
    assert DIGEST.search(deploy["FRONTEND_IMAGE"]), deploy
    assert deploy["BACKEND_IMAGE"].startswith("ghcr.io/182marco/netflixscout-backend@sha256:")
    assert deploy["FRONTEND_IMAGE"].startswith("ghcr.io/182marco/marco-m-netflix@sha256:")
    current = _current(env)
    assert current["TAG"] == "good1"
    assert current["BACKEND_IMAGE"] == deploy["BACKEND_IMAGE"]


def test_the_stack_runs_the_digests_and_compose_never_pulls_by_tag(env):
    _run(env, "good1")

    calls = _calls(env)
    assert not any(c.startswith("compose ") and " pull" in c for c in calls)
    assert _compose_up_count(env) == 1


def test_a_tag_without_a_digest_is_refused_before_the_stack_is_touched(env):
    result = _run(env, "good1", STUB_NO_DIGEST="1")

    assert result.returncode == 1
    assert "refusing to deploy" in result.stderr
    assert _compose_up_count(env) == 0
    assert not (env["root"] / "state" / "current.env").exists()


def test_a_new_tag_that_does_not_answer_rolls_back_to_the_last_healthy_digests(env):
    assert _run(env, "good1").returncode == 0
    good = _current(env)

    result = _run(env, "bad2", STUB_BAD_TAG="bad2")

    assert result.returncode == 1
    assert "rolling back to good1 by digest" in result.stderr
    assert _current(env) == good, "the record must still point to the last healthy deploy"
    deploy = _deploy_env(env)
    assert deploy["BACKEND_IMAGE"] == good["BACKEND_IMAGE"]
    assert deploy["FRONTEND_IMAGE"] == good["FRONTEND_IMAGE"]


def test_rollback_does_not_pull_anything(env):
    _run(env, "good1")
    before = len(_calls(env))

    _run(env, "bad2", STUB_BAD_TAG="bad2")

    new_calls = _calls(env)[before:]
    # only the new tag is pulled and inspected (the failed attempt); the rollback itself is a plain `compose up`
    assert all("good1" not in c for c in new_calls), new_calls
    ups = [i for i, c in enumerate(new_calls) if c.startswith("compose ") and " up -d" in c]
    assert len(ups) == 2, new_calls  # the failed attempt and the rollback
    rollback = new_calls[ups[1] - 1 :]
    assert rollback[0].startswith("compose "), rollback
    assert not any(c.startswith(("pull", "image")) for c in rollback), rollback


def test_a_failing_first_deploy_has_nothing_to_roll_back_to(env):
    result = _run(env, "bad1", STUB_BAD_TAG="bad1")

    assert result.returncode == 1
    assert "no earlier healthy deploy" in result.stderr
    assert not (env["root"] / "state" / "current.env").exists()


def test_the_script_never_stops_the_stack_or_removes_volumes_or_images(env):
    assert _run(env, "good1").returncode == 0
    assert _run(env, "bad2", STUB_BAD_TAG="bad2").returncode == 1

    for call in _calls(env):
        words = call.split()
        assert "down" not in words, call
        assert "-v" not in words and "--volumes" not in words, call
        assert "rm" not in words, call
        assert "prune" not in words, call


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


DIGEST_B = "ghcr.io/182marco/netflixscout-backend@sha256:" + "b" * 64
DIGEST_F = "ghcr.io/182marco/marco-m-netflix@sha256:" + "f" * 64
DIGEST_B2 = "ghcr.io/182marco/netflixscout-backend@sha256:" + "c" * 64
DIGEST_F2 = "ghcr.io/182marco/marco-m-netflix@sha256:" + "d" * 64


def _digests(env, backend, frontend, label):
    return _run(env, "--digests", backend, frontend, label)


def test_digest_mode_runs_exactly_the_digests_it_was_given(env):
    result = _digests(env, DIGEST_B, DIGEST_F, "sha-abc123")

    assert result.returncode == 0, result.stderr
    deploy = _deploy_env(env)
    assert deploy["BACKEND_IMAGE"] == DIGEST_B
    assert deploy["FRONTEND_IMAGE"] == DIGEST_F
    assert _current(env)["BACKEND_IMAGE"] == DIGEST_B
    calls = _calls(env)
    assert f"pull {DIGEST_B}" in calls and f"pull {DIGEST_F}" in calls


@pytest.mark.parametrize(
    "backend,frontend",
    [
        ("ghcr.io/182marco/netflixscout-backend:latest", DIGEST_F),  # a tag
        (DIGEST_B, "ghcr.io/182marco/marco-m-netflix:sha-abc"),      # a tag for the frontend
        ("docker.io/x/y@sha256:" + "a" * 64, DIGEST_F),              # another registry
        ("ghcr.io/182marco/netflixscout-backend@sha256:abc", DIGEST_F),  # truncated digest
    ],
)
def test_digest_mode_refuses_anything_that_is_not_a_ghcr_digest(env, backend, frontend):
    result = _digests(env, backend, frontend, "sha-abc")

    assert result.returncode == 2
    assert _calls(env) == []


def test_digest_mode_rollback_restores_the_previous_digests_without_pulling(env):
    assert _digests(env, DIGEST_B, DIGEST_F, "good1").returncode == 0
    before = len(_calls(env))

    result = _run(env, "--digests", DIGEST_B2, DIGEST_F2, "bad2", STUB_BAD_TAG="bad2")

    assert result.returncode == 1
    deploy = _deploy_env(env)
    assert deploy["BACKEND_IMAGE"] == DIGEST_B and deploy["FRONTEND_IMAGE"] == DIGEST_F
    rollback_calls = _calls(env)[before:]
    assert not any(c.startswith("pull") for c in rollback_calls[rollback_calls.index(
        next(c for c in rollback_calls if c.startswith("compose ") and " up -d" in c)) + 1:])

