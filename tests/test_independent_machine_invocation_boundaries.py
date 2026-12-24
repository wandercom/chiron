"""Independent receipt boundary timing and unconfirmed child semantics."""

import importlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from harness import lane_agent
from tests.test_independent_machine_invocation import invocations, lane, read, rows
from tests.test_independent_machine_invocation import owned_run as _owned_run

owned_run = _owned_run


def test_receipt_setup_and_final_cleanup_do_not_inflate_observed_elapsed(owned_run, monkeypatch):
    root, _, _ = owned_run
    wanted = [sys.executable, "-c", "import time; time.sleep(.2)"]
    clock = [100]
    launched = []
    observed = []
    fsync = os.fsync
    popen = subprocess.Popen
    main = threading.get_ident()

    def slow_fsync(fd):
        # Successful pre-launch begin and post-observation terminal I/O advance
        # the fake wall clock even when published by a bounded worker. During
        # child observation, only serial main-thread I/O may delay that clock.
        if not launched or observed or threading.get_ident() == main:
            clock[0] += 1000
        return fsync(fd)

    def instrumented_child(argv, *args, **kwargs):
        child = popen(argv, *args, **kwargs)
        if argv == wanted:
            launched.append(clock[0])
            wait = child.wait

            def terminal_wait(*args, **kwargs):
                rc = wait(*args, **kwargs)
                if not observed:
                    clock[0] += 20
                    observed.append(clock[0])
                return rc

            child.wait = terminal_wait
        return child

    # Isolate only optional sidecar fsync. The required existing worker receipt
    # still uses real os.fsync; that unrelated identity publication is not the
    # synthetic delay being tested.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    module = importlib.import_module("machine_invocation")

    class ReceiptOS:
        def __getattr__(self, name):
            return getattr(os, name)

        @staticmethod
        def fsync(fd):
            return slow_fsync(fd)

    monkeypatch.setattr(module, "os", ReceiptOS())
    monkeypatch.setattr(time, "monotonic_ns", lambda: clock[0])
    monkeypatch.setattr(subprocess, "Popen", instrumented_child)
    assert lane(root, wanted) == 0
    assert len(launched) == len(observed) == 1 and launched[0] > 100
    (folder,) = invocations(root)
    terminal = read(folder / "terminal.json")
    # Optional running-receipt fsync is not child effort. The fake clock only
    # advances 20 ns at the independently controlled child terminal observation.
    # If this boundary was obstructed by receipt I/O, honest elapsed is unknown.
    assert terminal["launch_to_return_ns"] in (20, None)
    assert terminal["child_returncode"] == 0
    assert clock[0] > observed[0], "terminal publication had simulated fsync delay"


def hosted(root):
    (root / "tmux-lanes").mkdir(exist_ok=True)
    prompt = root / "prompt"
    prompt.write_text("fixture only")
    executable = root / "inert-hosted-fixture"
    executable.write_text("#!/bin/sh\nexit 99\n")
    executable.chmod(0o700)
    return lane_agent.run_lane(
        [str(executable)],
        slot="coder",
        log=root / "coder-lane.log",
        exits=root / "coder-exits.jsonl",
        run_root=root,
        prompt=prompt,
        session_agent="claude",
        session_file=root / "session",
        persistent=True,
    )


def test_post_creation_constructor_failure_is_not_definite_no_child(owned_run, monkeypatch):
    native_session = native_modules(monkeypatch)[0]

    root, _, _ = owned_run
    spawned = []

    def constructor(*args, **kwargs):
        spawned.append("fixture child may exist")
        raise OSError("synthetic post-creation constructor failure")

    monkeypatch.setattr(native_session, "Terminal", constructor)
    assert hosted(root) == 127
    assert spawned == ["fixture child may exist"]
    (folder,) = invocations(root)
    receipt = read(folder / "terminal.json")
    assert receipt["state"] == "launch-unconfirmed"
    assert receipt["child_returncode"] is None and receipt["launch_to_return_ns"] is None
    assert not (folder / "running.json").exists()
    assert receipt["wrapper_returncode"] == rows(root / "coder-exits.jsonl")[-1]["rc"]


def test_child_status_that_appears_only_at_cleanup_not_claimed_as_observed_return(
    owned_run, monkeypatch
):
    native_session, persistent_lane = native_modules(monkeypatch)

    root, _, _ = owned_run
    process = SimpleNamespace(pid=900444, returncode=None, poll=lambda: None)
    cleanup = []

    class FakeTerminal:
        def __init__(self, *args, **kwargs):
            self.process = process

        def close(self):
            cleanup.append("closed")
            process.returncode = 9

    monkeypatch.setattr(native_session, "Terminal", FakeTerminal)
    monkeypatch.setattr(persistent_lane, "run_terminal", lambda *args, **kwargs: 0)
    monkeypatch.setattr(lane_agent, "_started", lambda _pid: "fixture-start")
    assert hosted(root) == 0
    assert cleanup == ["closed"]
    (folder,) = invocations(root)
    receipt = read(folder / "terminal.json")
    assert receipt["state"] == "child-unconfirmed"
    assert receipt["child_returncode"] is None and receipt["launch_to_return_ns"] is None
    assert receipt["wrapper_returncode"] == 0
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 0


def native_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    real_popen = subprocess.Popen

    def no_hosted_child(argv, *args, **kwargs):
        assert "inert-hosted-fixture" not in str(argv), "hosted mock failed to intercept"
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", no_hosted_child)
    return importlib.import_module("native_session"), importlib.import_module("persistent_lane")


def test_cleanup_status_cannot_replace_already_observed_child_return(owned_run, monkeypatch):
    native_session, persistent_lane = native_modules(monkeypatch)
    root, _, _ = owned_run
    process = SimpleNamespace(pid=900445, returncode=None)
    process.poll = lambda: process.returncode

    class FakeTerminal:
        def __init__(self, *args, **kwargs):
            self.process = process

        def close(self):
            process.returncode = 13

    def observed_return(*args, **kwargs):
        process.returncode = 7
        return 7

    monkeypatch.setattr(native_session, "Terminal", FakeTerminal)
    monkeypatch.setattr(persistent_lane, "run_terminal", observed_return)
    monkeypatch.setattr(lane_agent, "_started", lambda _pid: "fixture-start")
    assert hosted(root) == 7
    (folder,) = invocations(root)
    receipt = read(folder / "terminal.json")
    assert receipt["state"] == "child-exited"
    assert receipt["child_returncode"] == 7
    assert receipt["wrapper_returncode"] == 7
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 7
