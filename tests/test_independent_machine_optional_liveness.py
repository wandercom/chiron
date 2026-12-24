"""Independent optional machine I/O liveness with bounded synthetic stalls."""

import importlib
import json
import sys
import threading
from pathlib import Path

from tests.test_independent_machine_invocation import invocations, lane, read, rows
from tests.test_independent_machine_invocation import owned_run as _owned_run

owned_run = _owned_run


def module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    return importlib.import_module("machine_invocation")


def test_abandoned_begin_cannot_block_ready_or_acquire_running_terminal(owned_run, monkeypatch):
    root, _, _ = owned_run
    mod = module(monkeypatch)
    real_write = mod._write_once
    entered = threading.Event()
    released = threading.Event()
    finished = threading.Event()
    phases = []
    ready = []

    def slow_begin(fd, name, raw):
        phases.append(name)
        if name == "begin.json":
            entered.set()
            released.wait(2.0)
            try:
                return real_write(fd, name, raw)
            finally:
                finished.set()
        return real_write(fd, name, raw)

    monkeypatch.setattr(mod, "_write_once", slow_begin)
    try:
        assert (
            lane(
                root,
                [sys.executable, "-c", "import time; time.sleep(.2); raise SystemExit(17)"],
                ready=lambda: ready.append(not finished.is_set()),
            )
            == 17
        )
        assert entered.is_set()
        assert ready == [True], "ready waited for optional begin writer"
        assert not finished.is_set(), "wrapper waited for abandoned begin I/O"
        assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 17
        assert "machine-invocation-unavailable" in (root / "coder-lane.log").read_text()
    finally:
        released.set()
        finished.wait(3)
    assert finished.is_set()
    assert phases == ["begin.json"]
    for folder in invocations(root):
        assert not (folder / "running.json").exists()
        assert not (folder / "terminal.json").exists()


def test_terminal_io_cannot_hold_wrapper_or_contaminate_replacement(owned_run, monkeypatch):
    root, _, _ = owned_run
    mod = module(monkeypatch)
    real_write = mod._write_once
    entered = threading.Event()
    released = threading.Event()
    finished = threading.Event()
    captured = []
    old_journal = []

    def slow_first_terminal(fd, name, raw):
        if name == "terminal.json" and not captured:
            captured.append(json.loads(raw))
            old_journal.append(rows(root / "coder-exits.jsonl")[-1]["rc"])
            entered.set()
            released.wait(3.0)
            try:
                return real_write(fd, name, raw)
            finally:
                finished.set()
        return real_write(fd, name, raw)

    monkeypatch.setattr(mod, "_write_once", slow_first_terminal)
    try:
        assert (
            lane(root, [sys.executable, "-c", "import time; time.sleep(.2); raise SystemExit(19)"])
            == 19
        )
        assert entered.is_set() and old_journal == [19]
        assert not finished.is_set(), (
            "wrapper waited for optional terminal writer after exit journal"
        )
        assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 19
        assert "machine-invocation-unavailable" in (root / "coder-lane.log").read_text()
        old_id = captured[0]["invocation_id"]
        old = (root / "machine-invocations") / old_id
        assert not (old / "terminal.json").exists()
        assert (
            lane(root, [sys.executable, "-c", "import time; time.sleep(.2); raise SystemExit(23)"])
            == 23
        )
        assert not finished.is_set(), (
            "replacement did not complete while old optional writer stalled"
        )
        assert [r["rc"] for r in rows(root / "coder-exits.jsonl")] == [19, 23]
        (new,) = [folder for folder in invocations(root) if folder.name != old_id]
        successor = read(new / "terminal.json")
        assert successor["child_returncode"] == 23
        assert successor["invocation_id"] == new.name
    finally:
        released.set()
        finished.wait(4)
    assert finished.is_set()
    if (old / "terminal.json").exists():
        assert read(old / "terminal.json") == captured[0]
        assert captured[0]["child_returncode"] == 19
    assert read(new / "terminal.json") == successor


def test_timely_optional_publication_keeps_exact_order_and_single_receipts(owned_run, monkeypatch):
    root, _, _ = owned_run
    mod = module(monkeypatch)
    real_write = mod._write_once
    phases = []

    def record(fd, name, raw):
        phases.append(name)
        return real_write(fd, name, raw)

    monkeypatch.setattr(mod, "_write_once", record)
    assert lane(root, [sys.executable, "-c", "import time; time.sleep(.4)"]) == 0
    (folder,) = invocations(root)
    assert phases == ["begin.json", "running.json", "terminal.json"]
    begin, running, terminal = [
        read(folder / f"{name}.json") for name in ("begin", "running", "terminal")
    ]
    assert (
        begin["invocation_id"]
        == running["invocation_id"]
        == terminal["invocation_id"]
        == folder.name
    )
    assert begin["at"] <= running["at"] <= terminal["at"]
    assert terminal["child_returncode"] == 0
    assert terminal["authority"] == "none"


def test_unavailable_marker_stall_cannot_hold_authoritative_exit(owned_run, monkeypatch):
    from harness import lane_agent

    root, _, _ = owned_run
    foreign = root / "foreign"
    foreign.mkdir()
    (root / "machine-invocations").symlink_to(foreign, target_is_directory=True)
    original = lane_agent._append
    entered = threading.Event()
    released = threading.Event()
    done = threading.Event()
    journal = []

    def slow_marker(path, raw):
        if raw == b"machine-invocation-unavailable\n":
            journal.append((root / "coder-exits.jsonl").exists())
            entered.set()
            released.wait(2.0)
            try:
                return original(path, raw)
            finally:
                done.set()
        return original(path, raw)

    monkeypatch.setattr(lane_agent, "_append", slow_marker)
    try:
        assert lane(root, [sys.executable, "-c", "raise SystemExit(19)"]) == 19
        assert entered.is_set()
        assert not done.is_set(), "ordinary exit waited for optional marker"
        assert journal == [True]
        assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 19
        assert not list(foreign.iterdir())
    finally:
        released.set()
        if entered.is_set():
            done.wait(3)
