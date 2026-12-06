"""NetflixScout deploys ALONE: no file, variable or service needed for the isolated test refers to Foodsy.

The shared two-site layout (Caddyfile.shared) is the only file allowed to name Foodsy: it is the future architecture,
selected explicitly with EDGE_CADDYFILE. Everything else in the isolated path must work without it (offline)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Files on the isolated deploy path: the production compose, the edge (default Caddyfile and compose), the host
# units and scripts. Foodsy must not appear in any of them.
ISOLATED_PATH = [
    ROOT / "docker-compose.prod.yml",
    ROOT / "deploy" / "edge" / "docker-compose.edge.yml",
    ROOT / "deploy" / "edge" / "Caddyfile",
    ROOT / "deploy" / "release" / "Dockerfile",
    ROOT / "scripts" / "deploy_remote.sh",
    ROOT / "scripts" / "pull_release.sh",
    ROOT / "scripts" / "release_manifest.py",
    ROOT / "scripts" / "bench_host.sh",
    ROOT / "scripts" / "bench_load.py",
    ROOT / "scripts" / "ram_budget.py",
    *sorted((ROOT / "deploy" / "host").glob("*")),
]


# What would make NetflixScout DEPEND on Foodsy: a required variable, an upstream on the Foodsy container, a Foodsy
# site block. A comment that mentions Foodsy is documentation, not a dependency, and is allowed.
DEPENDENCY = re.compile(
    r"EDGE_FOODSY_HOST\s*:\?"          # required variable (the old `:?` form)
    r"|\{\$EDGE_FOODSY_HOST\}"        # a Caddy site block for Foodsy
    r"|foodsy-app"                       # upstream on the Foodsy container
    r"|foodsy_db|foodsy-db"              # Foodsy database
)


def test_the_isolated_path_has_no_foodsy_dependency():
    offenders = []
    for path in ISOLATED_PATH:
        if path.is_file() and DEPENDENCY.search(path.read_text(encoding="utf-8", errors="replace")):
            offenders.append(path.relative_to(ROOT).as_posix())
    assert offenders == [], offenders


def test_the_isolated_caddyfile_has_only_the_netflixscout_site():
    text = (ROOT / "deploy" / "edge" / "Caddyfile").read_text(encoding="utf-8")
    sites = re.findall(r"^(\S[^{\n]*)\{", text, flags=re.MULTILINE)
    assert sites == ["{$EDGE_NETFLIXSCOUT_HOST} "], sites


def test_no_isolated_service_depends_on_a_foodsy_container_or_network():
    text = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "foodsy" not in text.lower()
    assert "name: edge" in (ROOT / "deploy" / "edge" / "docker-compose.edge.yml").read_text(encoding="utf-8")


def test_the_shared_layout_is_kept_and_explicitly_selected():
    shared = (ROOT / "deploy" / "edge" / "Caddyfile.shared").read_text(encoding="utf-8")
    assert "{$EDGE_FOODSY_HOST}" in shared and "reverse_proxy foodsy-app:80" in shared
    compose = (ROOT / "deploy" / "edge" / "docker-compose.edge.yml").read_text(encoding="utf-8")
    assert "EDGE_CADDYFILE:-./Caddyfile" in compose
    assert "EDGE_FOODSY_HOST: ${EDGE_FOODSY_HOST:-}" in compose and "EDGE_FOODSY_HOST:?" not in compose
