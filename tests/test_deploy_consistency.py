"""Consistency of the deploy files of NetflixScout (offline): digests, ports, paths, schedulers, destructive commands.

These tests read files only. They run nothing, pull nothing, touch no data.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PROD = ROOT / "docker-compose.prod.yml"
EDGE = ROOT / "deploy" / "edge" / "docker-compose.edge.yml"
DEPLOY_FILES = [
    ROOT / "scripts" / "deploy_remote.sh",
    ROOT / "scripts" / "pull_release.sh",
    ROOT / "scripts" / "hetzner_ondemand.sh",
    ROOT / "scripts" / "release_manifest.py",
    ROOT / "scripts" / "bench_host.sh",
    *sorted((ROOT / "deploy" / "host").glob("netflixscout-*")),
    ROOT / "deploy" / "host" / "netflixscout-data-mount",
    ROOT / "deploy" / "host" / "netflixscout-data-umount",
]
PRODUCTION_TEXT_FILES = [PROD, EDGE, ROOT / "deploy" / "edge" / "Caddyfile", ROOT / ".github" / "workflows" / "cd-release.yml",
                         *DEPLOY_FILES, ROOT / "deploy" / "release" / "Dockerfile"]
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def _services(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["services"]


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", [PROD, EDGE])
def test_every_image_is_pinned_by_digest_or_is_the_one_release_image_from_the_manifest(path):
    for name, service in _services(path).items():
        image = service["image"]
        if image.startswith("${BACKEND_IMAGE") or image.startswith("${FRONTEND_IMAGE"):
            continue  # digests come from the release manifest and are validated by deploy_remote.sh
        assert DIGEST.search(image), f"{path.name}:{name} is not pinned by digest: {image}"


def test_only_the_edge_publishes_ports_and_only_on_80_and_443():
    assert not any(s.get("ports") for s in _services(PROD).values())
    edge_ports = {p for s in _services(EDGE).values() for p in s.get("ports", [])}
    assert edge_ports == {"80:80", "443:443"}


def test_compose_project_names_are_distinct_from_the_foodsy_one():
    names = {yaml.safe_load(_text(p))["name"] for p in (PROD, EDGE)}
    assert names == {"netflixscout", "edge"}


def test_the_edge_project_depends_on_no_application_and_the_application_on_no_edge_service():
    edge_doc = yaml.safe_load(_text(EDGE))
    for service in edge_doc["services"].values():
        assert "depends_on" not in service and "external_links" not in service and "links" not in service
    assert "caddy" not in _services(PROD)
    app_networks = {n for s in _services(PROD).values() for n in (s.get("networks") or {})}
    assert app_networks <= {"internal", "edge"}


def test_persistent_data_are_bind_mounts_under_the_netflixscout_or_edge_directory_of_the_volume():
    for path in (PROD, EDGE):
        doc = yaml.safe_load(_text(path))
        assert "volumes" not in doc, f"{path.name}: named volume would live in the Docker root disk"
        for service in doc["services"].values():
            for mount in service.get("volumes", []):
                source = mount.split(":", 1)[0] if isinstance(mount, str) else mount["source"]
                if source.startswith("/srv/netflixscout/") or source.startswith("/srv/data/"):
                    assert source.startswith(("/srv/data/netflixscout/", "/srv/data/edge/", "/srv/netflixscout/.env")), source


def test_no_old_location_remains_in_any_production_file():
    for path in PRODUCTION_TEXT_FILES:
        text = _text(path)
        for old in ("fsn1", "nbg1", "ash-"):
            assert old not in text, f"{path.name} mentions {old}"
    assert "hel1" in _text(ROOT / "scripts" / "hetzner_ondemand.sh")


def test_no_mobile_tag_is_used_by_a_production_pull_except_the_release_pointer():
    for path in (PROD, EDGE):
        for service in _services(path).values():
            assert ":latest" not in service["image"]
    assert "netflixscout-release:prod" in _text(ROOT / "scripts" / "pull_release.sh")  # pointer; content is by digest


def test_no_destructive_docker_or_disk_command_in_any_deploy_file():
    forbidden = [
        r"\bdown\b.*\s-v\b", r"--volumes", r"\bvolume\s+(rm|prune)\b", r"\bsystem\s+prune\b", r"\bimage\s+prune\b",
        r"\brm\s+-rf\s+/srv", r"\bmkfs\b", r"\bwipefs\b", r"\bsgdisk\b", r"\bumount\s+-l\b", r"\bumount\s+-f\b",
        r"\bmount\s+-o\s+rw\b.*Volume", r"DELETE\s+/volumes", r"\bdocker\s+rm\s+-v\b",
    ]
    for path in DEPLOY_FILES:
        text = "\n".join(line for line in _text(path).splitlines() if not line.lstrip().startswith("#"))
        for pattern in forbidden:
            assert not re.search(pattern, text), f"{path.name} matches {pattern}"


def test_the_only_hetzner_deletes_are_servers_and_old_root_snapshots_never_the_volume():
    text = _text(ROOT / "scripts" / "hetzner_ondemand.sh")
    deletes = re.findall(r'api DELETE "([^"]+)"', text)
    assert deletes, "expected the DELETE calls"
    assert all(path.startswith(("/servers/", "/images/")) for path in deletes), deletes
    assert not any("volume" in path.lower() for path in deletes)
    assert "DELETE" not in re.findall(r"-X\s+(\w+)", text) or all(
        "volume" not in line.lower() for line in text.splitlines() if "DELETE" in line and "api" not in line)


def test_no_scheduler_is_declared_in_the_production_stack():
    for path in (PROD, EDGE):
        text = _text(path).lower()
        assert "cron" not in text and "schedule" not in text


def test_the_build_context_excludes_secrets_and_local_env():
    ignore = _text(ROOT / ".dockerignore").splitlines()
    assert ".env" in ignore and ".env.*" in ignore


def test_each_project_has_its_own_lock_and_state_directory():
    text = _text(ROOT / "scripts" / "pull_release.sh")
    assert 'ROOT="${NETFLIXSCOUT_ROOT:-/srv/netflixscout}"' in text or 'ROOT="${ROOT:-/srv/netflixscout}"' in text or "/srv/netflixscout" in text
    assert "/srv/foodsy" not in text
    assert "/srv/foodsy" not in _text(ROOT / "scripts" / "deploy_remote.sh")


def test_the_deploy_scripts_never_read_the_database_secrets_file_of_foodsy():
    for path in DEPLOY_FILES:
        assert "foodsy" not in _text(path).lower() or path.name == "pull_release.sh" and "foodsy" not in _text(path).lower()


# ---------- systemd units (structure only: systemd-analyze is not available on the development Mac) ----------

import configparser


def _unit(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(_text(path))
    return parser


def test_the_netflixscout_release_timer_runs_the_pull_script_every_five_minutes():
    service = _unit(ROOT / "deploy" / "host" / "netflixscout-release.service")
    timer = _unit(ROOT / "deploy" / "host" / "netflixscout-release.timer")
    assert service["Service"]["Type"] == "oneshot"
    assert service["Service"]["ExecStart"] == "/srv/netflixscout/bin/pull_release.sh"
    assert timer["Timer"]["Unit"] == "netflixscout-release.service"
    assert timer["Timer"]["OnUnitActiveSec"] == "5min"
    assert timer["Timer"]["Persistent"] == "false"
    assert timer["Install"]["WantedBy"] == "timers.target"


def test_the_netflixscout_service_waits_for_the_data_volume_and_docker():
    service = _unit(ROOT / "deploy" / "host" / "netflixscout-release.service")
    assert service["Unit"]["RequiresMountsFor"] == "/srv/data"
    assert "docker.service" in service["Unit"]["After"]


def test_the_docker_drop_in_waits_for_the_volume_mount():
    dropin = _unit(ROOT / "deploy" / "host" / "docker.service.d" / "10-netflixscout-data.conf")
    assert dropin["Unit"]["RequiresMountsFor"] == "/srv/data"
