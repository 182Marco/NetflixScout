"""scripts/hetzner_ondemand.sh: wake, sleep and snapshot against fake curl and ssh (offline, no network, no token).

The fake Hetzner API keeps the state of the data Volume in files next to the log, so a detach is visible to the
next GET, like the real API. Nothing here calls the network or the cloud.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "hetzner_ondemand.sh"
VOLUME_ID = "9"

CURL_STUB = r"""#!/usr/bin/env bash
printf 'CURL %s\n' "$(printf '%s ' "$@" | tr '\n' '~')" >> "$STUB_LOG"
url="${@: -1}"
method=GET
prev=""
for a in "$@"; do
  if [[ "$prev" == "-X" ]]; then method="$a"; fi
  prev="$a"
done
if [[ "$url" == */api/ready ]]; then
  [[ -n "${STUB_NOT_READY:-}" ]] && exit 22
  exit 0
fi
path="${url#https://api.hetzner.cloud/v1}"
body='{}'
detached_file="$STUB_LOG.detached"
attached_now=""
if [[ -n "${STUB_VOLUME_ATTACHED:-}" && ! -f "$detached_file" ]]; then attached_now=1; fi
case "$method $path" in
  "GET /servers?name="*)
    if [[ -n "${STUB_SERVER:-}" ]]; then body='{"servers":[{"id":7,"status":"running"}]}'
    elif [[ -f "$STUB_LOG.created" ]]; then body='{"servers":[{"id":8,"status":"running"}]}'
    else body='{"servers":[]}'; fi ;;
  "GET /servers/7") body='{"server":{"status":"running"}}' ;;
  "POST /servers") touch "$STUB_LOG.created"; body='{"server":{"id":8},"action":{"id":100}}' ;;
  "GET /actions/"*)
    if [[ -n "${STUB_ACTION_ERROR:-}" ]]; then body='{"action":{"status":"error"}}'; else body='{"action":{"status":"success"}}'; fi ;;
  "GET /volumes/9")
    if [[ -n "${STUB_VOLUME_STUCK:-}" || -n "$attached_now" ]]; then body='{"volume":{"server":7}}'; else body='{"volume":{"server":null}}'; fi ;;
  "POST /volumes/9/actions/attach") body='{"action":{"id":103}}' ;;
  "POST /volumes/9/actions/detach") touch "$detached_file"; body='{"action":{"id":104}}' ;;
  "DELETE /servers/7") body='{"action":{"id":101}}' ;;
  "POST /servers/7/actions/create_image") body='{"action":{"id":102}}' ;;
  "GET /images?type=snapshot"*)
    if [[ -n "${STUB_NO_SNAPSHOT:-}" ]]; then
      body='{"images":[{"id":5,"description":"other"}]}'
    else
      body='{"images":[{"id":42,"description":"netflixscout-ondemand"},{"id":30,"description":"netflixscout-ondemand"},{"id":5,"description":"other"}]}'
    fi ;;
  "DELETE /images/"*) body='{}' ;;
esac
printf '%s\n%s' "$body" 200
"""

SSH_STUB = """#!/usr/bin/env bash
echo "SSH $*" >> "$STUB_LOG"
if [[ -n "${STUB_SSH_FAIL:-}" && "$*" == *"$STUB_SSH_FAIL"* ]]; then exit 1; fi
exit 0
"""


@pytest.fixture
def env(tmp_path: Path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("curl", CURL_STUB), ("ssh", SSH_STUB)):
        stub = bin_dir / name
        stub.write_text(body, encoding="utf-8")
        stub.chmod(0o755)
    log = tmp_path / "calls.log"
    values = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "HCLOUD_TOKEN": "test-token-not-real",
        "HCLOUD_SSH_KEY_ID": "11",
        "HCLOUD_FIREWALL_ID": "22",
        "HCLOUD_PRIMARY_IP_ID": "33",
        "HCLOUD_VOLUME_ID": VOLUME_ID,
        "HOST_SSH": "deploy@192.0.2.10",
        "DOMAIN": "example.test",
        "WAKE_ATTEMPTS": "2",
        "WAKE_SLEEP": "0",
    }
    return {"values": values, "log": log}


def _run(env, command, **extra):
    values = {**env["values"], **extra}
    return subprocess.run(["bash", str(SCRIPT), command], env=values, capture_output=True, text=True, timeout=60)


def _url(call: str) -> str:
    return call.split()[-1]


def _calls(env) -> list[str]:
    return env["log"].read_text(encoding="utf-8").splitlines() if env["log"].exists() else []


def _index(calls, predicate) -> int:
    return next(i for i, c in enumerate(calls) if predicate(c))


def _is_delete(c, path):
    return " -X DELETE " in c and _url(c) == f"https://api.hetzner.cloud/v1{path}"


def _is_post(c, path):
    return " -X POST " in c and _url(c) == f"https://api.hetzner.cloud/v1{path}"


def test_status_says_absent_when_there_is_no_server(env):
    result = _run(env, "status", STUB_VOLUME_ATTACHED="")

    assert result.returncode == 0, result.stderr
    assert "absent" in result.stdout
    assert "data volume 9: detached" in result.stdout


def test_the_default_location_is_helsinki_like_the_volume(env):
    _run(env, "wake")

    create = next(c for c in _calls(env) if _is_post(c, "/servers"))
    body = json.loads(create.split("-d ", 1)[1].rsplit(" -w ", 1)[0].strip())
    assert body["location"] == "hel1"
    script = (ROOT / "scripts" / "hetzner_ondemand.sh").read_text(encoding="utf-8")
    assert 'LOCATION="${HCLOUD_LOCATION:-hel1}"' in script
    assert "fsn1" not in script


def test_wake_creates_the_server_from_the_newest_snapshot_with_the_primary_ip(env):
    result = _run(env, "wake")

    assert result.returncode == 0, result.stderr
    create = next(c for c in _calls(env) if _is_post(c, "/servers"))
    body = json.loads(create.split("-d ", 1)[1].rsplit(" -w ", 1)[0].strip())
    assert body["image"] == 42  # newest snapshot with our description, not the other image
    assert body["public_net"]["ipv4"] == 33
    assert body["ssh_keys"] == [11]
    assert body["firewalls"] == [{"firewall": 22}]
    assert "ready: https://example.test/api/ready answers" in result.stdout


def test_wake_attaches_the_volume_mounts_it_and_only_then_starts_the_stack(env):
    result = _run(env, "wake")

    assert result.returncode == 0, result.stderr
    calls = _calls(env)
    attach = _index(calls, lambda c: _is_post(c, f"/volumes/{VOLUME_ID}/actions/attach"))
    attach_body = next(c for c in calls if "actions/attach" in c)
    assert '"automount": false' in attach_body or '"automount":false' in attach_body.replace(" ", "")
    mount = _index(calls, lambda c: c.startswith("SSH ") and "netflixscout-data-mount" in c)
    up = _index(calls, lambda c: c.startswith("SSH ") and " up -d" in c)
    assert attach < mount < up, "the stack must start only after the Volume is mounted"


def test_wake_refuses_a_volume_attached_to_another_server(env):
    result = _run(env, "wake", STUB_VOLUME_ATTACHED="1")

    assert result.returncode != 0
    assert "attached to another server" in result.stderr
    assert not any(_is_post(c, "/servers") for c in _calls(env))


def test_the_token_never_appears_in_the_command_line(env):
    _run(env, "wake")

    assert all("test-token-not-real" not in call for call in _calls(env))


def test_wake_does_not_create_a_second_server(env):
    result = _run(env, "wake", STUB_SERVER="1", STUB_VOLUME_ATTACHED="1")

    assert result.returncode == 0, result.stderr
    assert "already present" in result.stdout
    assert not any(_is_post(c, "/servers") for c in _calls(env))


def test_wake_fails_clearly_when_there_is_no_snapshot_yet(env):
    result = _run(env, "wake", STUB_NO_SNAPSHOT="1")

    assert result.returncode != 0
    assert "no snapshot yet" in result.stderr


def test_wake_requires_the_volume_id(env):
    result = _run(env, "wake", HCLOUD_VOLUME_ID="")

    assert result.returncode != 0
    assert "HCLOUD_VOLUME_ID" in result.stderr
    assert not any(" -X POST " in c for c in _calls(env))


def test_wake_requires_the_primary_ip_before_calling_the_api(env):
    result = _run(env, "wake", HCLOUD_PRIMARY_IP_ID="")

    assert result.returncode != 0
    assert "HCLOUD_PRIMARY_IP_ID" in result.stderr
    assert not any(" -X POST " in c for c in _calls(env))


def test_wake_stops_when_the_site_never_answers(env):
    result = _run(env, "wake", STUB_NOT_READY="1")

    assert result.returncode != 0
    assert "/api/ready did not answer" in result.stderr


def test_sleep_stops_the_stack_then_deletes_the_server(env):
    result = _run(env, "sleep", STUB_SERVER="1", STUB_VOLUME_ATTACHED="1")

    assert result.returncode == 0, result.stderr
    calls = _calls(env)
    stop = _index(calls, lambda c: c.startswith("SSH ") and " stop" in c)
    delete = _index(calls, lambda c: _is_delete(c, "/servers/7"))
    assert stop < delete, "the stack must be stopped before the server is deleted"


def test_sleep_unmounts_and_detaches_the_volume_before_deleting_the_server(env):
    result = _run(env, "sleep", STUB_SERVER="1", STUB_VOLUME_ATTACHED="1")

    assert result.returncode == 0, result.stderr
    calls = _calls(env)
    snap = _index(calls, lambda c: "create_image" in c)
    umount = _index(calls, lambda c: c.startswith("SSH ") and "netflixscout-data-umount" in c)
    detach = _index(calls, lambda c: _is_post(c, f"/volumes/{VOLUME_ID}/actions/detach"))
    delete = _index(calls, lambda c: _is_delete(c, "/servers/7"))
    assert snap < umount < detach < delete
    assert "data Volume 9 was detached and kept" in result.stdout


def test_the_volume_is_never_deleted_nor_formatted_by_any_command(env):
    for command, extra in (("wake", {}), ("sleep", {"STUB_SERVER": "1", "STUB_VOLUME_ATTACHED": "1"}), ("snapshot", {"STUB_SERVER": "1"})):
        _run(env, command, **extra)
    for call in _calls(env):
        assert " -X DELETE " not in call or "/volumes/" not in _url(call), call
        assert "mkfs" not in call and "format" not in call.lower().replace("formatted", ""), call


def test_sleep_keeps_the_server_when_the_volume_does_not_detach(env):
    result = _run(env, "sleep", STUB_SERVER="1", STUB_VOLUME_ATTACHED="1", STUB_VOLUME_STUCK="1")

    assert result.returncode != 0
    assert "still attached" in result.stderr and "nothing deleted" in result.stderr
    assert not any(_is_delete(c, "/servers/7") for c in _calls(env))


def test_sleep_keeps_the_server_when_the_unmount_fails(env):
    result = _run(env, "sleep", STUB_SERVER="1", STUB_VOLUME_ATTACHED="1", STUB_SSH_FAIL="netflixscout-data-umount")

    assert result.returncode != 0
    assert "unmount" in result.stderr and "nothing deleted" in result.stderr
    calls = _calls(env)
    assert not any(c.startswith("POST ") or _is_post(c, f"/volumes/{VOLUME_ID}/actions/detach") for c in calls)
    assert not any(_is_delete(c, "/servers/7") for c in calls)


def test_sleep_keeps_the_server_when_the_snapshot_action_fails(env):
    result = _run(env, "sleep", STUB_SERVER="1", STUB_VOLUME_ATTACHED="1", STUB_ACTION_ERROR="1")

    assert result.returncode != 0
    assert "snapshot before deletion failed" in result.stderr
    assert not any(_is_delete(c, "/servers/7") for c in _calls(env))
    ssh = [c for c in _calls(env) if c.startswith("SSH ")]
    assert any(" up -d" in c for c in ssh)


def test_sleep_keeps_the_server_when_the_new_snapshot_is_not_listed(env):
    result = _run(env, "sleep", STUB_SERVER="1", STUB_NO_SNAPSHOT="1")

    assert result.returncode != 0
    assert "not listed" in result.stderr
    assert not any(_is_delete(c, "/servers/7") for c in _calls(env))
    assert not any(" -X DELETE " in c and "/images/" in _url(c) for c in _calls(env))


def test_sleep_does_nothing_when_the_server_is_already_absent(env):
    result = _run(env, "sleep")

    assert result.returncode == 0
    assert "already absent" in result.stdout
    assert not any(" -X DELETE " in c for c in _calls(env))


def test_snapshot_stops_snapshots_starts_and_keeps_only_the_newest(env):
    result = _run(env, "snapshot", STUB_SERVER="1")

    assert result.returncode == 0, result.stderr
    calls = _calls(env)
    assert any("create_image" in c for c in calls)
    assert any(" -X DELETE " in c and _url(c).endswith("/images/30") for c in calls)
    assert not any(" -X DELETE " in c and _url(c).endswith("/images/42") for c in calls)
    ssh_calls = [c for c in calls if c.startswith("SSH ")]
    assert any(" stop" in c for c in ssh_calls) and any(" up -d" in c for c in ssh_calls)
    assert ssh_calls.index(next(c for c in ssh_calls if " stop" in c)) < ssh_calls.index(
        next(c for c in ssh_calls if " up -d" in c)
    )


def test_status_reports_the_volume_attachment(env):
    result = _run(env, "status", STUB_SERVER="1", STUB_VOLUME_ATTACHED="1")

    assert result.returncode == 0, result.stderr
    assert "data volume 9: attached to server 7" in result.stdout


def test_unknown_command_prints_usage(env):
    result = _run(env, "reboot")

    assert result.returncode != 0
    assert "usage" in result.stderr
