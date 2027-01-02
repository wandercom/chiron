"""One optional elapsed time limit shared across Factory launches and checks."""

import datetime as dt
import json
import shutil
import subprocess
import sys
import threading
import time

import pytest

from factory_runtime import host_git
from harness import (
    dash_admission,
    dash_client,
    inbox_wake,
    lane_watchdog,
    run_lifecycle,
    run_record,
    validate_candidate,
)
from tests.fixture_environment import establish_fixture_environment, fixture_environment
from tests.test_dash_admission import lab as lab
from tests.test_harness_scripts import METERED_CAPS, _ollama_stub
from tests.test_lane_controls import Lanes
from tests.test_lane_message import answer, lane_fixture
from tests.test_validation_failure_paths import task as task

PAST = "2000-01-01T00:00:00+00:00"


def set_deadline(root, value):
    path = root / "harness.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "deadline_at": value}))


def expire_when_tmux_runs(stub, root, action):
    """Spend the run's time inside preparation: the first such tmux call moves the deadline."""
    set_deadline(root, (run_record.utc_now() + dt.timedelta(hours=1)).isoformat())
    script = stub.parent / "expire.py"
    script.write_text(
        "import json, pathlib\n"
        f"path = pathlib.Path({str(root / 'harness.json')!r})\n"
        f"doc = {{**json.loads(path.read_text()), 'deadline_at': {PAST!r}}}\n"
        "path.write_text(json.dumps(doc))\n")
    tmux = stub / "tmux"
    head, _, rest = tmux.read_text().partition("\n")
    hook = f'case " $* " in *" {action} "*) "{sys.executable}" "{script}" ;; esac'
    tmux.write_text(f"{head}\n{hook}\n{rest}")


def test_run_limit_survives_failed_start_and_resume(task, tmp_path, monkeypatch):
    runs, _, repo, _ = task
    command = [sys.executable, "-m", "factory_runtime.cli", "run", "timed", "brief",
               "--repo", str(repo), "--runs", str(runs), "--max-minutes", "17"]
    # Stop before any real provider launches. The original run record must survive the retry.
    env = fixture_environment(tmp_path, overrides={
        "FACTORY_TMUX": str(tmp_path / "missing"), "FACTORY_OTEL": "off"})
    establish_fixture_environment(monkeypatch, env)
    denied = subprocess.run(command, env=env, text=True, capture_output=True)
    assert denied.returncode != 0 and "FACTORY_TMUX" in denied.stderr, denied.stderr
    root, doc = run_record.load(runs, "timed")
    end = dt.datetime.fromisoformat(doc["created_at"]) + dt.timedelta(minutes=17)
    assert doc["deadline_at"] == end.isoformat()
    assert doc["deadline_at"] in run_record.status_summary(root, doc)
    monkeypatch.setattr(run_record, "utc_now", lambda: end)
    for seat in ("", "orchestrator"):
        with pytest.raises(ValueError, match="time limit"):
            run_record.start(runs, "timed", only=seat)
    with pytest.raises(ValueError, match="time limit"):
        run_record.context(runs, "timed", with_agent_bin=True)
    assert run_record.load(runs, "timed")[1] == doc


def test_expiry_refuses_validation_and_publication_before_the_next_poll(task, monkeypatch):
    runs, _, repo, commit = task
    root = run_record.create(runs, "timed", repo, b"brief", max_minutes=1)
    _, doc = run_record.load(runs, "timed")
    end = dt.datetime.fromisoformat(doc["deadline_at"])
    monkeypatch.setattr(run_record, "utc_now", lambda: end)
    monkeypatch.setattr(run_record, "github_command", lambda *_: pytest.fail("contacted GitHub"))
    with pytest.raises(ValueError, match="time limit"):
        validate_candidate.validate(runs, "timed", repo, commit, ["true"])
    assert not (root / "validation").exists()
    with pytest.raises(ValueError, match="time limit"):
        run_record.publish_pr(runs, "timed", repo, commit, "create", title="Test",
                              body_file=root / "TASK.md", head="feature", github_repo="o/r")


def test_expiry_while_preparing_a_publication_reaches_no_github(task, monkeypatch):
    runs, _, repo, commit = task
    root = run_record.create(runs, "timed", repo, b"brief", max_minutes=1)
    _, doc = run_record.load(runs, "timed")
    end = dt.datetime.fromisoformat(doc["deadline_at"])
    git, prepared = host_git.run_host_git, []

    def slow_git(*args, **kwargs):
        prepared.append(args)
        monkeypatch.setattr(run_record, "utc_now", lambda: end)
        return git(*args, **kwargs)

    monkeypatch.setattr(run_record, "utc_now", lambda: end - dt.timedelta(seconds=1))
    monkeypatch.setattr(host_git, "run_host_git", slow_git)
    monkeypatch.setattr(run_record, "github_command", lambda *_: pytest.fail("contacted GitHub"))
    with pytest.raises(ValueError, match="time limit"):
        run_record.publish_pr(runs, "timed", repo, commit, "create", title="Test",
                              body_file=root / "TASK.md", head="feature", github_repo="o/r")
    assert prepared


def test_expiry_during_author_preparation_reserves_nothing(tmp_path):
    lanes = Lanes(tmp_path, budget="50")
    _ollama_stub(lanes.stub, available=True)
    expire_when_tmux_runs(lanes.stub, lanes.root, "list-windows")
    refused = lanes.lane("coder", "--agent", "codex-ollama", "--model", "glm-test:cloud",
                         *METERED_CAPS)
    assert refused.returncode == 70 and "time limit" in refused.stderr, refused.stderr
    assert not (lanes.root / "budget-reservations.jsonl").exists()
    assert lanes.windows("coder") == []


def test_expiry_after_author_preparation_opens_no_window(tmp_path):
    lanes = Lanes(tmp_path)
    # Closing the previous round's window is the last step before the new one opens.
    expire_when_tmux_runs(lanes.stub, lanes.root, "kill-window")
    refused = lanes.lane("coder", env={"TMUX_STUB_WINDOWS": "coder 1"})
    assert refused.returncode == 70 and "time limit" in refused.stderr, refused.stderr
    assert "kill-window" in lanes.tmux_log.read_text()
    assert lanes.windows("coder") == []
    rows = (lanes.root / "tmux-lanes/coder-launch.jsonl").read_text().splitlines()
    assert json.loads(rows[-1])["status"] == "launch-failed"


@pytest.mark.parametrize("window", ["present", "gone"])
def test_expiry_before_a_message_resumes_its_author_starts_nothing(tmp_path, window):
    from harness.lane_dialogue import record_question

    operator, root, env, log = lane_fixture(tmp_path)
    if window == "gone":
        env["TMUX_STUB_WINDOWS"] = "validator"
    expire_when_tmux_runs(tmp_path / "factory-bin", root, "list-windows")
    question, _ = record_question(root, "tester", "Is cancellation idempotent?")
    reply = tmp_path / "answer.txt"
    reply.write_text("Yes.\n")
    refused = answer(operator, root, env, "tester", "--question-id",
                     str(question["question_id"]), "--answer-file", str(reply),
                     "--basis", "task requirement R-4", "--authority", "task-specification")
    assert refused.returncode == 70 and "time limit" in refused.stderr, refused.stderr
    assert "NOT delivered" in refused.stderr
    commands = log.read_text() if log.exists() else ""
    assert "respawn-pane" not in commands and "new-window" not in commands


def test_expiry_between_coordinators_unwinds_the_partial_start(lab, monkeypatch):
    lab.create(required=False, max_minutes=1)
    end = dt.datetime.fromisoformat(run_record.load(lab.root.parent, "trial")[1]["deadline_at"])
    lab.launch = lambda: monkeypatch.setattr(run_record, "utc_now", lambda: end)
    with pytest.raises(ValueError, match="time limit"):
        lab.start()
    assert lab.launches == ["validator"]
    assert "kill-session" in lab.observations and not lab.watchers


@pytest.mark.parametrize("phase", ["identity", "claim"])
def test_expiry_during_dash_admission_claims_no_task(lab, monkeypatch, phase):
    lab.create(max_minutes=1)
    lab.stores = {"robot-a": {}, "robot-b": {}}
    before = lab.snapshot()
    end = dt.datetime.fromisoformat(run_record.load(lab.root.parent, "trial")[1]["deadline_at"])
    clock, monotonic, elapsed = end - dt.timedelta(seconds=5), time.monotonic, 0.0
    monkeypatch.setattr(run_record, "utc_now", lambda: clock)
    monkeypatch.setattr(time, "monotonic", lambda: monotonic() + elapsed)
    verify = dash_client.Dash.verify

    def expire(_result):
        nonlocal clock
        clock = end

    def late(session, **options):
        nonlocal elapsed
        elapsed = 6.0
        return verify(session, **options)

    if phase == "identity":
        # Only the run's wall clock moves: the eligibility check itself must notice.
        lab.identify = expire
    else:
        # Past every eligibility check, only the session's own time budget can stop the claim.
        monkeypatch.setattr(dash_client.Dash, "verify", late)
    with pytest.raises(dash_admission.DashError):
        lab.start()
    assert lab.identities and not lab.calls and not lab.launches
    assert lab.stores == {"robot-a": {}, "robot-b": {}}
    if phase == "identity":
        assert lab.snapshot() == before, "an unclaimed attempt must stay unspent"


def test_an_empty_kickoff_session_still_ends_at_the_deadline(task, monkeypatch):
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    runs, _, repo, _ = task
    root = run_record.create(runs, "empty", repo, b"brief", max_minutes=10)
    _, doc = run_record.load(runs, "empty")
    run_lifecycle.record_validator_mode(root, "kickoff")
    waiting = threading.Event()
    await_deadline = run_lifecycle._await_deadline

    def entered(*args):
        waiting.set()
        await_deadline(*args)

    monkeypatch.setattr(run_lifecycle, "_await_deadline", entered)
    # No tmux session exists for this run: every seat and lane is already gone.
    watcher = threading.Thread(target=run_lifecycle.watch, args=(root,),
                               kwargs={"interval": 0.05}, daemon=True)
    watcher.start()
    assert waiting.wait(20)
    assert not (root / run_lifecycle.TERMINAL).exists() and not inbox_wake.stopped(root)
    deadline = dt.datetime.fromisoformat(doc["deadline_at"])
    monkeypatch.setattr(run_record, "utc_now", lambda: deadline)
    watcher.join(timeout=20)
    assert not watcher.is_alive()
    record = json.loads((root / run_lifecycle.TERMINAL).read_text())
    assert (record["reason"], record["outcome"], record["teardown"]) == (
        "time-limit", "incomplete", "stopped")
    assert inbox_wake.stopped(root)


def test_the_deadline_stops_a_lane_that_outlived_its_unseen_session(task, monkeypatch):
    """Red when expiry is called stopped while a process the run recorded is still alive."""
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    runs, _, repo, _ = task
    root = run_record.create(runs, "outlived", repo, b"brief", max_minutes=10)
    _, doc = run_record.load(runs, "outlived")
    run_lifecycle.record_validator_mode(root, "kickoff")
    lane, outsider = (subprocess.Popen(["sleep", "300"]) for _ in range(2))
    for process in (lane, outsider):
        threading.Thread(target=process.wait, daemon=True).start()  # leave no zombie
    try:
        table = lane_watchdog.process_snapshot()
        folder = root / "tmux-lanes"
        folder.mkdir(exist_ok=True)
        (folder / "coder-process.json").write_text(json.dumps({
            "schema": "factory-worker-process/1", "slot": "coder",
            "worker": {"pid": lane.pid, "started": table[lane.pid]["started"]}}))
        deadline = dt.datetime.fromisoformat(doc["deadline_at"])
        monkeypatch.setattr(run_record, "utc_now", lambda: deadline)
        run_lifecycle._await_deadline(root, doc, 0.05)
        table = lane_watchdog.process_snapshot()
        assert json.loads((root / run_lifecycle.TERMINAL).read_text())["teardown"] == "stopped"
        assert lane.pid not in table or table[lane.pid]["state"].startswith("Z")
        assert not table[outsider.pid]["state"].startswith("Z"), "not this run's process"
    finally:
        for process in (lane, outsider):
            process.kill()


@pytest.mark.parametrize("timeout", [float("nan"), float("inf")])
def test_a_nonfinite_check_timeout_is_refused(task, timeout):
    runs, root, repo, commit = task
    with pytest.raises(ValueError, match="finite"):
        validate_candidate.validate(runs, "task", repo, commit, ["true"], timeout=timeout)
    assert not (root / "validation").exists()


@pytest.mark.parametrize("seconds_left, expected", [
    (0, "validation-unavailable"), (0.1, "tests-timed-out"),
])
def test_check_uses_only_time_left_after_preparation(task, monkeypatch, seconds_left, expected):
    runs, _, repo, commit = task
    run_record.create(runs, "timed", repo, b"brief", max_minutes=1)
    _, doc = run_record.load(runs, "timed")
    end = dt.datetime.fromisoformat(doc["deadline_at"])

    def prepare(*_):
        now = end - dt.timedelta(seconds=seconds_left)
        monkeypatch.setattr(run_record, "utc_now", lambda: now)
        return {"status": "not-reused"}

    monkeypatch.setattr(validate_candidate, "reuse_dependencies", prepare)
    command = [sys.executable, "-c", "print('started', flush=True); import time; time.sleep(1)"]
    code, attempt = validate_candidate.validate(runs, "timed", repo, commit, command, timeout=5)
    result = json.loads((attempt / "result.json").read_text())
    assert result["status"] == expected and code != 0
    assert "time limit" in result["error"]
    if seconds_left == 0:
        assert not (attempt / "output.log").read_bytes()


@pytest.mark.parametrize("minutes", [0, -1, 10**30])
def test_invalid_limit_leaves_no_run(task, minutes):
    runs, root, repo, _ = task
    assert "deadline_at" not in run_record.load(runs, root.name)[1]
    with pytest.raises(ValueError, match="max-minutes"):
        run_record.create(runs, "bad", repo, b"brief", max_minutes=minutes)
    assert not (runs / "bad").exists()
