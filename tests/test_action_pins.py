"""The action-pin checker, on fixtures only (it never contacts GitHub)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHA = "b" * 40


def _module():
    spec = importlib.util.spec_from_file_location("check_action_pins", ROOT / "scripts" / "check_action_pins.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_sha_with_a_version_comment_is_pinned():
    rows = _module().scan([f"      - uses: actions/checkout@{SHA} # v4.2.2"])
    assert rows[0][3] is True


def test_a_tag_is_not_pinned_even_with_a_comment():
    rows = _module().scan(["      - uses: actions/checkout@v4 # v4"])
    assert rows[0][3] is False


def test_a_sha_without_a_comment_is_not_pinned_because_nobody_can_tell_the_version():
    rows = _module().scan([f"      - uses: docker/build-push-action@{SHA}"])
    assert rows[0][3] is False


def test_local_actions_and_docker_references_are_skipped():
    assert _module().scan(["      - uses: ./.github/actions/x", "      - uses: docker://alpine:3"]) == []


def test_a_short_or_uppercase_sha_is_refused():
    module = _module()
    assert module.scan([f"- uses: a/b@{'B' * 40} # v1"])[0][3] is False
    assert module.scan([f"- uses: a/b@{'b' * 39} # v1"])[0][3] is False


def test_the_script_exits_one_when_something_is_unpinned(tmp_path):
    wf = tmp_path / "w.yml"
    wf.write_text("jobs:\n  a:\n    steps:\n      - uses: actions/checkout@v4\n", encoding="utf-8")
    import subprocess, sys
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_action_pins.py"), str(wf)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and "UNPINNED" in result.stdout


def test_a_comment_with_only_a_major_tag_is_not_enough():
    scan = _module().scan
    sha = "a" * 40
    assert scan([f"      - uses: actions/checkout@{sha}  # v4"])[0][3] is False
    assert scan([f"      - uses: actions/checkout@{sha}  # v4.4.0"])[0][3] is True
