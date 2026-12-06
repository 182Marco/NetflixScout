"""The CD workflow and the pull path, checked on the files (offline). The workflow must never reach the VM."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "cd-release.yml"


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _steps() -> list[dict]:
    doc = yaml.safe_load(_text())
    return doc["jobs"]["release"]["steps"]


def test_the_workflow_never_connects_to_the_vm():
    text = _text()
    for forbidden in ("ssh ", "scp ", "DEPLOY_SSH_KEY", "DEPLOY_KNOWN_HOSTS", "DEPLOY_HOST", "DEPLOY_USER", "ssh-keyscan"):
        assert forbidden not in text, forbidden


def test_the_only_job_has_packages_write_and_no_other_secret():
    doc = yaml.safe_load(_text())
    job = doc["jobs"]["release"]
    assert job["permissions"]["packages"] == "write"
    import re
    used = re.findall(r"\$\{\{\s*secrets\.([A-Z_]+)\s*\}\}", _text())
    assert used and set(used) == {"GITHUB_TOKEN"}, used


def test_it_is_gated_by_cd_enabled_and_runs_only_after_green_tests_on_main():
    doc = yaml.safe_load(_text())
    assert "vars.CD_ENABLED == 'true'" in doc["jobs"]["release"]["if"]
    assert doc[True]["workflow_run"]["workflows"] == ["ci-tests"]
    assert doc[True]["workflow_run"]["branches"] == ["main"]


def test_images_are_pushed_and_the_manifest_uses_their_reported_digests():
    text = _text()
    assert "steps.backend.outputs.digest" in text
    assert "steps.frontend.outputs.digest" in text
    assert "ghcr.io/182marco/netflixscout-backend@$BACKEND_DIGEST" in text


def test_the_manifest_is_validated_before_the_release_image_is_pushed():
    steps = _steps()
    names = [s.get("name", "") for s in steps]
    validate_at = next(i for i, s in enumerate(steps) if "validate release/release.json" in s.get("run", ""))
    release_push = next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("docker/build-push-action") and "deploy/release/Dockerfile" in str(s.get("with", {})))
    assert validate_at < release_push, names


def test_the_release_image_is_tagged_prod_and_by_commit_and_built_from_scratch():
    step = next(s for s in _steps() if "deploy/release/Dockerfile" in str(s.get("with", {})))
    tags = step["with"]["tags"]
    assert "ghcr.io/182marco/netflixscout-release:prod" in tags
    assert "netflixscout-release:${{ steps.meta.outputs.tag }}" in tags
    dockerfile = (ROOT / "deploy" / "release" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM scratch" in dockerfile


def test_the_release_refuses_to_build_without_a_valid_domain():
    steps = _steps()
    check = next(i for i, s in enumerate(steps) if s.get("name") == "Check DOMAIN")
    build = next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("docker/build-push-action"))
    assert check < build
    step = steps[check]
    assert step["env"]["DOMAIN"] == "${{ vars.DOMAIN }}"
    assert "exit 1" in step["run"]
    # the same host-name shape the frontend build argument needs: a missing value must not produce https:///api
    import re
    pattern = re.search(r"=~ (\^\S+\$)", step["run"]).group(1)
    regex = re.compile(pattern)
    assert regex.match("netflixscout.example.org")
    assert regex.match("ns-1.example.org")
    assert not regex.match("")
    assert not regex.match("example")
    assert not regex.match("https://example.org")
    assert not regex.match("example.org/api")


def test_the_bundle_contains_the_compose_file_and_the_deploy_script_only():
    text = _text()
    assert "cp docker-compose.prod.yml release/" in text
    assert "cp scripts/deploy_remote.sh release/scripts/" in text
    assert "cp deploy/" not in text and "cp .env" not in text


def test_the_docker_context_keeps_the_release_folder_and_the_images_are_amd64():
    text = _text()
    assert text.count("platforms: linux/amd64") == 3
    assert "arm" not in text.lower().replace("ARM VM", "")
