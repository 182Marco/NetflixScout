"""Release preparation of NetflixScout (offline): the approval gate, the build context, the key rotation and the
backend-only recreation. The shell scripts run against a temporary root and a stub `docker`; no secret is used."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "cd-release.yml"
ROTATE = ROOT / "scripts" / "rotate_openai_key.sh"
RECREATE = ROOT / "scripts" / "recreate_backend.sh"
FAKE_KEY = "sk-proj-TESTONLY0123456789abcdefGHIJ"


# ---------- approval gate and build context (static) ----------

def test_the_release_job_waits_for_the_production_environment():
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["release"]
    assert job["environment"] == "production"


def test_the_release_is_still_off_by_default():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "vars.CD_ENABLED == 'true'" in text


def test_the_image_context_keeps_internal_planning_and_agent_files_out():
    ignore = set(line.strip() for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines())
    for entry in (".claude/", ".github/", "AGENTS.md", ".env", ".env.*"):
        assert entry in ignore, entry


# ---------- key rotation ----------

def _env_file(root: Path, body: str) -> Path:
    path = root / ".env"
    path.write_text(body, encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _rotate(root: Path, stdin: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "NETFLIXSCOUT_ROOT": str(root)}
    return subprocess.run(["bash", str(ROTATE)], input=stdin, text=True, capture_output=True, env=env, timeout=30)


def test_the_key_is_replaced_without_being_printed_and_the_file_stays_private(tmp_path):
    env = _env_file(tmp_path, "TMDB=x\nOPENAI_API_KEY=sk-placeholder\nOTHER=y\n")
    result = _rotate(tmp_path, FAKE_KEY + "\n")
    assert result.returncode == 0, result.stderr
    assert FAKE_KEY not in result.stdout and FAKE_KEY not in result.stderr
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines == ["TMDB=x", f"OPENAI_API_KEY={FAKE_KEY}", "OTHER=y"]
    assert stat.S_IMODE(os.stat(env).st_mode) == 0o600


def test_the_previous_file_is_kept_as_a_private_backup(tmp_path):
    _env_file(tmp_path, "OPENAI_API_KEY=sk-old-placeholder-0000000000\n")
    assert _rotate(tmp_path, FAKE_KEY + "\n").returncode == 0
    backups = list(tmp_path.glob(".env.bak-*"))
    assert len(backups) == 1
    assert "sk-old-placeholder" in backups[0].read_text(encoding="utf-8")
    assert stat.S_IMODE(os.stat(backups[0]).st_mode) == 0o600


def test_a_missing_line_is_appended(tmp_path):
    env = _env_file(tmp_path, "TMDB=x\n")
    assert _rotate(tmp_path, FAKE_KEY + "\n").returncode == 0
    assert env.read_text(encoding="utf-8").splitlines()[-1] == f"OPENAI_API_KEY={FAKE_KEY}"


def test_a_value_that_is_not_a_key_changes_nothing(tmp_path):
    body = "OPENAI_API_KEY=sk-placeholder\n"
    env = _env_file(tmp_path, body)
    result = _rotate(tmp_path, "not a key with spaces\n")
    assert result.returncode != 0
    assert env.read_text(encoding="utf-8") == body
    assert "not a key" not in result.stdout + result.stderr
    assert list(tmp_path.glob(".env.bak-*")) == []


def test_a_missing_env_file_is_refused(tmp_path):
    result = _rotate(tmp_path, FAKE_KEY + "\n")
    assert result.returncode != 0
    assert not (tmp_path / ".env").exists()


# ---------- backend-only recreation ----------

def _stub_docker(bin_dir: Path, log: Path, health: str = "healthy") -> None:
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f"echo \"$@\" >> '{log}'\n"
        "if [ \"$1\" = inspect ]; then echo " + health + "; fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(stub, 0o755)


def _recreate_env(root: Path, bin_dir: Path, extra: dict | None = None) -> dict:
    (root / "app").mkdir(exist_ok=True)
    (root / "app" / "docker-compose.prod.yml").write_text("name: netflixscout\n", encoding="utf-8")
    env = {**os.environ, "NETFLIXSCOUT_ROOT": str(root), "PATH": f"{bin_dir}:{os.environ['PATH']}",
           "HEALTH_ATTEMPTS": "2"}
    env.pop("BACKEND_IMAGE", None)
    env.update(extra or {})
    return env


def _recreate(root: Path, bin_dir: Path, extra: dict | None = None) -> subprocess.CompletedProcess:
    env = _recreate_env(root, bin_dir, extra)
    return subprocess.run(["bash", str(RECREATE)], text=True, capture_output=True, env=env, timeout=60)


def test_only_the_backend_is_recreated_and_qdrant_is_not_named(tmp_path):
    log = tmp_path / "docker.log"
    _stub_docker(tmp_path / "bin", log)
    result = _recreate(tmp_path, tmp_path / "bin", {"BACKEND_IMAGE": "netflixscout-backend:test"})
    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8")
    assert "up -d --no-deps --force-recreate backend" in calls
    assert "qdrant" not in calls
    assert " down" not in calls and "volume" not in calls and "rm " not in calls
    assert "netflixscout-backend:test" not in result.stdout + result.stderr


def test_it_takes_no_arguments(tmp_path):
    log = tmp_path / "docker.log"
    _stub_docker(tmp_path / "bin", log)
    env = _recreate_env(tmp_path, tmp_path / "bin", {"BACKEND_IMAGE": "netflixscout-backend:test"})
    result = subprocess.run(["bash", str(RECREATE), "qdrant"], text=True, capture_output=True, env=env, timeout=30)
    assert result.returncode != 0
    assert not log.exists()


def test_without_an_image_it_refuses_to_start(tmp_path):
    log = tmp_path / "docker.log"
    _stub_docker(tmp_path / "bin", log)
    env = _recreate_env(tmp_path, tmp_path / "bin")
    result = subprocess.run(["bash", str(RECREATE)], text=True, capture_output=True, env=env, timeout=30)
    assert result.returncode != 0
    assert not log.exists()


def test_an_unhealthy_backend_is_reported_as_a_failure(tmp_path):
    _stub_docker(tmp_path / "bin", tmp_path / "docker.log", health="unhealthy")
    result = _recreate(tmp_path, tmp_path / "bin", {"BACKEND_IMAGE": "netflixscout-backend:test"})
    assert result.returncode != 0
    assert "not healthy" in result.stderr
