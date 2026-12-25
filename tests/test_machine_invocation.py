"""Machine observations are non-authoritative and never fabricate meters."""
from __future__ import annotations

import hashlib
import json
import sys

import pytest

from harness import lane_agent, machine_invocation, validate_candidate
from tests.test_validation_failure_paths import task as _task

task = _task


def _run(root, rc=0):
    return lane_agent.run_lane(
        [sys.executable, "-c", f"import time; time.sleep(.01); raise SystemExit({rc})"],
        slot="coder", log=root / "lane.log", exits=root / "exits.jsonl", run_root=root)


def _phases(root):
    directories = sorted((root / "machine-invocations").iterdir())
    return [{p.stem: json.loads(p.read_bytes()) for p in d.glob("*.json")} for d in directories]


def test_actual_inert_child_and_restart_separate_observations(task):
    _, root, _, _ = task
    assert _run(root) == 0
    assert _run(root, 7) == 7
    phases = _phases(root)
    assert len(phases) == 2
    assert len({p["begin"]["invocation_id"] for p in phases}) == 2
    assert {p["terminal"]["wrapper_returncode"] for p in phases} == {0, 7}
    for p in phases:
        assert set(p) == {"begin", "terminal"} or set(p) == {"begin", "running", "terminal"}
        end = p["terminal"]
        assert end["child_returncode"] == end["wrapper_returncode"]
        assert end["launch_to_return_ns"] > 0
        assert end["authority"] == "none"
        assert all(end[k] is None for k in (
            "input_tokens", "output_tokens", "cost_microusd", "cpu_seconds", "person_hours",
            "generation", "artifact_commit", "artifact_tree"))


def test_symlink_observation_does_not_change_exit(task, tmp_path):
    _, root, _, _ = task
    target = tmp_path / "elsewhere"
    target.mkdir()
    (root / "machine-invocations").symlink_to(target)
    assert _run(root, 3) == 3
    assert list(target.iterdir()) == []
    assert b"machine-invocation-unavailable" in (root / "lane.log").read_bytes()


def test_open_and_no_duplicate_or_identity_change(task):
    _, root, _, _ = task
    i = machine_invocation.Invocation(root, "tester")
    begin = root / "machine-invocations" / i.invocation_id / "begin.json"
    saved = begin.read_bytes()
    assert not (begin.parent / "terminal.json").exists()
    (root / "TASK.md").write_text("changed fixture")
    with pytest.raises(ValueError):
        i.finish(child_created=False, child_returncode=None, wrapper_returncode=127,
                 stopped=False, end_ns=i.start_ns + 1, end_at=machine_invocation.wall_now())
    assert begin.read_bytes() == saved
    assert not (begin.parent / "terminal.json").exists()


def test_launch_failure_terminal_no_machine_time(task):
    _, root, _, _ = task
    i = machine_invocation.Invocation(root, "tester")
    i.finish(child_created=False, child_returncode=None, wrapper_returncode=127,
             stopped=False, end_ns=i.start_ns + 1, end_at=machine_invocation.wall_now())
    end = _phases(root)[0]["terminal"]
    assert end["state"] == "launch-failed"
    assert end["launch_to_return_ns"] is None
    with pytest.raises(ValueError):
        i.finish(child_created=False, child_returncode=None, wrapper_returncode=127,
                 stopped=False, end_ns=i.start_ns + 2, end_at=machine_invocation.wall_now())


def test_validation_actual_artifact_not_acceptance(task):
    runs, root, repository, commit = task
    rc, path = validate_candidate.validate(runs, "task", repository, commit, [
        sys.executable, "-c", "assert open('value.txt').read() == 'actual content\\n'"])
    assert rc == 0
    doc = json.loads((path / "result.json").read_bytes())
    o = doc["machine_observation"]
    assert o["artifact_commit"] == commit
    assert o["artifact_tree"] == doc["candidate"]["tree"]
    assert o["invocation_id"] == path.name
    assert o["metadata_sha256"] == hashlib.sha256((root / "harness.json").read_bytes()).hexdigest()
    assert o["acceptance"] == doc["acceptance"] == "not-evaluated"
    assert o["linked_machine_invocation_id"] is None
    assert o["elapsed_ns"] > 0


def test_receipt_begin_setup_is_not_child_elapsed(task, monkeypatch):
    _, root, _, _ = task
    clock = [1_000_000_000]
    real_init = lane_agent.machine_invocation.Invocation.__init__

    def delayed_begin(self, *args):
        real_init(self, *args)
        clock[0] += 9_000_000_000

    monkeypatch.setattr(machine_invocation.time, "monotonic_ns", lambda: clock[0])
    monkeypatch.setattr(lane_agent.machine_invocation.Invocation, "__init__", delayed_begin)
    assert _run(root) == 0
    assert _phases(root)[0]["terminal"]["launch_to_return_ns"] == 0


def _mock_hosted(task, monkeypatch, constructor, drive):
    import native_session
    import persistent_lane
    import seat_trust

    _, root, _, _ = task
    prompt = root / "prompt.txt"
    prompt.write_text("inert fixture")
    monkeypatch.delenv("FACTORY_SEAT_TRUST", raising=False)
    monkeypatch.setattr(seat_trust, "enabled", lambda _: False)

    def plan(*args, **kwargs):
        return native_session.Plan(
            (sys.executable,), "fixture-session", False, root / "journal.jsonl",
            kwargs["launcher"])

    monkeypatch.setattr(native_session, "plan", plan)
    monkeypatch.setattr(native_session, "Terminal", constructor)
    monkeypatch.setattr(persistent_lane, "run_terminal", drive)
    monkeypatch.setattr(persistent_lane, "retained", lambda *args: {})
    return lane_agent.run_lane(
        [sys.executable], slot="coder", log=root / "lane.log", exits=root / "exits.jsonl",
        run_root=root, prompt=prompt, session_file=root / "session", persistent=True,
        session_agent="claude-ollama")


def test_hosted_constructor_failure_is_unconfirmed(task, monkeypatch):
    attempted = []

    def constructor(*args, **kwargs):
        attempted.append("fixture post-spawn marker")
        raise OSError("synthetic terminal setup failed")

    def never_drive(*args, **kwargs):
        pytest.fail("unreturned terminal cannot drive")

    assert _mock_hosted(task, monkeypatch, constructor, never_drive) == 127
    assert attempted == ["fixture post-spawn marker"]
    # The fixture is a native controlling-terminal seat, not a nonnative
    # subprocess. No sidecar can honestly bind its prelaunch run identity.
    root = task[1]
    assert not (root / "machine-invocations").exists()
    assert b"machine-invocation-unavailable" in (root / "lane.log").read_bytes()
    exits = [json.loads(line) for line in (root / "exits.jsonl").read_text().splitlines()]
    assert len(exits) == 1 and exits[0]["rc"] == 127


def test_hosted_cleanup_does_not_backdate_child_status(task, monkeypatch):
    cleaned = []

    class Process:
        pid = 99999
        returncode = None

        def poll(self):
            return self.returncode

    class Terminal:
        def __init__(self, *args, **kwargs):
            self.process = Process()

        def close(self):
            self.process.returncode = 17
            cleaned.append(self.process.returncode)

    monkeypatch.setattr(lane_agent, "_started", lambda _: "fixture-owned-start")
    assert _mock_hosted(task, monkeypatch, Terminal, lambda *a, **kw: 0) == 0
    assert cleaned == [17]
    root = task[1]
    assert not (root / "machine-invocations").exists()
    assert b"machine-invocation-unavailable" in (root / "lane.log").read_bytes()
    exits = [json.loads(line) for line in (root / "exits.jsonl").read_text().splitlines()]
    assert len(exits) == 1 and exits[0]["rc"] == 0


def test_hosted_known_return_survives_cleanup(task, monkeypatch):
    cleaned = []

    class Process:
        pid = 99999
        returncode = None

        def poll(self):
            return self.returncode

    class Terminal:
        def __init__(self, *args, **kwargs):
            self.process = Process()

        def close(self):
            self.process.returncode = 13
            cleaned.append(self.process.returncode)

        def drain(self, *_):
            pass

    def driver(terminal, *args, **kwargs):
        terminal.process.returncode = 7
        return 7

    monkeypatch.setattr(lane_agent, "_started", lambda _: "fixture-owned-start")
    assert _mock_hosted(task, monkeypatch, Terminal, driver) == 7
    assert cleaned == [13]
    root = task[1]
    assert not (root / "machine-invocations").exists()
    assert b"machine-invocation-unavailable" in (root / "lane.log").read_bytes()
    exits = [json.loads(line) for line in (root / "exits.jsonl").read_text().splitlines()]
    assert len(exits) == 1 and exits[0]["rc"] == 7


def test_direct_launch_rejection_remains_known(task):
    _, root, _, _ = task
    assert lane_agent.run_lane(
        [str(root / "absent-fixture-program")], slot="coder",
        log=root / "lane.log", exits=root / "exits.jsonl", run_root=root) == 127
    end = _phases(root)[0]["terminal"]
    assert end["state"] == "launch-failed"
    assert end["child_returncode"] is end["launch_to_return_ns"] is None


def test_validation_identity_setup_not_observed_elapsed(task, monkeypatch):
    runs, _, repository, commit = task
    clock = [100]
    actual = validate_candidate._machine.retained_identity

    def delayed_identity(root):
        clock[0] += 500
        return actual(root)

    monkeypatch.setattr(machine_invocation.time, "monotonic_ns", lambda: clock[0])
    monkeypatch.setattr(validate_candidate._machine, "retained_identity", delayed_identity)
    rc, path = validate_candidate.validate(runs, "task", repository, commit, [
        sys.executable, "-c", "pass"])
    assert rc == 0
    end = json.loads((path / "result.json").read_bytes())["machine_observation"]
    assert end["elapsed_ns"] == 0


@pytest.mark.parametrize("stall_on_call", [1, 2])
def test_optional_identity_read_cannot_stall_validation(task, monkeypatch, stall_on_call):
    import threading

    runs, _, repository, commit = task
    original = validate_candidate._machine.retained_identity
    started, release, finished = (threading.Event() for _ in range(3))
    calls = 0

    def slow_identity(root):
        nonlocal calls
        calls += 1
        if calls != stall_on_call:
            return original(root)
        started.set()
        try:
            release.wait(2)
            return original(root)
        finally:
            finished.set()

    monkeypatch.setattr(validate_candidate._machine, "retained_identity", slow_identity)
    try:
        rc, folder = validate_candidate.validate(runs, "task", repository, commit, [
            sys.executable, "-c", "raise SystemExit(19)"])
        assert started.is_set()
        assert not finished.is_set(), "validation waited for optional identity I/O"
        assert rc == 19
        result = json.loads((folder / "result.json").read_bytes())
        assert result["status"] == "tests-failed"
        assert result["machine_observation_unavailable"] is True
        assert "machine_observation" not in result
    finally:
        release.set()
        if started.is_set():
            assert finished.wait(3)
    assert json.loads((folder / "result.json").read_bytes()) == result
