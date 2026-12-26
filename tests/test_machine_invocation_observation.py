"""Optional receipts do not become process control or elapsed time."""
import json
import signal
import sys
import time

from harness import lane_agent, validate_candidate
from tests.test_validation_failure_paths import task as task


def terminal(root):
    path, = (root / "machine-invocations").glob("*/terminal.json")
    return json.loads(path.read_bytes())

def test_slow_optional_running_receipt_is_not_worker_elapsed_or_readiness(task, monkeypatch):
    _, root, _, _ = task
    real = lane_agent.machine_invocation.Invocation.running
    ready = []
    started = time.monotonic()
    def slow(*args, **kwargs):
        time.sleep(.35)
        return real(*args, **kwargs)
    monkeypatch.setattr(lane_agent.machine_invocation.Invocation, "running", slow)
    rc = lane_agent.run_lane([sys.executable, "-c", "import time; time.sleep(.07)"],
        slot="coder", log=root/"lane.log", exits=root/"exits.jsonl", run_root=root,
        ready=lambda:ready.append(time.monotonic()-started))
    assert rc == 0
    assert ready[0] < .30
    assert terminal(root)["launch_to_return_ns"] < 300_000_000

def test_signal_during_begin_prevents_spawn(task, monkeypatch):
    _, root, _, _ = task
    real = lane_agent.machine_invocation.Invocation.__init__
    def interrupted(*args, **kwargs):
        real(*args, **kwargs)
        signal.raise_signal(signal.SIGTERM)
    monkeypatch.setattr(lane_agent.machine_invocation.Invocation, "__init__", interrupted)
    marker=root/"child-marker"
    rc=lane_agent.run_lane([sys.executable, "-c", f"open({str(marker)!r},'w').close()"],
        slot="coder", log=root/"lane.log", exits=root/"exits.jsonl", run_root=root)
    assert not marker.exists()
    assert rc == 128 + signal.SIGTERM
    end=terminal(root)
    assert end["state"] == "launch-cancelled"
    assert end["child_returncode"] is None and end["launch_to_return_ns"] is None


def test_validation_whole_attempt_and_command_durations_are_separate(task):
    runs, _, repository, commit = task
    rc, result = validate_candidate.validate(runs, "task", repository, commit,
        [sys.executable, "-c", "import time; time.sleep(.01)"])
    assert rc == 0
    observed=json.loads((result/"result.json").read_bytes())["machine_observation"]
    assert 0 < observed["command_elapsed_ns"] <= observed["elapsed_ns"]
    rc, result=validate_candidate.validate(runs, "task", repository, commit,
        [str(repository/"absent-program")])
    assert rc == 127
    observed=json.loads((result/"result.json").read_bytes())["machine_observation"]
    assert observed["elapsed_ns"] > 0 and observed["command_elapsed_ns"] is None


def test_large_valid_task_keeps_observation(task):
    import hashlib
    _, root, _, _ = task
    data=b"synthetic\n"*16000
    (root/"TASK.md").write_bytes(data)
    path=root/"harness.json"
    meta=json.loads(path.read_bytes())
    meta["task_digest"]="sha256:"+hashlib.sha256(data).hexdigest()
    path.write_text(json.dumps(meta))
    assert lane_agent.run_lane([sys.executable,"-c","pass"],slot="coder",
        log=root/"lane.log",exits=root/"exits.jsonl",run_root=root)==0
    assert terminal(root)["task_digest"]==meta["task_digest"]


def test_stalled_publication_leaves_durable_exit_and_open_observation(task, monkeypatch):
    import threading
    _, root, _, _ = task
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    real = lane_agent.machine_invocation.Invocation.running

    def delayed(*args, **kwargs):
        entered.set()
        try:
            assert release.wait(5), "test-owned writer release absent"
            return real(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(lane_agent.machine_invocation.Invocation, "running", delayed)
    try:
        rc = lane_agent.run_lane([sys.executable, "-c", "import time; time.sleep(.02)"],
            slot="coder", log=root/"lane.log", exits=root/"exits.jsonl", run_root=root)
        assert entered.is_set() and rc == 0
        assert (root/"exits.jsonl").is_file()
        assert b"machine-invocation-unavailable" in (root/"lane.log").read_bytes()
        assert not list((root/"machine-invocations").glob("*/terminal.json"))
    finally:
        release.set()
        if entered.is_set():
            assert finished.wait(5), "test-owned writer did not retire"


def test_already_returned_child_does_not_publish_running(task, monkeypatch):
    import os
    _, root, _, _ = task
    actual_started = lane_agent._started

    def delayed_identity(pid):
        value = actual_started(pid)
        if pid != os.getpid():
            # Capture real identity first; ensure this fixture child has time to
            # exit before mandatory registration completes and polls it.
            time.sleep(.2)
        return value

    monkeypatch.setattr(lane_agent, "_started", delayed_identity)
    rc = lane_agent.run_lane([sys.executable, "-c", "import time; time.sleep(.05)"],
        slot="coder", log=root/"lane.log", exits=root/"exits.jsonl", run_root=root)
    assert rc == 0
    assert (root/"coder-process.json").is_file() and (root/"exits.jsonl").is_file()
    assert not list((root/"machine-invocations").glob("*/running.json"))
    end = terminal(root)
    assert end["state"] == "child-exited-unregistered"
    assert end["child_returncode"] == 0 and end["launch_to_return_ns"] > 0


def test_running_timestamp_precedes_readiness_callback(task):
    _, root, _, _ = task
    ready_at = []

    def ready():
        ready_at.append(lane_agent.machine_invocation.wall_now())
        time.sleep(.08)

    rc = lane_agent.run_lane([sys.executable, "-c", "import time; time.sleep(.15)"],
        slot="coder", log=root/"lane.log", exits=root/"exits.jsonl", run_root=root, ready=ready)
    assert rc == 0 and len(ready_at) == 1
    path, = (root/"machine-invocations").glob("*/running.json")
    observed = json.loads(path.read_bytes())
    assert observed["at"] <= ready_at[0] <= terminal(root)["at"]
