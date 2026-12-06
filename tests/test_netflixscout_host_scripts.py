"""deploy/host/: the data Volume mount, unmount and the docker drop-in (offline; stubs for mountpoint, mount, umount, systemctl).

What is checked: a missing or unprepared Volume stops the mount (never a format), data directories are never created by
the mount script, a busy mount is not forced, and docker waits for the mount.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "deploy" / "host"
MOUNT_SCRIPT = HOST / "netflixscout-data-mount"
UMOUNT_SCRIPT = HOST / "netflixscout-data-umount"
UUID = "3f2c1a9e-7b4d-4e8a-9c21-5d6e7f8a9b0c"

# fake mountpoint: mounted only when STUB_MOUNTED is set AND the path matches the mount point the test created
MOUNTPOINT = '#!/usr/bin/env bash\n[[ -n "${STUB_MOUNTED:-}" ]] && exit 0\nexit 1\n'
MOUNT = '#!/usr/bin/env bash\necho "mount $*" >> "$STUB_LOG"; exit "${STUB_MOUNT_RC:-0}"\n'
UMOUNT = '#!/usr/bin/env bash\necho "umount $*" >> "$STUB_LOG"; exit "${STUB_UMOUNT_RC:-0}"\n'
SYSTEMCTL = '#!/usr/bin/env bash\necho "systemctl $*" >> "$STUB_LOG"; exit 0\n'
SYNC = '#!/usr/bin/env bash\necho "sync" >> "$STUB_LOG"; exit 0\n'


@pytest.fixture
def host(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("mountpoint", MOUNTPOINT), ("mount", MOUNT), ("umount", UMOUNT), ("systemctl", SYSTEMCTL), ("sync", SYNC)):
        stub = bin_dir / name
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "data.uuid").write_text(UUID + "\n", encoding="utf-8")
    devices = tmp_path / "by-uuid"
    devices.mkdir()
    mount_point = tmp_path / "srv-data"
    log = tmp_path / "host.log"
    values = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "NETFLIXSCOUT_DATA_MOUNT": str(mount_point),
        "NETFLIXSCOUT_DATA_UUID_FILE": str(etc / "data.uuid"),
        "NETFLIXSCOUT_DEVICE_DIR": str(devices),
    }
    return {"values": values, "mount": mount_point, "devices": devices, "log": log, "etc": etc}


def _run(script, host, **extra):
    return subprocess.run(["bash", str(script)], env={**host["values"], **extra}, capture_output=True, text=True, timeout=30)


def _log(host) -> list[str]:
    return host["log"].read_text(encoding="utf-8").splitlines() if host["log"].exists() else []


def _prepare(host):
    """a mount point that already has the expected directories: what a prepared Volume looks like after mounting"""
    (host["devices"] / UUID).write_text("", encoding="utf-8")
    for d in ("netflixscout/qdrant_storage", "netflixscout/cinema"):
        (host["mount"] / d).mkdir(parents=True, exist_ok=True)


def test_missing_uuid_file_stops_before_anything_is_touched(host):
    (host["etc"] / "data.uuid").unlink()
    result = _run(MOUNT_SCRIPT, host)

    assert result.returncode != 0
    assert "missing" in result.stderr
    assert _log(host) == []


@pytest.mark.parametrize("bad", ["not-a-uuid", "3f2c1a9e7b4d4e8a9c215d6e7f8a9b0c", "../../etc/passwd"])
def test_a_uuid_file_that_is_not_a_uuid_is_refused(host, bad):
    (host["etc"] / "data.uuid").write_text(bad, encoding="utf-8")
    result = _run(MOUNT_SCRIPT, host)

    assert result.returncode != 0
    assert "does not hold a UUID" in result.stderr
    assert _log(host) == []


def test_an_absent_volume_is_not_formatted_nor_mounted(host):
    result = _run(MOUNT_SCRIPT, host)

    assert result.returncode != 0
    assert "nothing formatted" in result.stderr
    assert not any(line.startswith("mount ") for line in _log(host))


def test_mounting_uses_the_uuid_and_never_formats(host):
    _prepare(host)
    (host["devices"] / UUID).unlink()  # the stub mount does not create the device, the check looked at it before
    (host["devices"] / UUID).write_text("", encoding="utf-8")
    result = _run(MOUNT_SCRIPT, host)

    assert result.returncode == 0, result.stderr
    calls = _log(host)
    assert any(c.startswith("mount ") and f"UUID={UUID}" in c and "nofail" in c for c in calls), calls
    assert not any("mkfs" in c or "format" in c for c in calls)


def test_missing_data_directories_are_reported_not_created(host):
    (host["devices"] / UUID).write_text("", encoding="utf-8")
    result = _run(MOUNT_SCRIPT, host, STUB_MOUNTED="1")

    assert result.returncode != 0
    assert "missing" in result.stderr
    assert not (host["mount"] / "netflixscout" / "qdrant_storage").exists()


def test_already_mounted_with_the_directories_only_starts_docker(host):
    _prepare(host)
    result = _run(MOUNT_SCRIPT, host, STUB_MOUNTED="1")

    assert result.returncode == 0, result.stderr
    calls = _log(host)
    assert not any(c.startswith("mount ") for c in calls)
    assert "systemctl start docker" in calls


def test_a_mount_failure_stops_the_script(host):
    _prepare(host)
    result = _run(MOUNT_SCRIPT, host, STUB_MOUNT_RC="32")

    assert result.returncode != 0
    assert "systemctl start docker" not in _log(host)


def test_umount_is_plain_never_lazy_and_syncs_first(host):
    _prepare(host)
    result = _run(UMOUNT_SCRIPT, host, STUB_MOUNTED="1")

    assert result.returncode == 0, result.stderr
    calls = _log(host)
    assert calls.index("sync") < next(i for i, c in enumerate(calls) if c.startswith("umount"))
    assert all("-l" not in c.split() and "-f" not in c.split() for c in calls if c.startswith("umount"))


def test_a_busy_mount_fails_and_is_not_forced(host):
    _prepare(host)
    result = _run(UMOUNT_SCRIPT, host, STUB_MOUNTED="1", STUB_UMOUNT_RC="32")

    assert result.returncode != 0
    assert "busy" in result.stderr
    assert not any("-l" in c.split() or "-f" in c.split() for c in _log(host))


def test_umount_of_a_mount_that_is_not_there_is_a_no_op(host):
    result = _run(UMOUNT_SCRIPT, host)

    assert result.returncode == 0
    assert "not mounted" in result.stdout
    assert not any(c.startswith("umount") for c in _log(host))


def test_docker_waits_for_the_data_mount_by_systemd_dependency():
    drop_in = (HOST / "docker.service.d" / "10-netflixscout-data.conf").read_text(encoding="utf-8")
    assert "[Unit]" in drop_in
    assert "RequiresMountsFor=/srv/data" in drop_in


def test_the_fstab_example_is_nofail_and_uses_a_uuid_not_a_device_name():
    line = next(l for l in (HOST / "fstab.example").read_text(encoding="utf-8").splitlines() if "UUID=" in l)
    assert line.lstrip("# ").startswith("UUID=")
    assert "nofail" in line
    assert "/dev/sd" not in line and "/dev/vd" not in line
