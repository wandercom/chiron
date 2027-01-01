"""U-chiron-3590-1 and docs/HARNESS.md § Start and inspect a task, lines 26–41.

A completion covers its own exit. After a restart the exit needs a fresh report,
even if the receipt for starting that session arrives last.
"""

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from random import Random

import pytest

from harness import dash_status

LEDGER = Path("dash-status/validator.jsonl")
OBSERVATIONS = {"reopen": "started", "exit": "ended", "block": "blocked"}
REPORTS = {
    "complete": "completed",
    "progress": "progress",
    "startup": "started",
    "fail": "progress",
}


@pytest.fixture
def root(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "harness.json").write_text('{"run_id":"crescent"}')
    return run


def _report(root, state, *, delivered=True):
    reason = None if delivered else "failed"
    row = dash_status.record(root, "validator", state, delivered=delivered, reason=reason)
    assert (row["seat"], row["source"], row["state"]) == ("validator", "agent", state)
    assert row["delivered"] is delivered
    assert row["reason"] == reason
    return row


def _observe(root, state):
    row = dash_status.observe(root, "validator", state)
    assert row is not None
    assert (row["seat"], row["source"], row["state"]) == ("validator", "observed", state)
    assert row["delivered"] is False
    return row


def _check(item, rows, agent, observed, *, cause, pending, context=""):
    # Compare the actual event, including its timestamp, to distinguish repeated exits.
    assert item["rows"] == rows, context
    assert item["last_agent"] == agent, context
    assert item["last_observed"] == observed, context
    assert item["reporting_coverage"] == "observed-only", context
    assert item["reporting_due"] is pending, context
    assert item["degraded"] is (pending or agent is None or not agent["delivered"]), context
    assert item["last_due"] == cause, context


def _reopen(root):
    completion = _report(root, "completed")
    _check(dash_status.status(root)["validator"], 1, completion, None, cause=None, pending=False)
    start = _observe(root, "started")
    _check(dash_status.status(root)["validator"], 2, completion, start, cause=start, pending=True)
    return completion, start


def _copy_run(root):
    # A fresh reader should need only the run metadata and the public ledger.
    copy = root.with_name("replay")
    (copy / LEDGER.parent).mkdir(parents=True)
    for path in (Path("harness.json"), LEDGER):
        shutil.copyfile(root / path, copy / path)
    return copy


def test_delayed_startup_cannot_clear_reopened_exit(root):
    completion, _ = _reopen(root)
    exit_row = _observe(root, "ended")
    before = dash_status.status(root)["validator"]
    receipt = _report(root, "started")
    after = dash_status.status(root)["validator"]

    _check(before, 3, completion, exit_row, cause=exit_row, pending=True)
    _check(after, 4, receipt, exit_row, cause=exit_row, pending=True)


def test_completion_still_covers_its_own_exit(root):
    completion = _report(root, "completed")
    _check(dash_status.status(root)["validator"], 1, completion, None, cause=None, pending=False)
    exit_row = _observe(root, "ended")
    _check(
        dash_status.status(root)["validator"], 2, completion, exit_row, cause=None, pending=False
    )


def test_startup_received_before_exit_only_covers_start(root):
    _, start = _reopen(root)
    receipt = _report(root, "started")
    _check(dash_status.status(root)["validator"], 3, receipt, start, cause=start, pending=False)
    exit_row = _observe(root, "ended")
    _check(
        dash_status.status(root)["validator"], 4, receipt, exit_row, cause=exit_row, pending=True
    )


@pytest.mark.parametrize("cover", ["progress", "completed"])
def test_fresh_copy_preserves_exit_until_delivered_report(root, cover):
    _report(root, "completed")
    _observe(root, "started")
    exit_row = _observe(root, "ended")
    receipt = _report(root, "started")
    original = dash_status.status(root)["validator"]

    copy = _copy_run(root)
    replayed = dash_status.status(copy)["validator"]
    assert _show(copy) == replayed == original

    # The same report is confirmed on only one copy. Only that copy can recover.
    delivered = _report(copy, cover)
    resolved = dash_status.status(copy)["validator"]
    assert _show(copy) == resolved
    assert dash_status.status(root)["validator"] == original
    failed = _report(root, cover, delivered=False)
    unresolved = dash_status.status(root)["validator"]
    _check(replayed, 4, receipt, exit_row, cause=exit_row, pending=True)
    _check(resolved, 5, delivered, exit_row, cause=exit_row, pending=False)
    _check(unresolved, 5, failed, exit_row, cause=exit_row, pending=True)


def _contents(root):
    return {
        path.relative_to(root): (
            path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
        for path in root.rglob("*")
    }


def _cli(root, command, *args):
    return subprocess.run(
        [sys.executable, "-B", "-P", "-m", "harness.dash_status", command, "--root", root, *args],
        cwd=root.parent,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        text=True,
        capture_output=True,
        timeout=5,
    )


def _show(root):
    before = _contents(root.parent)
    result = _cli(root, "show")
    assert result.returncode == 0, result.stderr
    assert _contents(root.parent) == before
    return json.loads(result.stdout)["validator"]


def _cli_startup(root, task_id):
    prefix = (root / LEDGER).read_bytes()
    result = _cli(root, "record", "--seat", "validator", "--state", "started", "--delivered")
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    ledger = (root / LEDGER).read_bytes()
    assert ledger.startswith(prefix)
    assert ledger.endswith(b"\n")
    assert [json.loads(line) for line in ledger[len(prefix) :].splitlines()] == [receipt]
    assert datetime.fromisoformat(receipt["ts"]).tzinfo is not None
    assert receipt["delivered"] is True
    assert {key: value for key, value in receipt.items() if key != "ts"} == {
        "schema": "factory-dash-status/1",
        "task_id": task_id,
        "seat": "validator",
        "state": "started",
        "summary": "",
        "source": "agent",
        "delivered": True,
        "reason": None,
    }
    return receipt


def test_extra_reads_do_not_change_exit_or_delayed_cli_receipt(root):
    _check(_show(root), 0, None, None, cause=None, pending=False)
    completion = _report(root, "completed")
    _observe(root, "started")
    exit_row = _observe(root, "ended")
    quiet = _copy_run(root)

    # One reader polls twice at the exit. The other first reads after recording startup.
    files = _contents(root)
    before = dash_status.status(root)["validator"]
    assert _show(root) == before
    assert _contents(root) == files
    receipt = _cli_startup(root, exit_row["task_id"])
    other_receipt = _cli_startup(quiet, exit_row["task_id"])
    polled = _show(root)
    unpolled = _show(quiet)
    # The two independent receipts have their own timestamps. Everything else must agree.
    assert polled == {**unpolled, "last_agent": receipt}
    assert dash_status.status(root)["validator"] == polled
    assert dash_status.status(quiet)["validator"] == unpolled
    _check(polled, 4, receipt, exit_row, cause=exit_row, pending=True)
    _check(unpolled, 4, other_receipt, exit_row, cause=exit_row, pending=True)
    _check(before, 3, completion, exit_row, cause=exit_row, pending=True)


@pytest.mark.parametrize(
    ("command", "state", "unavailable", "code"),
    [("record", "invalid", False, 64), ("record", "started", True, 74), ("show", None, True, 74)],
)
def test_cli_rejects_invalid_state_or_unavailable_ledger(root, command, state, unavailable, code):
    if unavailable:
        # A directory in place of the ledger fails even for a privileged test runner.
        (root / LEDGER).mkdir(parents=True)
    else:
        _report(root, "completed")
    args = ("--seat", "validator", "--state", state, "--delivered") if state else ()
    before = _contents(root)
    result = _cli(root, command, *args)
    assert result.returncode == code, result.stderr
    assert result.stderr.strip()
    assert not result.stdout
    assert _contents(root) == before


def _actions(seed):
    """Weight restarts and exits heavily. Seed 32 opens with the regression plus a read."""
    rng = Random(seed)
    completed = False
    last_observation = None
    for _ in range(50):
        if completed:
            # After completion, either observe its exit, reopen, retry or just read.
            weights = dict(complete=1, reopen=5, exit=3, read=1)
        else:
            # Favor both receipt orders and retries while an exit or blocker is pending.
            weights = dict(complete=2, block=1, exit=3, startup=4, progress=2, fail=1, read=2)
        # Exercise distinct observations. Repeating the same observation may emit no row.
        weights.pop(last_observation, None)
        action = rng.choices(list(weights), weights=weights.values())[0]
        if action in OBSERVATIONS:
            last_observation = action
        if action in ("complete", "reopen"):
            completed = action == "complete"
        yield action


def _obligation(writes):
    """Find the last cause, then ask whether a later receipt covers that kind of event."""
    previous = cause = None
    for index, (action, _) in enumerate(writes):
        # Reads are absent, so only an exit directly following completion is exempt.
        if action in OBSERVATIONS and (previous, action) != ("complete", "exit"):
            cause = index
        previous = action
    if cause is None:
        return None, False

    observation, row = writes[cause]
    covering = {"progress", "complete"}
    if observation == "reopen":
        covering.add("startup")
    pending = not any(action in covering for action, _ in writes[cause + 1 :])
    return row, pending


@pytest.mark.parametrize("seed", range(30, 40))
def test_weighted_exit_orders(root, seed):
    """Neither reads, failed reports nor duplicate startup receipts settle an exit or blocker."""
    writes = []
    agent = observed = None
    for step, action in enumerate(_actions(seed), 1):
        context = f"seed {seed}, step {step}, {action}"
        if action in OBSERVATIONS:
            observed = _observe(root, OBSERVATIONS[action])
            writes.append((action, observed))
        elif action != "read":
            agent = _report(root, REPORTS[action], delivered=action != "fail")
            writes.append((action, agent))

        item = dash_status.status(root)["validator"]
        cause, pending = _obligation(writes)
        _check(item, len(writes), agent, observed, cause=cause, pending=pending, context=context)
        if writes:
            lines = (root / LEDGER).read_text().splitlines()
            assert [json.loads(line) for line in lines] == [row for _, row in writes], context
