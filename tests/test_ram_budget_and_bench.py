"""RAM budget calculator and the read-only host sampler (offline; the sampler runs against stub commands)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUDGET = ROOT / "scripts" / "ram_budget.py"
BENCH = ROOT / "scripts" / "bench_host.sh"
PROD = ROOT / "docker-compose.prod.yml"
EDGE = ROOT / "deploy" / "edge" / "docker-compose.edge.yml"


def _budget(*args):
    return subprocess.run([sys.executable, str(BUDGET), *args], capture_output=True, text=True, timeout=60)


def test_the_caps_of_the_real_stack_add_up_to_what_the_compose_files_declare():
    result = _budget("--compose", str(PROD), "--compose", str(EDGE), "--host-mib", "8192", "--reserve-mib", "1536")
    assert result.returncode == 0, result.stdout
    assert "sum of caps                3264 MiB" in result.stdout
    assert "qdrant           2048 MiB" in result.stdout


def test_a_host_too_small_for_the_caps_is_reported_and_fails(tmp_path):
    result = _budget("--compose", str(PROD), "--compose", str(EDGE), "--host-mib", "3000", "--reserve-mib", "1536")
    assert result.returncode == 1
    assert "headroom if all caps hit" in result.stdout and "-" in result.stdout.split("headroom if all caps hit")[1]


def test_a_service_without_a_cap_fails_the_check(tmp_path):
    compose = tmp_path / "c.yml"
    compose.write_text("services:\n  a:\n    image: x@sha256:" + "a" * 64 + "\n  b:\n    image: y\n    mem_limit: 256m\n", encoding="utf-8")
    result = _budget("--compose", str(compose))
    assert result.returncode == 1
    assert "services without a cap: c.yml:a" in result.stdout


@pytest.mark.parametrize("value,mib", [("1g", 1024), ("512m", 512), ("2048k", 2), ("1073741824", 1024)])
def test_memory_units_are_converted(tmp_path, value, mib):
    compose = tmp_path / "u.yml"
    compose.write_text(f"services:\n  s:\n    image: x\n    mem_limit: {value}\n", encoding="utf-8")
    result = _budget("--compose", str(compose), "--host-mib", "100000", "--reserve-mib", "0")
    assert f"{mib:8.0f} MiB" in result.stdout


def test_an_unknown_unit_is_an_error_not_a_guess(tmp_path):
    compose = tmp_path / "x.yml"
    compose.write_text("services:\n  s:\n    image: x\n    mem_limit: 2 gb\n", encoding="utf-8")
    result = _budget("--compose", str(compose))
    assert result.returncode != 0


# ---------- bench_host.sh ----------

FREE = '#!/usr/bin/env bash\nprintf "total used free shared buff avail\\nMem: 7936 3100 1200 10 3600 4500\\nSwap: 2047 0 2047\\n"\n'
DOCKER = ('#!/usr/bin/env bash\necho "$*" >> "$STUB_LOG"\n'
          'echo "netflixscout-qdrant-1,1.20%,414MiB / 2GiB,20.2%"\n'
          'echo "netflixscout-backend-1,0.50%,175MiB / 1GiB,17.1%"\n')
DF = '#!/usr/bin/env bash\nprintf "Filesystem 1024-blocks Used Available Capacity Mounted\\n/dev/sdb 10 3 7 30%% /srv/data\\n"\n'


@pytest.fixture
def stubs(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("free", FREE), ("docker", DOCKER), ("df", DF)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    return bin_dir, tmp_path / "docker.log"


def _bench(stubs, out, **env):
    bin_dir, log = stubs
    values = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "OUT": str(out), "STUB_LOG": str(log),
              "SAMPLES": "2", "INTERVAL": "0", **env}
    return subprocess.run(["bash", str(BENCH)], env=values, capture_output=True, text=True, timeout=60)


def test_the_sampler_writes_one_row_per_container_and_sample(stubs, tmp_path):
    out = tmp_path / "bench.csv"
    result = _bench(stubs, out)

    assert result.returncode == 0, result.stderr
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("timestamp_utc,mem_used_mib")
    assert len(lines) == 1 + 2 * 2
    assert all(len(line.split(",")) == 10 for line in lines), lines
    assert "netflixscout-qdrant-1" in lines[1]


def test_the_sampler_only_reads_docker_and_never_changes_a_container(stubs, tmp_path):
    _bench(stubs, tmp_path / "bench.csv")
    calls = stubs[1].read_text(encoding="utf-8").splitlines()
    assert calls and all(c.startswith("stats --no-stream") for c in calls), calls


def test_the_load_average_is_written_with_a_dot_decimal(stubs, tmp_path):
    out = tmp_path / "bench.csv"
    _bench(stubs, out)
    load = out.read_text(encoding="utf-8").splitlines()[1].split(",")[4]
    assert "," not in load and load.replace(".", "").isdigit(), load


@pytest.mark.parametrize("env", [{"SAMPLES": "x"}, {"INTERVAL": "1.5"}])
def test_bad_numbers_are_refused_before_anything_is_written(stubs, tmp_path, env):
    out = tmp_path / "bench.csv"
    result = _bench(stubs, out, **env)
    assert result.returncode == 2
    assert not out.exists()


def test_a_missing_data_mount_does_not_stop_the_sampling(stubs, tmp_path):
    bin_dir, _ = stubs
    (bin_dir / "df").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    out = tmp_path / "bench.csv"
    result = _bench(stubs, out)
    assert result.returncode == 0, result.stderr
