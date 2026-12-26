"""Race at lifecycle terminal lock; all process and signal boundaries are inert."""

import json
import subprocess
from contextlib import contextmanager

import pytest

from harness import lane_watchdog, run_lifecycle, run_record, seat_supervisor

OLD = {"pid": 900101, "started": "old-fixture"}
NEW = {"pid": 900102, "started": "replacement-fixture"}
CODER = {"pid": 900103, "started": "coder-fixture"}


def receipt(identity):
    return {
        "schema": "factory-worker-process/1",
        "slot": "validator",
        "status": "running",
        "worker": identity,
        "wrapper": {"pid": 900100, "started": "wrapper-fixture"},
    }


class EndObservation(Exception):
    """Bound the pure watcher if it reaches another poll."""


@pytest.mark.parametrize("case", ["current", "replaced", "unverified"])
def test_validator_exit_cannot_retire_a_replacement_generation(tmp_path, monkeypatch, case):
    root = tmp_path / "run"
    root.mkdir()
    path = root / "validator-process.json"
    path.write_text(json.dumps(receipt(OLD)))
    doc = {"run_id": "run"}
    retired = []
    signals = []
    locks = []
    table = {CODER["pid"]: {**CODER, "ppid": 1, "state": "S", "cpu": "0:00.00"}}

    def fake_snapshot():
        return dict(table)

    @contextmanager
    def lifecycle_lock(*args, **kwargs):
        locks.append((args, kwargs))
        if case == "replaced":
            path.write_text(json.dumps(receipt(NEW)))
            table[NEW["pid"]] = {**NEW, "ppid": 1, "state": "S", "cpu": "0:00.00"}
        elif case == "unverified":
            path.write_text(json.dumps(receipt({"pid": NEW["pid"], "started": ""})))
        yield

    def stop_poll(_seconds):
        raise EndObservation

    def deny_external(*args, **kwargs):
        signals.append((args, kwargs))
        raise AssertionError("fixture attempted an actual process or provider operation")

    monkeypatch.setattr(run_record, "load", lambda *_: (root, doc))
    monkeypatch.setattr(seat_supervisor, "kickoff_validator", lambda *_: False)
    monkeypatch.setattr(lane_watchdog, "process_snapshot", fake_snapshot)
    monkeypatch.setattr(
        run_lifecycle, "_owned", lambda *_: [CODER] if case == "current" else [CODER, NEW]
    )
    monkeypatch.setattr(run_lifecycle, "_retire", lambda *args: retired.append(args))
    monkeypatch.setattr(run_lifecycle, "run_storage_lock", lifecycle_lock)
    monkeypatch.setattr(run_lifecycle, "_orchestrator_watch", lambda *_: None)
    monkeypatch.setattr(
        run_lifecycle, "_tmux", lambda *_: subprocess.CompletedProcess([], 0, "", "")
    )
    monkeypatch.setattr(run_lifecycle, "green", lambda *_: None)
    monkeypatch.setattr(run_lifecycle.time, "sleep", stop_poll)
    monkeypatch.setattr(lane_watchdog, "signal_identity", deny_external)
    monkeypatch.setattr(subprocess, "run", deny_external)
    try:
        run_lifecycle.watch(root, interval=0.01, ci_interval=100)
    except EndObservation:
        pass
    assert not signals
    terminal = root / run_lifecycle.TERMINAL
    assert locks, "fixture must reach the lifecycle admission boundary"
    if case == "current":
        assert terminal.is_file() and retired
        assert json.loads(terminal.read_text())["reason"] == "validator-exited"
    else:
        assert not terminal.exists()
        assert retired == []
