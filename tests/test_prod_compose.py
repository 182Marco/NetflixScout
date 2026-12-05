"""docker-compose.prod.yml and deploy/Caddyfile: the production rules, checked on the files (offline, no Docker)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.prod.yml"
CADDYFILE = ROOT / "deploy" / "Caddyfile"


def _services() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]


def test_every_service_runs_a_pinned_image_and_nothing_is_built_on_the_server():
    for name, service in _services().items():
        assert "build" not in service, f"{name} must not build on the VM"
        assert "image" in service, f"{name} needs an image"
        assert ":" in service["image"], f"{name} image must carry a tag"
        assert "latest" not in service["image"], f"{name} must not follow latest"


def test_only_caddy_publishes_ports():
    published = {name for name, svc in _services().items() if svc.get("ports")}
    assert published == {"caddy"}
    assert sorted(_services()["caddy"]["ports"]) == ["443:443", "80:80"]


def test_qdrant_and_the_cinema_database_are_host_paths_not_docker_volumes():
    services = _services()
    qdrant_volumes = services["qdrant"]["volumes"]
    assert qdrant_volumes == ["/srv/netflixscout/qdrant_storage:/qdrant/storage"]
    backend_volumes = services["backend"]["volumes"]
    assert backend_volumes == [
        "/srv/netflixscout/data/cinema.v4.candidate6.sqlite3:/app/cinema_db/data/cinema.v4.candidate6.sqlite3:ro"
    ]
    # the only named volumes are Caddy's own (certificates), never the data
    named = set(yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["volumes"])
    assert named == {"caddy_data", "caddy_config"}


def test_the_backend_reads_its_secrets_from_the_host_env_file_only():
    backend = _services()["backend"]
    assert backend["env_file"] == ["/srv/netflixscout/.env"]
    assert "env_file" not in _services()["frontend"]


def test_the_tags_come_from_deploy_env_and_are_required():
    services = _services()
    assert "${BACKEND_TAG:?" in services["backend"]["image"]
    assert "${FRONTEND_TAG:?" in services["frontend"]["image"]
    assert "${DOMAIN:?" in services["caddy"]["environment"]["DOMAIN"]


def test_caddy_routes_api_to_the_backend_without_its_prefix_and_everything_else_to_the_frontend():
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "{$DOMAIN}" in text
    assert "handle_path /api/*" in text
    assert "reverse_proxy backend:8000" in text
    assert "reverse_proxy frontend:80" in text
    # streaming (SSE) must not be buffered
    assert "flush_interval -1" in text
