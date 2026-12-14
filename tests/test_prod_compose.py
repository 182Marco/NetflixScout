"""Production compose files (app stack and shared edge proxy) and the Caddyfile: the rules, checked on the files.

Offline. The docker-based checks render the files with a complete FAKE environment and need the docker CLI.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.prod.yml"
EDGE_COMPOSE = ROOT / "deploy" / "edge" / "docker-compose.edge.yml"
CADDYFILE = ROOT / "deploy" / "edge" / "Caddyfile"  # NetflixScout alone: the isolated test (default)
SHARED_CADDYFILE = ROOT / "deploy" / "edge" / "Caddyfile.shared"  # both projects: future layout
DOCKER = shutil.which("docker")
DIGEST_B = "ghcr.io/182marco/netflixscout-backend@sha256:" + "b" * 64
DIGEST_F = "ghcr.io/182marco/marco-m-netflix@sha256:" + "f" * 64


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _services() -> dict:
    return _load(COMPOSE)["services"]


def _edge_services() -> dict:
    return _load(EDGE_COMPOSE)["services"]


def test_every_service_runs_a_digest_or_a_pinned_third_party_image_and_nothing_is_built_on_the_vm():
    for name, service in {**_services(), **_edge_services()}.items():
        assert "build" not in service, f"{name} must not build on the VM"
        assert "image" in service, name
        assert "latest" not in service["image"], f"{name} must not follow latest"


def test_the_application_images_are_required_digests_from_deploy_env():
    services = _services()
    assert services["backend"]["image"].startswith("${BACKEND_IMAGE:?")
    assert services["frontend"]["image"].startswith("${FRONTEND_IMAGE:?")
    assert "TAG}" not in COMPOSE.read_text(encoding="utf-8")


def test_the_application_stack_publishes_no_port():
    for name, service in _services().items():
        assert not service.get("ports"), f"{name} must not publish a port: the edge proxy does"


def test_only_the_edge_proxy_publishes_ports_and_only_80_and_443():
    published = {name for name, svc in _edge_services().items() if svc.get("ports")}
    assert published == {"caddy"}
    assert sorted(_edge_services()["caddy"]["ports"]) == ["443:443", "80:80"]


def test_the_stack_reaches_the_proxy_only_through_the_edge_network_aliases():
    services = _services()
    assert services["backend"]["networks"]["edge"]["aliases"] == ["ns-backend"]
    assert services["frontend"]["networks"]["edge"]["aliases"] == ["ns-frontend"]
    assert "edge" not in services["qdrant"]["networks"]
    assert _load(COMPOSE)["networks"]["edge"] == {"external": True, "name": "edge"}


def test_qdrant_and_the_cinema_database_are_paths_on_the_data_volume_not_docker_volumes():
    services = _services()
    assert services["qdrant"]["volumes"] == ["/srv/data/netflixscout/qdrant_storage:/qdrant/storage"]
    assert services["backend"]["volumes"] == [
        "/srv/data/netflixscout/cinema/cinema.v4.candidate6.sqlite3:/app/cinema_db/data/cinema.v4.candidate6.sqlite3:ro",
        "/srv/data/netflixscout/cinema/cinema.v5.candidate7.sqlite3:/app/cinema_db/data/cinema.v5.candidate7.sqlite3:ro",
        "/srv/data/netflixscout/archive:/app/data/archive",
    ]
    environment = services["backend"]["environment"]
    # candidate 7: the flag and the experimental path, and NO CINEMA_DB_PATH (with the flag the app refuses a different file); both files stay read-only
    assert environment["CINEMA_DB_ORIGINAL_LANGUAGE"] == "1" and "CINEMA_DB_PATH" not in environment
    assert environment["CINEMA_DB_EXPERIMENTAL_PATH"] == "/app/cinema_db/data/cinema.v5.candidate7.sqlite3"
    assert all(v.endswith(":ro") for v in services["backend"]["volumes"] if "/cinema/" in v)
    assert services["backend"]["environment"]["WEB_API_ARCHIVE_PATH"] == "/app/data/archive/archive.sqlite3"
    assert "volumes" not in _load(COMPOSE), "no named volumes at all"


def test_the_caddy_certificates_are_on_the_data_volume_so_a_new_server_does_not_ask_again():
    volumes = _edge_services()["caddy"]["volumes"]
    assert "/srv/data/edge/caddy/data:/data" in volumes
    assert "/srv/data/edge/caddy/config:/config" in volumes


def test_the_backend_reads_its_secrets_from_the_system_disk_env_file_only():
    assert _services()["backend"]["env_file"] == ["/srv/netflixscout/.env"]
    assert "env_file" not in _services()["frontend"]


def test_every_service_has_a_memory_limit_and_rotated_logs():
    for name, service in {**_services(), **_edge_services()}.items():
        assert service.get("mem_limit"), f"{name} needs a mem_limit on the shared VM"
        assert service["logging"]["driver"] == "json-file", name
        assert service["logging"]["options"]["max-size"] and service["logging"]["options"]["max-file"], name


def test_the_app_and_edge_limits_fit_the_budget_of_section_32():
    def mib(value: str) -> int:
        return int(value[:-1]) * (1024 if value.endswith("g") else 1)

    app = sum(mib(s["mem_limit"]) for s in _services().values())
    edge = sum(mib(s["mem_limit"]) for s in _edge_services().values())
    assert app <= 3584, f"application caps add up to {app} MiB"
    assert edge <= 256, f"edge caps add up to {edge} MiB"


def test_no_scheduler_or_cron_service_in_any_stack():
    for name in {**_services(), **_edge_services()}:
        assert "cron" not in name and "schedul" not in name, name


def test_caddy_routes_api_without_prefix_to_the_backend_and_the_rest_to_the_frontend_by_env_host():
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "{$EDGE_NETFLIXSCOUT_HOST}" in text
    assert "EDGE_FOODSY" not in text and "foodsy-app" not in text, "the isolated Caddyfile must not know Foodsy"
    shared = SHARED_CADDYFILE.read_text(encoding="utf-8")
    assert "{$EDGE_NETFLIXSCOUT_HOST}" in shared and "{$EDGE_FOODSY_HOST}" in shared
    assert "handle_path /api/*" in text
    assert "reverse_proxy ns-backend:8000" in text
    assert "reverse_proxy ns-frontend:80" in text
    assert "flush_interval -1" in text, "SSE must not be buffered"


def test_no_domain_name_is_hard_coded_anywhere_in_the_edge_files():
    text = CADDYFILE.read_text(encoding="utf-8") + EDGE_COMPOSE.read_text(encoding="utf-8")
    assert ".it" not in text and ".com" not in text and ".org" not in text


def _render(path: Path, env: dict, tmp_path: Path | None = None) -> subprocess.CompletedProcess:
    """`docker compose config` of the real file. The only change is the env_file path of the backend (it lives on the
    VM, /srv/netflixscout/.env): in a temporary copy it points to a FAKE env file, so nothing is read from the machine."""
    target = path
    if tmp_path is not None and path == COMPOSE:
        fake_env = tmp_path / "fake.env"
        fake_env.write_text("FAKE_VALUE=1\n", encoding="utf-8")
        data = _load(path)
        data["services"]["backend"]["env_file"] = [str(fake_env)]
        target = tmp_path / "compose.rendered-copy.yml"
        target.write_text(yaml.safe_dump(data), encoding="utf-8")
    return subprocess.run(
        [DOCKER, "compose", "-f", str(target), "config", "-q"],
        env={**os.environ, **env}, capture_output=True, text=True, timeout=60,
    )


@pytest.mark.skipif(DOCKER is None, reason="docker CLI not available")
def test_the_app_stack_renders_with_a_complete_fake_environment(tmp_path):
    result = _render(COMPOSE, {"BACKEND_IMAGE": DIGEST_B, "FRONTEND_IMAGE": DIGEST_F}, tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(DOCKER is None, reason="docker CLI not available")
def test_the_app_stack_refuses_to_render_without_its_digests(tmp_path):
    result = _render(COMPOSE, {"FRONTEND_IMAGE": DIGEST_F}, tmp_path)
    assert result.returncode != 0
    assert "BACKEND_IMAGE" in result.stderr


@pytest.mark.skipif(DOCKER is None, reason="docker CLI not available")
def test_the_edge_renders_with_a_complete_fake_environment(tmp_path):
    result = _render(EDGE_COMPOSE, {"EDGE_NETFLIXSCOUT_HOST": "netflixscout.example.test"})
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(DOCKER is None, reason="docker CLI not available")
def test_the_edge_does_not_require_a_foodsy_host_name():
    result = _render(EDGE_COMPOSE, {"EDGE_NETFLIXSCOUT_HOST": "netflixscout.example.test"})
    assert result.returncode == 0 and "EDGE_FOODSY_HOST" not in result.stderr, result.stderr


@pytest.mark.skipif(DOCKER is None, reason="docker CLI not available")
def test_the_edge_refuses_to_render_without_its_host_names():
    result = _render(EDGE_COMPOSE, {"EDGE_FOODSY_HOST": "foodsy.example.test"})
    assert result.returncode != 0
    assert "EDGE_NETFLIXSCOUT_HOST" in result.stderr


def _caddy_image_present() -> bool:
    if DOCKER is None:
        return False
    result = subprocess.run([DOCKER, "image", "inspect", "caddy:2-alpine"], capture_output=True, text=True, timeout=30)
    return result.returncode == 0


@pytest.mark.skipif(not _caddy_image_present(), reason="caddy:2-alpine not present locally (never pulled by the tests)")
def test_the_caddyfile_is_valid_for_caddy_with_fake_host_names():
    result = subprocess.run(
        [DOCKER, "run", "--rm",
         "-e", "EDGE_NETFLIXSCOUT_HOST=netflixscout.example.test",
         "-v", f"{CADDYFILE}:/etc/caddy/Caddyfile:ro",
         "caddy:2-alpine", "caddy", "validate", "--config", "/etc/caddy/Caddyfile"],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-500:]
    assert "Valid configuration" in result.stdout + result.stderr


@pytest.mark.skipif(not _caddy_image_present(), reason="caddy:2-alpine not present locally (never pulled by the tests)")
def test_the_shared_caddyfile_is_valid_with_both_host_names():
    result = subprocess.run(
        [DOCKER, "run", "--rm",
         "-e", "EDGE_NETFLIXSCOUT_HOST=netflixscout.example.test",
         "-e", "EDGE_FOODSY_HOST=foodsy.example.test",
         "-v", f"{SHARED_CADDYFILE}:/etc/caddy/Caddyfile:ro",
         "caddy:2-alpine", "caddy", "validate", "--config", "/etc/caddy/Caddyfile"],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-500:]
    assert "Valid configuration" in result.stdout + result.stderr
