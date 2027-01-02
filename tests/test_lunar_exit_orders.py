"""U-chiron-3590-1 regressions for ordered Dash reports (docs/HARNESS.md:26–41).

A delivered completion covers its own exit. An observed restart ends that
coverage. A startup receipt can settle startup alone, never a blocker or exit.
Use the actual rows as identities so two exits in one run cannot be swapped.
"""

import json
import os
import random
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from harness import dash_status

REPO = Path(__file__).resolve().parents[1]
LEDGER = Path("dash-status/validator.jsonl")


@dataclass(frozen=True)
class Action:
    state: str
    delivered: bool | None = None  # Only reports have a delivery result.


START = Action("started")
EXIT = Action("ended")
BLOCKER = Action("blocked")
RECEIPT = Action("started", True)
PROGRESS = Action("progress", True)
COMPLETE = Action("completed", True)
FAILED = Action("progress", False)
READ = None


def _run(root):
    root.mkdir()
    (root / "harness.json").write_text('{"run_id":"crescent"}', encoding="utf-8")
    return root


@pytest.fixture
def run(tmp_path):
    return _run(tmp_path / "crescent")


def _files(root):
    # Include modification times to catch a read rewriting identical bytes.
    return {
        path.relative_to(root): (
            path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
        for path in (root, *root.rglob("*"))
    }


def _read(root):
    before = _files(root)
    status = dash_status.status(root)
    assert _files(root) == before
    return status["validator"]


def _check(status, agent, observed, cause, pending, *, context="validator"):
    assert status["last_agent"] == agent, context
    assert status["last_observed"] == observed, context
    assert status["reporting_due"] is pending, context
    assert status["degraded"] is (pending or agent is None or not agent["delivered"]), context
    assert status["last_due"] == cause, context
    assert status["reporting_coverage"] == "observed-only", context


def _check_row(row, action):
    assert row["schema"] == "factory-dash-status/1"
    assert row["seat"] == "validator"
    assert row["task_id"]
    assert row["ts"]
    assert isinstance(row["summary"], str)
    assert row["state"] == action.state
    assert row["source"] == ("observed" if action.delivered is None else "agent")
    assert row["delivered"] is (action.delivered is True)
    assert row["reason"] == {None: "not-attempted", True: None, False: "failed"}[action.delivered]


def _appended(root, prefix, *actions):
    ledger = (root / LEDGER).read_bytes()
    assert ledger.startswith(prefix)
    assert ledger.endswith(b"\n")
    added = list(map(json.loads, ledger[len(prefix) :].splitlines()))
    assert len(added) == len(actions), f"expected new rows for {actions}"
    for row, action in zip(added, actions, strict=True):
        _check_row(row, action)
    return added


def _write(root, action):
    if action.delivered is None:
        row = dash_status.observe(root, "validator", action.state)
    else:
        row = dash_status.record(
            root,
            "validator",
            action.state,
            delivered=action.delivered,
            reason=None if action.delivered else "failed",
        )
    assert row is not None, action
    _check_row(row, action)
    return row


def _reopen(root):
    completion = _write(root, COMPLETE)
    _check(_read(root), completion, None, None, False)
    start = _write(root, START)
    _check(_read(root), completion, start, start, True)
    return completion, start


def test_reopened_exit_survives_delayed_startup(run):
    """The third row must take over as the cause before the fourth row arrives."""
    completion, _ = _reopen(run)
    exit_row = _write(run, EXIT)
    after_exit = _read(run)
    receipt = _write(run, RECEIPT)
    after_receipt = _read(run)

    _check(after_exit, completion, exit_row, exit_row, True)
    _check(after_receipt, receipt, exit_row, exit_row, True)


def test_completion_covers_its_own_exit(run):
    """Treating every exit as due breaks a completed session without a restart."""
    completion = _write(run, COMPLETE)
    _check(_read(run), completion, None, None, False)
    exit_row = _write(run, EXIT)
    _check(_read(run), completion, exit_row, None, False)


def test_startup_receipt_before_exit_covers_only_startup(run):
    """Moving the same receipt one step earlier must still leave the exit due."""
    _, start = _reopen(run)
    receipt = _write(run, RECEIPT)
    _check(_read(run), receipt, start, start, False)
    exit_row = _write(run, EXIT)
    _check(_read(run), receipt, exit_row, exit_row, True)


def test_renewed_session_can_complete_before_its_own_exit(run):
    """Invalidating old coverage must not also invalidate a new completion."""
    _, start = _reopen(run)
    renewed = _write(run, COMPLETE)
    _check(_read(run), renewed, start, start, False)
    exit_row = _write(run, EXIT)
    _check(_read(run), renewed, exit_row, start, False)


@pytest.mark.parametrize("event", [EXIT, BLOCKER], ids=["exit", "blocker"])
@pytest.mark.parametrize("recovery", [PROGRESS, COMPLETE], ids=["progress", "completion"])
def test_only_later_success_settles_the_cause(run, event, recovery):
    """Neither failed delivery nor repeated startup receipts settle material work."""
    completion, _ = _reopen(run)
    cause = _write(run, event)
    _check(_read(run), completion, cause, cause, True)
    for action in (RECEIPT, FAILED, Action("completed", False), RECEIPT):
        report = _write(run, action)
        _check(_read(run), report, cause, cause, True)
    report = _write(run, recovery)
    _check(_read(run), report, cause, cause, False)


def test_asymmetric_reads_do_not_change_the_next_update(run, tmp_path):
    """A side with extra reads and a side with none must agree after delivery."""
    quiet = _run(tmp_path / "quiet")
    watched_rows, quiet_rows = {}, {}
    for action in (COMPLETE, START, EXIT, RECEIPT):
        watched_rows[action] = _write(run, action)
        quiet_rows[action] = _write(quiet, action)
        before = _read(run)
        assert _read(run) == before

    # Independent writes have independent timestamps. Match each to its own row.
    watched, unwatched = _read(run), _read(quiet)
    assert watched["reporting_due"] is unwatched["reporting_due"]
    assert watched["degraded"] is unwatched["degraded"]
    _check(watched, watched_rows[RECEIPT], watched_rows[EXIT], watched_rows[EXIT], True)
    _check(unwatched, quiet_rows[RECEIPT], quiet_rows[EXIT], quiet_rows[EXIT], True)


def _weighted_actions(seed):
    # Seed 32 begins COMPLETE, START, EXIT, READ, RECEIPT. Generate distinct
    # observation transitions here. Same-session hook retries are tested below.
    weights = {
        COMPLETE: 3,
        START: 3,
        EXIT: 3,
        RECEIPT: 3,
        PROGRESS: 3,
        BLOCKER: 2,
        FAILED: 1,
        READ: 2,
    }
    rng = random.Random(seed)
    observed = None
    for _ in range(50):
        choices = [a for a in weights if a is READ or a != observed]
        action = rng.choices(choices, weights=[weights[a] for a in choices])[0]
        if action is not READ and action.delivered is None:
            observed = action
        yield action


def _expected(history):
    """Reference obligations from the inputs. Rows supply identity only."""
    agent = observed = cause = None
    last_report = pending = None
    covers_exit = False
    for action, row in history:
        if action.delivered is not None:
            agent, last_report = row, action
            covers_exit = action == COMPLETE
            if action.delivered and (action != RECEIPT or pending == START):
                pending = None
            continue

        observed = row
        if action == START:
            covers_exit = False
            if pending is not None or last_report == RECEIPT:
                continue
        if action == EXIT and covers_exit:
            continue
        pending, cause = action, row
    return agent, observed, cause, pending is not None


def _fresh_copy(root, destination, history):
    # Rebuild from the public ledger alone, without carrying over derived state.
    fresh = _run(destination)
    if history:
        (fresh / LEDGER).parent.mkdir()
        shutil.copyfile(root / LEDGER, fresh / LEDGER)
        lines = (fresh / LEDGER).read_bytes().splitlines()
        assert list(map(json.loads, lines)) == [row for _, row in history]
    return fresh


@pytest.mark.parametrize("seed", range(30, 40))
def test_weighted_orders_match_fresh_ledgers_after_every_action(run, tmp_path, seed):
    """Catch stale completion coverage, dropped causes and read-dependent state."""
    history = []
    for step, action in enumerate(_weighted_actions(seed), start=1):
        context = f"seed {seed}, action {step}: {action or 'read'}"
        if action is not READ:
            history.append((action, _write(run, action)))
        current = _read(run)
        fresh = _fresh_copy(run, tmp_path / f"copy-{step}", history)
        assert _read(fresh) == current, context
        assert current["rows"] == len(history), context
        _check(current, *_expected(history), context=context)


def _python(*args):
    return subprocess.run(
        [sys.executable, "-B", "-P", *args],
        env={"PATH": os.defpath, "PYTHONPATH": str(REPO)},
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


def _cli(root, command, *options):
    return _python("-m", "harness.dash_status", command, "--root", str(root), *options)


def _show(root):
    before = _files(root)
    result = _cli(root, "show")
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    assert _files(root) == before
    return json.loads(result.stdout)["validator"]


@pytest.mark.parametrize("event", [EXIT, BLOCKER], ids=["exit", "blocker"])
def test_cli_appends_one_receipt_and_shows_the_original_cause(run, event):
    """A successful command cannot silently replace history or report a clean run."""
    _check(_show(run), None, None, None, False)
    completion, start = _reopen(run)
    cause = _write(run, event)
    before = _show(run)
    prefix = (run / LEDGER).read_bytes()
    assert list(map(json.loads, prefix.splitlines())) == [completion, start, cause]
    result = _cli(run, "record", "--seat", "validator", "--state", "started", "--delivered")
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    (receipt,) = _appended(run, prefix, RECEIPT)
    assert json.loads(result.stdout) == receipt
    assert receipt["task_id"] == completion["task_id"]
    _check(_show(run), receipt, cause, cause, True)
    _check(before, completion, cause, cause, True)


@pytest.mark.parametrize(
    ("command", "options", "code"),
    [
        ("record", ("--seat", "validator", "--state", "invalid", "--delivered"), 64),
        ("record", ("--seat", "tester", "--state", "started", "--delivered"), 64),
        ("record", ("--seat", "validator", "--state", "started", "--delivered"), 74),
        ("show", (), 74),
    ],
    ids=["invalid-state", "wrong-seat", "unavailable-record", "unavailable-show"],
)
def test_cli_refusals_signal_failure_without_writes(run, command, options, code):
    """Refused inputs and inaccessible ledgers need distinct exits and stderr."""
    _write(run, EXIT)
    if code == 74:
        (run / LEDGER).rename(run / "saved")
        (run / LEDGER).mkdir()
    before = _files(run)
    result = _cli(run, command, *options)
    assert result.returncode == code
    assert result.stderr.strip()
    assert not result.stdout
    assert _files(run) == before


@pytest.mark.parametrize("state", ["ended", "blocked"])
def test_ordered_tester_event_survives_validator_startup_receipt(run, state):
    """A stale completion must not hide another seat's ordered exit or blocker."""
    completion, start = _reopen(run)
    event = dash_status.observe(run, "tester", state)
    assert event is not None and event["seat"] == "tester"
    assert event["state"] == state and event["event_id"]
    status = dash_status.status(run)
    assert status["tester"]["last_observed"] == event
    assert status["tester"]["last_agent"] is None
    assert status["tester"]["degraded"] is False
    marker = json.loads((run / LEDGER).read_bytes().splitlines()[-1])
    assert marker["schema"] == "factory-dash-reporting-due/1"
    assert marker["origin_seat"] == "tester"
    assert marker["state"] == state
    assert marker["event_id"] == event["event_id"]
    receipt = _write(run, RECEIPT)
    _check(_read(run), receipt, start, marker, True)
    _check(status["validator"], completion, start, marker, True)
    progress = _write(run, PROGRESS)
    _check(_read(run), progress, start, marker, False)


def _notify(root, state):
    notes = []
    dash_status.host_event(root, "validator", notes.append, state)
    assert not notes


def _replacement_session(root):
    child = _python(
        "-c",
        "import json, sys\n"
        "from pathlib import Path\n"
        "from harness import dash_status\n"
        "root = Path(sys.argv[1])\n"
        "dash_status.host_event(root, 'validator', sys.stderr.buffer.write, 'started')\n"
        "print(json.dumps(dash_status.status(root)['validator']))\n"
        "dash_status.host_event(root, 'validator', sys.stderr.buffer.write, 'ended')",
        str(root),
    )
    assert child.returncode == 0, child.stderr
    assert not child.stderr
    return json.loads(child.stdout)


def _native(root, action):
    prefix = (root / LEDGER).read_bytes() if (root / LEDGER).exists() else b""
    _notify(root, action.state)
    (row,) = _appended(root, prefix, action)
    return row


def _completed_session(root):
    start = _native(root, START)
    _check(_read(root), None, start, start, True)
    report = _write(root, COMPLETE)
    _check(_read(root), report, start, start, False)
    return report, start


def _interrupt_exit(root):
    # A directory prevents the append even under a privileged test account.
    ledger = root / LEDGER
    ledger.rename(root / "saved")
    ledger.mkdir()
    notes = []
    dash_status.host_event(root, "validator", notes.append, "ended")
    assert len(notes) == 1
    notice = json.loads(notes[0])
    assert notice["type"] == "dash-status-write-failed"
    assert notice["seat"] == "validator"
    assert notice["error"]
    ledger.rmdir()
    (root / "saved").rename(ledger)


def test_compaction_in_another_run_is_not_a_restart(run, tmp_path):
    """Losing one exit cannot end a different active session with the same run ID."""
    other = _run(tmp_path / "other")
    report, start = _completed_session(run)
    _completed_session(other)
    _interrupt_exit(other)
    prefix = (run / LEDGER).read_bytes()
    _notify(run, "started")
    assert (run / LEDGER).read_bytes() == prefix
    _check(_read(run), report, start, start, False)
    exit_row = _native(run, EXIT)
    _check(_read(run), report, exit_row, start, False)


@pytest.mark.parametrize("replacement", [False, True], ids=["same-wrapper", "new-wrapper"])
def test_interrupted_native_exit_does_not_swallow_restart(run, replacement):
    """The last stored start is from a closed session even if its end write failed."""
    report, original = _completed_session(run)
    _interrupt_exit(run)
    _check(_read(run), report, original, original, False)
    prefix = (run / LEDGER).read_bytes()
    if replacement:
        after_restart = _replacement_session(run)
    else:
        _notify(run, "started")
        after_restart = _read(run)
        _notify(run, "ended")
    restart, exit_row = _appended(run, prefix, START, EXIT)
    _check(after_restart, report, restart, restart, True)
    _check(_read(run), report, exit_row, exit_row, True)
    receipt = _write(run, RECEIPT)
    _check(_read(run), receipt, exit_row, exit_row, True)
