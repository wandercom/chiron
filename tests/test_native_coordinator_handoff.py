"""Author-side inert checks for the coordinator's frozen native handoff."""
import hashlib
import importlib
import json
from pathlib import Path

import pytest

from harness import native_session


@pytest.mark.parametrize("directory", ["tools with spaces", "tools+version"])
def test_literal_native_launcher_and_pin_are_argv(tmp_path, directory):
    path = tmp_path / directory
    path.mkdir()
    executable = path / "cl"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    chosen = native_session.resolve_launcher({"PATH": str(path)})
    assert chosen.path == str(executable)
    pin = list(chosen.pin())
    assert native_session.retained_launcher(pin).command(["literal argument"]) == [
        str(executable), "literal argument",
    ]
    assert native_session.resolve_launcher(
        {"FACTORY_CLAUDE_LAUNCHER": str(executable)},
    ).path == str(executable)
    executable.unlink()
    with pytest.raises(ValueError, match="launcher changed"):
        native_session.retained_launcher(pin)


@pytest.mark.parametrize("state", ["observed", "queued", "changed-prompt"])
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
        "prompt_sha256": hashlib.sha256(b"fixture").hexdigest(),
        "launcher": [executable.name, "executable", str(executable), str(executable.resolve())],
        "delivery": {"session_id": session, "deliveries": {
            "initial": {"state": "queued" if state == "changed-prompt" else state,
                        "message_id": "initial"},
        }},
    }).encode()
    proof.write_bytes(raw)
    proof.chmod(0o600)
    if state == "changed-prompt":
        prompt.write_text("changed fixture")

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
    expected = ("retained coordinator prompt changed before native delivery"
                if state == "changed-prompt" else
                "retained coordinator delivery proof changed or disappeared")
    assert expected in log.read_text()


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


def test_exact_prompt_bytes_at_consumption(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    lane = importlib.import_module("lane_agent")
    prompt = tmp_path / "initial-prompt.txt"
    raw = b"fixture\n"
    prompt.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    assert lane.argv_prompt(prompt, tmp_path, expected_sha256=digest) == raw.decode()
    prompt.write_bytes(b"fixture\r\n")
    with pytest.raises(ValueError, match="prompt changed"):
        lane.argv_prompt(prompt, tmp_path, expected_sha256=digest)


