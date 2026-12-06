"""Pull-based release (scripts/pull_release.sh, scripts/release_manifest.py, deploy/release/Dockerfile): offline.

Docker is a stub: it serves a bundle from a temporary directory and records every call. The validator is the real
release_manifest.py; the deploy script inside the bundle is a stub that records its arguments and can fail on purpose.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PULL = ROOT / "scripts" / "pull_release.sh"
VALIDATOR_SRC = ROOT / "scripts" / "release_manifest.py"
DOCKERFILE = ROOT / "deploy" / "release" / "Dockerfile"

COMMIT = "a" * 40
BACKEND = "ghcr.io/182marco/netflixscout-backend@sha256:" + "b" * 64
FRONTEND = "ghcr.io/182marco/marco-m-netflix@sha256:" + "c" * 64
BACKEND2 = "ghcr.io/182marco/netflixscout-backend@sha256:" + "d" * 64
FRONTEND2 = "ghcr.io/182marco/marco-m-netflix@sha256:" + "e" * 64

DOCKER_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$1" in
  pull) [[ -n "${STUB_PULL_FAIL:-}" ]] && exit 1; exit 0 ;;
  create) echo "cid-$$"; exit 0 ;;
  cp)
    # docker cp CID:/bundle/. DEST
    dest="${@: -1}"; mkdir -p "$dest"; cp -R "$STUB_BUNDLE/." "$dest/"; exit 0 ;;
  rm) exit 0 ;;
esac
exit 0
"""

DEPLOY_STUB = r"""#!/usr/bin/env bash
echo "DEPLOY $*" >> "$STUB_LOG"
exit "${STUB_DEPLOY_RC:-0}"
"""


def _load_manifest_module():
    spec = importlib.util.spec_from_file_location("release_manifest", VALIDATOR_SRC)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses need the module registered while it executes
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def world(tmp_path: Path):
    root = tmp_path / "srv"
    (root / "bin").mkdir(parents=True)
    shutil.copy(VALIDATOR_SRC, root / "bin" / "release_manifest.py")
    bundle = tmp_path / "bundle"
    (bundle / "scripts").mkdir(parents=True)
    (bundle / "docker-compose.prod.yml").write_text("services: {}\n", encoding="utf-8")
    (bundle / "scripts" / "deploy_remote.sh").write_text(DEPLOY_STUB, encoding="utf-8")
    manifest = _load_manifest_module().create(COMMIT, BACKEND, FRONTEND, "2026-12-06T10:00:00Z")
    (bundle / "release.json").write_text(json.dumps(manifest), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(DOCKER_STUB, encoding="utf-8")
    stub.chmod(0o755)
    # flock (util-linux) is on the Ubuntu VM, not on macOS where the tests run: the lock is not what is tested here
    flock = bin_dir / "flock"
    flock.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    flock.chmod(0o755)
    log = tmp_path / "calls.log"
    values = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "NETFLIXSCOUT_ROOT": str(root),
        "STUB_LOG": str(log),
        "STUB_BUNDLE": str(bundle),
        "DOMAIN": "example.test",
    }
    return {"root": root, "bundle": bundle, "values": values, "log": log}


def _run(world, **extra):
    return subprocess.run(["bash", str(PULL)], env={**world["values"], **extra}, capture_output=True, text=True, timeout=60)


def _calls(world) -> list[str]:
    return world["log"].read_text(encoding="utf-8").splitlines() if world["log"].exists() else []


def _deploys(world) -> list[str]:
    return [c for c in _calls(world) if c.startswith("DEPLOY ")]


def _set_current(world, backend, frontend):
    (world["root"] / "state").mkdir(exist_ok=True)
    (world["root"] / "state" / "current.env").write_text(
        f"TAG=old\nBACKEND_IMAGE={backend}\nFRONTEND_IMAGE={frontend}\n", encoding="utf-8")


def test_a_new_release_installs_the_deploy_files_and_deploys_its_digests(world):
    result = _run(world)

    assert result.returncode == 0, result.stderr
    assert (world["root"] / "app" / "docker-compose.prod.yml").exists()
    assert (world["root"] / "app" / "scripts" / "deploy_remote.sh").exists()
    assert _deploys(world) == [f"DEPLOY --digests {BACKEND} {FRONTEND} sha-{'a' * 12}"]


def test_a_release_that_is_already_running_does_nothing(world):
    _set_current(world, BACKEND, FRONTEND)

    result = _run(world)

    assert result.returncode == 0
    assert "up to date" in result.stdout
    assert _deploys(world) == []


def test_a_newer_release_is_deployed_over_the_running_one(world):
    _set_current(world, BACKEND, FRONTEND)
    manifest = _load_manifest_module().create("b" * 40, BACKEND2, FRONTEND2, "2026-12-07T10:00:00Z")
    (world["bundle"] / "release.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = _run(world)

    assert result.returncode == 0, result.stderr
    assert _deploys(world) == [f"DEPLOY --digests {BACKEND2} {FRONTEND2} sha-{'b' * 12}"]


def test_a_failed_release_is_not_retried_by_every_timer_tick(world):
    first = _run(world, STUB_DEPLOY_RC="1")
    assert first.returncode == 1
    assert "did not become healthy" in first.stderr
    assert (world["root"] / "state" / "failed.env").exists()

    second = _run(world, STUB_DEPLOY_RC="1")

    assert second.returncode == 0
    assert "already failed" in second.stdout
    assert len(_deploys(world)) == 1


def test_a_failed_release_is_forgotten_when_a_new_one_arrives(world):
    _run(world, STUB_DEPLOY_RC="1")
    manifest = _load_manifest_module().create("c" * 40, BACKEND2, FRONTEND2, "2026-12-07T10:00:00Z")
    (world["bundle"] / "release.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = _run(world)

    assert result.returncode == 0, result.stderr
    assert not (world["root"] / "state" / "failed.env").exists()
    assert len(_deploys(world)) == 2


def test_a_manifest_with_a_tag_instead_of_a_digest_is_rejected_before_anything_changes(world):
    manifest = json.loads((world["bundle"] / "release.json").read_text(encoding="utf-8"))
    manifest["images"]["backend"] = "ghcr.io/182marco/netflixscout-backend:latest"
    (world["bundle"] / "release.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = _run(world)

    assert result.returncode == 1
    assert "rejected" in result.stderr
    assert not (world["root"] / "app").exists()
    assert _deploys(world) == []


def test_a_manifest_of_another_project_is_rejected(world):
    manifest = json.loads((world["bundle"] / "release.json").read_text(encoding="utf-8"))
    manifest["project"] = "foodsy"
    (world["bundle"] / "release.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = _run(world)

    assert result.returncode == 1
    assert _deploys(world) == []


def test_a_failed_pull_changes_nothing(world):
    result = _run(world, STUB_PULL_FAIL="1")

    assert result.returncode == 1
    assert "cannot pull" in result.stderr
    assert not (world["root"] / "app").exists()
    assert _deploys(world) == []


def test_the_release_is_read_through_a_container_that_is_removed_again(world):
    _run(world)

    calls = _calls(world)
    created = [c for c in calls if c.startswith("create ")]
    removed = [c for c in calls if c.startswith("rm ")]
    assert len(created) == 1 and len(removed) == 1
    assert removed[0].split()[-1].startswith("cid-")


def test_no_command_of_the_pull_path_removes_data_or_pulls_by_tag(world):
    _run(world)
    _run(world, STUB_DEPLOY_RC="1")

    for call in _calls(world):
        words = call.split()
        assert words[:1] != ["compose"] and "down" not in words, call
        assert "volume" not in words and "prune" not in words, call
        assert not (words[:1] == ["rm"] and "-v" in words), call
        if words[:1] == ["pull"]:
            assert "@sha256:" in call or call == f"pull ghcr.io/182marco/netflixscout-release:prod", call


def test_the_dockerfile_is_a_scratch_image_with_only_the_bundle():
    text = DOCKERFILE.read_text(encoding="utf-8")
    lines = [l for l in text.splitlines() if l and not l.startswith("#")]
    assert lines == ["FROM scratch", "COPY release/ /bundle/"]


def test_the_validator_is_the_one_on_the_vm_not_the_bundle_copy(world):
    # the bundle carries no validator at all: the check must use $ROOT/bin/release_manifest.py
    assert not (world["bundle"] / "scripts" / "release_manifest.py").exists()
    assert _run(world).returncode == 0
    (world["root"] / "bin" / "release_manifest.py").unlink()

    result = _run(world)

    assert result.returncode != 0
