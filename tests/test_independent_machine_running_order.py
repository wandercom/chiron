"""Actual inert child exit during delayed identity; no provider/real signal."""

import subprocess
import sys

from harness import lane_agent
from tests.test_independent_machine_invocation import invocations, lane, read, rows
from tests.test_independent_machine_invocation import owned_run as _owned_run

owned_run = _owned_run


def test_child_terminal_before_worker_identity_returns_has_no_running_observation(
    owned_run, monkeypatch
):
    root, _, _ = owned_run
    release = root / "release-child"
    wanted = [
        sys.executable,
        "-c",
        "from pathlib import Path;import time;"
        f"p=Path({str(release)!r});"
        "deadline=time.monotonic()+3;"
        "exec('while not p.exists() and time.monotonic()<deadline:\\n time.sleep(.01)');"
        "raise SystemExit(23 if p.exists() else 99)",
    ]
    real_popen = subprocess.Popen
    real_started = lane_agent._started
    actual = []
    identity_delay = []

    def record_child(argv, *args, **kwargs):
        child = real_popen(argv, *args, **kwargs)
        if list(argv) == wanted:
            actual.append(child)
        return child

    def identity_after_exit(pid):
        identity = real_started(pid)
        if actual and pid == actual[0].pid and not identity_delay:
            assert identity, "fixture must capture real live process start identity"
            release.touch()
            # Returning the previously captured genuine start identity only after
            # terminal status is already visible models a slow registration reader.
            rc = actual[0].wait(timeout=3)
            assert rc == 23
            identity_delay.append(identity)
        return identity

    monkeypatch.setattr(subprocess, "Popen", record_child)
    monkeypatch.setattr(lane_agent, "_started", identity_after_exit)
    assert lane(root, wanted) == 23
    assert len(identity_delay) == 1
    (folder,) = invocations(root)
    terminal = read(folder / "terminal.json")
    assert terminal["state"] == "child-exited-unregistered"
    assert terminal["child_returncode"] == 23 and terminal["wrapper_returncode"] == 23
    assert terminal["launch_to_return_ns"] is not None and terminal["launch_to_return_ns"] >= 0
    assert terminal["running_receipt_sha256"] is None
    assert not (folder / "running.json").exists()
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 23


def test_genuinely_live_registration_retains_running_before_terminal(owned_run):
    root, _, _ = owned_run
    assert lane(root, [sys.executable, "-c", "import time;time.sleep(.4)"]) == 0
    (folder,) = invocations(root)
    running = read(folder / "running.json")
    terminal = read(folder / "terminal.json")
    assert running["at"] <= terminal["at"]
    assert terminal["state"] == "child-exited"
    assert terminal["running_receipt_sha256"] is not None
    assert terminal["child_returncode"] == 0
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 0


def test_live_registration_timestamp_is_captured_before_slow_ready_callback(owned_run):
    import datetime
    import time

    root, _, _ = owned_run
    ready_at = []

    def ready():
        ready_at.append(datetime.datetime.now(datetime.UTC))
        time.sleep(0.2)

    assert lane(root, [sys.executable, "-c", "import time;time.sleep(.65)"], ready=ready) == 0
    (folder,) = invocations(root)
    running = read(folder / "running.json")
    terminal = read(folder / "terminal.json")
    assert len(ready_at) == 1
    assert datetime.datetime.fromisoformat(running["at"]) <= ready_at[0]
    assert running["at"] <= terminal["at"]
    assert terminal["state"] == "child-exited"
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 0
