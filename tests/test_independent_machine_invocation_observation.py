"""Independent capture-oracle refinements. Every executable is a local inert fixture."""

import hashlib
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import run_record, validate_candidate
from tests.test_independent_machine_invocation import invocations, lane, read, rows
from tests.test_independent_machine_invocation import owned_run as _owned_run
from tests.test_independent_machine_invocation_boundaries import native_modules

owned_run = _owned_run
SESSION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def test_persistent_driver_observes_first_terminal_poll_before_final_drain(tmp_path, monkeypatch):
    native, driver = native_modules(monkeypatch)
    seen = []
    (tmp_path / "validator-process.json").write_text(
        json.dumps(
            {
                "schema": "factory-worker-process/1",
                "slot": "validator",
                "status": "running",
                "worker": {"pid": 9001},
                "wrapper": {"pid": os.getpid()},
            }
        )
    )

    def poll():
        seen.append("terminal-poll")
        return 0

    def drain(_remember):
        seen.append("drain")

    terminal = SimpleNamespace(
        process=SimpleNamespace(pid=9001, poll=poll, wait=lambda: 0, returncode=0),
        drain=drain,
    )

    class InertSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def bind(self, _address):
            pass

        def listen(self, _limit):
            pass

    monkeypatch.setattr(driver.socket, "socket", lambda *_args: InertSocket())
    monkeypatch.setattr(driver.dash_status, "host_event", lambda *_args: None)
    monkeypatch.setattr(
        native,
        "Journal",
        lambda *_args: SimpleNamespace(
            read=lambda: [{"event": "SessionStart", "session_id": SESSION}],
        ),
    )
    assert (
        driver.run_terminal(
            terminal,
            root=tmp_path,
            slot="validator",
            agent="claude",
            prompt="fixture",
            session_file=tmp_path / "validator-session-id",
            session_id=SESSION,
            journal=tmp_path / "events",
            journal_offset=0,
            launcher={},
            note=lambda _: None,
            on_child_exit=lambda: seen.append("observed"),
        )
        == 0
    )
    first = seen.index("terminal-poll")
    assert seen[first + 1] == "observed"
    assert seen.count("observed") == 1
    assert "drain" in seen[first + 2 :]


def test_pending_sigterm_during_begin_cannot_start_child(owned_run):
    root, _, _ = owned_run
    marker = root / "should-not-exist"
    script = r"""
import signal, sys
from pathlib import Path
from harness import lane_agent
sys.path.insert(0, str(Path.cwd() / "harness"))
import machine_invocation
root=Path(sys.argv[1])
marker=Path(sys.argv[2])
original=machine_invocation.Invocation
def stop_during_begin(*args, **kwargs):
    result=original(*args, **kwargs)
    (root/"signal-delivered").touch()
    signal.raise_signal(signal.SIGTERM)
    return result
machine_invocation.Invocation=stop_during_begin
raise SystemExit(lane_agent.run_lane(
    [sys.executable, '-c', f'from pathlib import Path; Path({str(marker)!r}).touch()'],
    slot='coder',log=root/'coder-lane.log',exits=root/'coder-exits.jsonl',run_root=root))
"""
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", script, str(root), str(marker)],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    assert (root / "signal-delivered").exists(), "fixture must inject signal before launch"
    assert not marker.exists()
    assert result.returncode == 143
    old = rows(root / "coder-exits.jsonl")
    assert len(old) == 1 and old[0]["rc"] == 143
    (folder,) = invocations(root)
    end = read(folder / "terminal.json")
    assert end["state"] == "launch-cancelled"
    assert end["child_returncode"] is None and end["launch_to_return_ns"] is None
    assert end["stopped_by_signal"] is True
    assert not (folder / "running.json").exists()


@pytest.mark.parametrize("launch", [True, False])
def test_validation_command_elapsed_distinct_from_attempt_and_absent_without_launch(
    owned_run, launch
):
    root, repo, doc = owned_run
    wanted = [sys.executable, "-c", "pass"] if launch else [str(root / "nonexistent-test-command")]
    rc, folder = validate_candidate.validate(
        root.parent, root.name, repo, doc["resolved_commit"], wanted
    )
    result = read(folder / "result.json")
    m = result["machine_observation"]
    assert m["acceptance"] == "not-evaluated"
    assert m["elapsed_ns"] >= 0
    if launch:
        assert rc == 0
        assert 0 <= m["command_elapsed_ns"] <= m["elapsed_ns"]
    else:
        assert rc == 127
        assert m["command_elapsed_ns"] is None


def test_large_valid_task_digest_is_not_capped_by_metadata_limit(owned_run):
    root, repo, _ = owned_run
    task = b"fixture task line\n" * 9000
    assert len(task) > 128 * 1024
    big = run_record.create(root.parent, "large", repo, task)
    assert lane(big, [sys.executable, "-c", "import time;time.sleep(.2)"]) == 0
    (folder,) = invocations(big)
    begin = read(folder / "begin.json")
    terminal = read(folder / "terminal.json")
    assert begin["task_digest"] == "sha256:" + hashlib.sha256(task).hexdigest()
    assert terminal["task_digest"] == begin["task_digest"]
    assert terminal["child_returncode"] == 0


def test_nonpersistent_lane_launcher_has_exact_run_root(tmp_path):
    from tests.test_harness_scripts import METERED_CAPS, _ollama_stub, record_passing_qualification
    from tests.test_lane_controls import Lanes

    lanes = Lanes(tmp_path, budget="50")
    _ollama_stub(lanes.stub, available=True)
    record_passing_qualification(lanes.root.parent, "coder", "codex-ollama", "glm-test:cloud")
    result = lanes.lane(
        "coder",
        "--agent",
        "codex-ollama",
        "--model",
        "glm-test:cloud",
        *METERED_CAPS,
        "--wall-cap-minutes",
        "60",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    (line,) = lanes.windows("coder")
    assert "lane_agent.py run" in line
    assert "--run-root" in line
    assert str(lanes.root.resolve()) in line.split("--run-root", 1)[1].split(" -- ", 1)[0]


def test_optional_running_receipt_is_not_readiness_gate(owned_run, monkeypatch):
    import time

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    machine_invocation = importlib.import_module("machine_invocation")

    root, _, _ = owned_run
    events = []
    running = machine_invocation.Invocation.running

    def slow_running(self, receipt):
        events.append("running-publication-start")
        time.sleep(0.3)
        outcome = running(self, receipt)
        events.append("running-publication-end")
        return outcome

    def ready():
        events.append("ready")

    monkeypatch.setattr(machine_invocation.Invocation, "running", slow_running)
    assert lane(root, [sys.executable, "-c", "import time;time.sleep(.6)"], ready=ready) == 0
    assert "ready" in events
    assert "running-publication-start" in events
    assert events.index("ready") < events.index("running-publication-start")
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 0


@pytest.mark.parametrize("sandbox", ["on", "off"])
def test_nonpersistent_resume_wrapper_has_exact_run_root(tmp_path, sandbox):
    from tests.test_harness_scripts import (
        test_ollama_exec_answer_resumes_exact_questioning_thread_even_when_blocked,
    )

    test_ollama_exec_answer_resumes_exact_questioning_thread_even_when_blocked(tmp_path, sandbox)
    trace = (tmp_path / "tmux.log").read_text()
    rows = [row for row in trace.splitlines() if "respawn-pane" in row and "lane_agent.py" in row]
    assert len(rows) == 1
    line = rows[0]
    assert "--run-root" in line
    root = str((tmp_path / ".factory/runs/r1").resolve())
    assert root in line.split("--run-root", 1)[1].split(" -- ", 1)[0]


def test_validation_command_duration_excludes_observation_metadata_setup(owned_run, monkeypatch):
    import time

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    machine_invocation = importlib.import_module("machine_invocation")

    root, repo, doc = owned_run
    wanted = [sys.executable, "-c", "pass"]
    clock = [100]
    launches = []
    ends = []
    identity = machine_invocation.retained_identity
    popen = subprocess.Popen

    def slow_identity(*args, **kwargs):
        clock[0] += 1000
        return identity(*args, **kwargs)

    def record_command(argv, *args, **kwargs):
        child = popen(argv, *args, **kwargs)
        if list(argv) == wanted:
            launches.append(clock[0])
            real_wait = child.wait

            def wait(*args, **kwargs):
                rc = real_wait(*args, **kwargs)
                if not ends:
                    clock[0] += 20
                    ends.append(clock[0])
                return rc

            child.wait = wait
        return child

    monkeypatch.setattr(machine_invocation, "retained_identity", slow_identity)
    monkeypatch.setattr(time, "monotonic_ns", lambda: clock[0])
    monkeypatch.setattr(subprocess, "Popen", record_command)
    rc, folder = validate_candidate.validate(
        root.parent, root.name, repo, doc["resolved_commit"], wanted
    )
    assert rc == 0
    assert launches and ends
    m = read(folder / "result.json")["machine_observation"]
    assert m["command_elapsed_ns"] == ends[0] - launches[0] == 20
    assert m["elapsed_ns"] >= m["command_elapsed_ns"]


def test_actual_inert_child_observation_not_serialized_behind_slow_writer(owned_run, monkeypatch):
    import threading
    import time

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    module = importlib.import_module("machine_invocation")
    root, _, _ = owned_run
    command = [sys.executable, "-c", "import time;time.sleep(.35)"]
    real_popen = subprocess.Popen
    real_running = module.Invocation.running
    child_returned = threading.Event()
    writer_started = threading.Event()
    events = []
    launch_ns = []
    returned_ns = []

    def popen(argv, *args, **kwargs):
        if list(argv) != command:
            return real_popen(argv, *args, **kwargs)
        launch_ns.append(time.monotonic_ns())
        child = real_popen(argv, *args, **kwargs)
        wait = child.wait

        def observe_wait(*args, **kwargs):
            code = wait(*args, **kwargs)
            if not returned_ns:
                returned_ns.append(time.monotonic_ns())
                events.append("child-observed")
                child_returned.set()
            return code

        child.wait = observe_wait
        return child

    def slow_running(self, receipt):
        events.append("writer-start")
        writer_started.set()
        child_returned.wait(1.0)  # bounded even on broken synchronous baseline
        time.sleep(0.15)
        result = real_running(self, receipt)
        events.append("writer-end")
        return result

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(module.Invocation, "running", slow_running)
    assert lane(root, command, ready=lambda: events.append("ready")) == 0
    assert writer_started.is_set() and child_returned.is_set()
    assert events.index("ready") < events.index("writer-start")
    assert events.index("child-observed") < events.index("writer-end")
    (folder,) = invocations(root)
    terminal = read(folder / "terminal.json")
    assert terminal["child_returncode"] == 0
    assert terminal["launch_to_return_ns"] is not None
    assert terminal["launch_to_return_ns"] <= returned_ns[0] - launch_ns[0] + 100_000_000


def test_writer_timeout_leaves_open_not_concurrent_terminal_publication(owned_run, monkeypatch):
    import threading

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    module = importlib.import_module("machine_invocation")
    root, _, _ = owned_run
    real_running = module.Invocation.running
    entered = threading.Event()
    released = threading.Event()
    end = threading.Event()

    def delayed(self, receipt):
        entered.set()
        released.wait(1.5)  # old synchronous baseline also bounded
        try:
            return real_running(self, receipt)
        finally:
            end.set()

    monkeypatch.setattr(module.Invocation, "running", delayed)
    try:
        assert lane(root, [sys.executable, "-c", "import time;time.sleep(.35)"]) == 0
        assert entered.is_set()
        assert not end.is_set(), "ordinary worker outcome waited for optional writer"
        (folder,) = invocations(root)
        assert not (folder / "terminal.json").exists()
        assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 0
        assert "machine-invocation-unavailable" in (root / "coder-lane.log").read_text()
    finally:
        released.set()
        end.wait(2)
    assert not (folder / "terminal.json").exists()
