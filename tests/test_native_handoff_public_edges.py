"""Public regression controls: inert launchers and receipts, never model or terminal input."""

import hashlib
import importlib
import json
import subprocess
from pathlib import Path

import pytest

from harness import native_session


def test_literal_launcher_path_and_target_binding(tmp_path):
    directory = tmp_path / "Application + Helpers"
    directory.mkdir()
    command = directory / "cl"
    target = directory / "original"
    alternate = directory / "alternate"
    for executable in (target, alternate):
        executable.write_bytes(b"fixture only")
        executable.chmod(0o700)
    command.symlink_to(target)
    selected = native_session.resolve_launcher({"PATH": str(directory)})
    pin = [selected.name, selected.via, selected.path, str(target)]
    assert native_session.retained_launcher(pin).command(["--name", "fixture"]) == [
        str(command), "--name", "fixture",
    ]
    command.unlink()
    command.symlink_to(alternate)
    with pytest.raises(ValueError, match="launcher changed"):
        native_session.retained_launcher(pin)


def test_login_probe_preserves_context_and_budget(tmp_path, monkeypatch):
    shell = tmp_path / "shell"
    shell.write_bytes(b"fixture only")
    shell.chmod(0o700)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    env = {"HOME": str(tmp_path), "USER": "test-user", "SHELL": str(shell), "PATH": str(tmp_path)}
    requests = []

    def probe(argv, **kwargs):
        requests.append((argv, kwargs["env"], kwargs["cwd"], kwargs["timeout"]))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", probe)
    seen = {}
    for budget in (2.0, 1.0):
        selected = native_session.resolve_launcher(
            env, cwd=workspace, timeout=budget, shell_kinds=seen,
        )
        assert selected.via == "login-shell" and selected.name == "cl"
    request, = requests
    argv, probe_env, cwd, timeout = request
    assert argv[:3] == [str(shell), "-l", "-c"] and argv[-1] == "cl"
    assert (probe_env, cwd, timeout) == (env, workspace, 2.0)


@pytest.mark.parametrize("status", ["queued", "observed"])
def test_handoff_binds_delivery_witness_to_exact_file(tmp_path, status, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    persistent_lane = importlib.import_module("persistent_lane")
    directory = tmp_path / "orchestrator"
    directory.mkdir()
    session = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    witness = {"session_id": session, "deliveries": {"initial": {"state": status}}}
    packet = {
        "schema": "factory-native-handoff/1", "root": str(tmp_path.resolve()),
        "slot": "orchestrator", "session_id": session, "delivery": witness,
        "prompt_sha256": hashlib.sha256(b"fixture").hexdigest(),
    }
    path = directory / "handoff-factory-ready-orchestrator-0123456789abcdef.json"
    raw = json.dumps(packet).encode()
    digest = hashlib.sha256(raw).hexdigest()
    path.write_bytes(raw)
    path.chmod(0o600)
    retained = persistent_lane.read_coordinator_handoff(tmp_path, "orchestrator", path, digest)
    persistent_lane.require_delivery_progress(retained["delivery"], witness)
    with pytest.raises(ValueError, match="proof changed or disappeared"):
        persistent_lane.require_delivery_progress(retained["delivery"], {})
    path.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="handoff changed"):
        persistent_lane.read_coordinator_handoff(tmp_path, "orchestrator", path, digest)
