"""Author-side inert checks for the coordinator's frozen native handoff."""
import hashlib
import importlib
import json
import subprocess
from pathlib import Path

import pytest

from harness import native_session, run_record


@pytest.mark.parametrize("directory", ["tools with spaces", "tools+version"])
def test_literal_native_launcher_and_pin_are_argv(tmp_path, directory):
    path = tmp_path / directory
    path.mkdir()
    executable = path / "cl"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    chosen = native_session.resolve_launcher({"PATH": str(path)})
    assert chosen.path == str(executable)
    pin = [chosen.name, chosen.via, chosen.path, str(executable.resolve())]
    assert native_session.retained_launcher(pin).command(["literal argument"]) == [
        str(executable), "literal argument",
    ]
    assert native_session.resolve_launcher(
        {"FACTORY_CLAUDE_LAUNCHER": str(executable)},
    ).path == str(executable)
    executable.unlink()
    with pytest.raises(ValueError, match="launcher changed"):
        native_session.retained_launcher(pin)


def test_discovery_uses_seat_context_and_caches_one_bounded_probe(tmp_path, monkeypatch):
    executable = tmp_path / "claude"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    for key in ("FACTORY_CLAUDE_LAUNCHER",):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USER", "fixture-user")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("SHELL", "/bin/sh")
    calls = []

    def shell_probe(command, **kwargs):
        assert command[-1] == "cl"
        assert kwargs["env"]["USER"] == "fixture-user"
        assert kwargs["cwd"] == tmp_path
        assert 0 < kwargs["timeout"] <= 5
        calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", shell_probe)
    cache = {}
    results = [run_record._coordinator_launcher(
        str(executable), "", False, tmp_path, lambda: 5.0, cache,
    ) for _ in range(5)]
    assert len(calls) == 1 and results[0][0:3] == ("cl", "login-shell", "/bin/sh")
    assert results == [results[0]] * 5
    with pytest.raises(ValueError, match="expired"):
        run_record._coordinator_launcher(str(executable), "", False, tmp_path,
                                         lambda: 0.0, cache)


@pytest.mark.parametrize("state", ["observed", "queued"])
def test_coordinator_wrapper_refuses_lost_delivery_before_native_process(
    tmp_path, monkeypatch, state,
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    lane_agent = importlib.import_module("lane_agent")
    native = importlib.import_module("native_session")
    slot = "validator"
    session = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    directory = tmp_path / slot
    directory.mkdir()
    executable = tmp_path / "launcher + pinned"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    prompt = directory / "initial-prompt.txt"
    prompt.write_text("fixture")
    marker = tmp_path / f"{slot}-session-id"
    marker.write_text(session)
    proof = directory / "handoff-factory-ready-validator-0000000000000000.json"
    raw = json.dumps({
        "schema": "factory-native-handoff/1", "root": str(tmp_path.resolve()),
        "slot": slot, "session_id": session,
        "launcher": [executable.name, "executable", str(executable), str(executable.resolve())],
        "delivery": {"session_id": session, "deliveries": {
            "initial": {"state": state, "message_id": "initial"},
        }},
    }).encode()
    proof.write_bytes(raw)
    proof.chmod(0o600)

    def forbidden(*_args, **_kwargs):
        pytest.fail("native process or repeated profile discovery was attempted")

    monkeypatch.setattr(native, "Terminal", forbidden)
    monkeypatch.setattr(native, "resolve_launcher", forbidden)
    log = tmp_path / "seat.log"
    result = lane_agent.run_lane(
        ["claude", "--resume", session], slot=slot, log=log,
        exits=tmp_path / f"{slot}-exits.jsonl", prompt=prompt,
        session_agent="claude", session_file=marker, plan_only=True,
        persistent=True, run_root=tmp_path, coordinator_proof=proof,
        coordinator_proof_sha=hashlib.sha256(raw).hexdigest(),
    )
    assert result != 0
    assert "retained coordinator delivery proof changed or disappeared" in log.read_text()


def test_handoff_digest_and_delivery_identity_are_checked(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    lane = importlib.import_module("persistent_lane")
    directory = tmp_path / "validator"
    directory.mkdir()
    proof = directory / "handoff-factory-ready-validator-0000000000000000.json"
    proof.write_text("{}")
    proof.chmod(0o600)
    with pytest.raises(ValueError, match="handoff changed"):
        lane.read_coordinator_handoff(tmp_path, "validator", proof, "0" * 64)
    prior = {"session_id": "same", "deliveries": {
        "initial": {"state": "queued", "message_id": "initial"},
        "later": {"state": "observed", "token": "one", "text": "not forwarded"},
    }}
    witness = lane.delivery_witness(prior)
    assert "text" not in witness["deliveries"]["later"]
    good = {"session_id": "same", "deliveries": {
        "initial": {"state": "submitted", "message_id": "initial"},
        "later": {"state": "observed", "token": "one"},
    }}
    assert lane.delivery_progress(witness, good)
    good["deliveries"]["later"]["token"] = "different"
    assert not lane.delivery_progress(witness, good)
