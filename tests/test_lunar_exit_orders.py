"""U-chiron-3590-1 regression and docs/HARNESS.md § Start and inspect a task, lines 26–41.

A completion covers its own exit. After a restart the exit needs a fresh report,
even if the receipt for starting that session arrives last. The existing public
record format and CLI error contract are also exercised in test_dash_status_records.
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


def _ledger(root):
    path = root / LEDGER
    return path.read_bytes() if path.exists() else b""


def _check_append(root, prefix, row, state, *, source, delivered, reason):
    """A receipt or observation must add exactly its own row without rewriting history."""
    assert row is not None
    assert datetime.fromisoformat(row["ts"]).tzinfo is not None
    assert row["delivered"] is delivered
    assert row == {
        "schema": "factory-dash-status/1",
        "task_id": dash_status.task_id("crescent", "validator"),
        "seat": "validator",
        "state": state,
        "summary": "",
        "source": source,
        "delivered": delivered,
        "reason": reason,
        "ts": row["ts"],
    }
    ledger = _ledger(root)
    assert ledger.startswith(prefix)
    assert ledger.endswith(b"\n")
    assert [json.loads(line) for line in ledger[len(prefix) :].splitlines()] == [row]


def _report(root, state, *, delivered=True):
    prefix = _ledger(root)
    reason = None if delivered else "failed"
    row = dash_status.record(root, "validator", state, delivered=delivered, reason=reason)
    _check_append(root, prefix, row, state, source="agent", delivered=delivered, reason=reason)
    return row


def _observe(root, state):
    prefix = _ledger(root)
    row = dash_status.observe(root, "validator", state)
    _check_append(
        root, prefix, row, state, source="observed", delivered=False, reason="not-attempted"
    )
    return row


def _read(root):
    before = _contents(root)
    item = dash_status.status(root)["validator"]
    assert _contents(root) == before
    return item


def _check(item, rows, agent, observed, *, cause, pending, context=""):
    # Compare the actual event, including its timestamp, to distinguish repeated exits.
    context = context or f"after {rows} ledger rows"
    assert item["task_id"] == dash_status.task_id("crescent", "validator"), context
    assert item["rows"] == rows, context
    assert item["last_agent"] == agent, context
    assert item["last_observed"] == observed, context
    assert item["reporting_coverage"] == "observed-only", context
    assert item["reporting_due"] is pending, context
    assert item["degraded"] is (pending or agent is None or not agent["delivered"]), context
    assert item["last_due"] == cause, context


def _reopen(root):
    completion = _report(root, "completed")
    _check(_read(root), 1, completion, None, cause=None, pending=False)
    start = _observe(root, "started")
    _check(_read(root), 2, completion, start, cause=start, pending=True)
    return completion, start


def _copy_run(root, name="replay"):
    # A fresh reader should need only the run metadata and the public ledger.
    copy = root.with_name(name)
    (copy / LEDGER.parent).mkdir(mode=0o700, parents=True)
    for path in (Path("harness.json"), LEDGER):
        shutil.copy2(root / path, copy / path)
    return copy


def test_delayed_startup_cannot_clear_reopened_exit(root):
    completion, _ = _reopen(root)
    exit_row = _observe(root, "ended")
    before = _read(root)
    receipt = _report(root, "started")
    after = _read(root)

    assert _show(root) == after
    _check(before, 3, completion, exit_row, cause=exit_row, pending=True)
    _check(after, 4, receipt, exit_row, cause=exit_row, pending=True)


@pytest.mark.parametrize("reopened", [False, True], ids=["direct", "new-completion"])
def test_completion_still_covers_its_own_exit(root, reopened):
    # A restart invalidates only the old completion. A new one can cover its own exit.
    start = _reopen(root)[1] if reopened else None
    count = 3 if reopened else 1
    completion = _report(root, "completed")
    _check(_read(root), count, completion, start, cause=start, pending=False)
    exit_row = _observe(root, "ended")
    item = _read(root)
    _check(item, count + 1, completion, exit_row, cause=start, pending=False)
    assert _show(root) == item


def test_startup_received_before_exit_only_covers_start(root):
    _, start = _reopen(root)
    receipt = _report(root, "started")
    _check(_read(root), 3, receipt, start, cause=start, pending=False)
    exit_row = _observe(root, "ended")
    item = _read(root)
    _check(item, 4, receipt, exit_row, cause=exit_row, pending=True)
    assert _show(root) == item


@pytest.mark.parametrize("state", ["ended", "blocked"])
@pytest.mark.parametrize("cover", ["progress", "completed"])
def test_fresh_copy_preserves_exit_or_blocker_until_delivered_report(root, state, cover):
    # Unlike the minimal trace, finish writing without polling either side first.
    _report(root, "completed")
    _observe(root, "started")
    cause = _observe(root, state)
    receipt = _report(root, "started")
    copy = _copy_run(root)

    original = _read(root)
    replayed = _show(copy)
    assert _read(copy) == replayed == original
    _check(replayed, 4, receipt, cause, cause=cause, pending=True)

    # The same report is confirmed on only one copy. Only that copy can recover.
    delivered = _report(copy, cover)
    resolved = _read(copy)
    _check(resolved, 5, delivered, cause, cause=cause, pending=False)
    assert _show(copy) == resolved
    assert _read(root) == original
    failed = _report(root, cover, delivered=False)
    unresolved = _read(root)
    _check(unresolved, 5, failed, cause, cause=cause, pending=True)
    assert _show(root) == unresolved
    assert _read(copy) == resolved

    retry = _report(root, cover)
    _check(_read(root), 6, retry, cause, cause=cause, pending=False)


def _contents(root):
    return {
        path.relative_to(root): (
            path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
        for path in root.rglob("*")
    }


def _cli(root, command, *args):
    python = [sys.executable, "-B", "-P", "-s", "-m", "harness.dash_status"]
    return subprocess.run(
        [*python, command, "--root", root, *args],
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


def _cli_startup(root):
    prefix = _ledger(root)
    result = _cli(root, "record", "--seat", "validator", "--state", "started", "--delivered")
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    _check_append(root, prefix, receipt, "started", source="agent", delivered=True, reason=None)
    return receipt


def test_extra_reads_do_not_change_exit_or_delayed_cli_receipt(root):
    _check(_show(root), 0, None, None, cause=None, pending=False)
    completion, _ = _reopen(root)
    exit_row = _observe(root, "ended")
    quiet = _copy_run(root)

    # One reader polls twice at the exit. The other first reads after recording startup.
    before = _read(root)
    assert _show(root) == before
    receipt = _cli_startup(root)
    other_receipt = _cli_startup(quiet)
    polled = _show(root)
    unpolled = _show(quiet)
    # Only the two independently recorded timestamps vary. Each is checked on append.
    same_time = {**unpolled["last_agent"], "ts": receipt["ts"]}
    assert polled == {**unpolled, "last_agent": same_time}
    assert _read(root) == polled
    assert _read(quiet) == unpolled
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

        item = _read(root)
        cause, pending = _obligation(writes)
        _check(item, len(writes), agent, observed, cause=cause, pending=pending, context=context)
        if writes:
            stored = [json.loads(line) for line in _ledger(root).splitlines()]
            assert stored == [row for _, row in writes], context
            # A new reader with only this prefix must reconstruct the same pending cause.
            assert _read(_copy_run(root, f"step-{step}")) == item, context


@pytest.mark.parametrize("reopened", [False, True], ids=["ordinary", "reopened"])
def test_startup_receipt_after_unterminated_exit(root, reopened):
    """Losing the final newline must neither hide a reopened exit nor reopen a covered exit."""
    completion = _report(root, "completed")
    _check(_read(root), 1, completion, None, cause=None, pending=False)
    if reopened:
        start = _observe(root, "started")
        _check(_read(root), 2, completion, start, cause=start, pending=True)
    exit_row = _observe(root, "ended")
    count = 3 if reopened else 2
    cause = exit_row if reopened else None

    # A writer can stop after the complete JSON object, before the record separator.
    prefix = _ledger(root)
    (root / LEDGER).write_bytes(prefix[:-1])
    _check(_read(root), count, completion, exit_row, cause=cause, pending=reopened)
    receipt = dash_status.record(root, "validator", "started", delivered=True)
    _check_append(root, prefix, receipt, "started", source="agent", delivered=True, reason=None)
    _check(_show(root), count + 1, receipt, exit_row, cause=cause, pending=reopened)


def test_repeated_start_and_exit_notifications_cannot_settle_an_exit(root):
    """A second observed startup and its receipt cannot displace a still-unreported exit."""
    completion, _ = _reopen(root)
    first_exit = _observe(root, "ended")
    _check(_read(root), 3, completion, first_exit, cause=first_exit, pending=True)
    receipt = _report(root, "started")
    _check(_read(root), 4, receipt, first_exit, cause=first_exit, pending=True)

    restart = _observe(root, "started")
    _check(_read(root), 5, receipt, restart, cause=first_exit, pending=True)
    second_receipt = _report(root, "started")
    _check(_read(root), 6, second_receipt, restart, cause=first_exit, pending=True)
    second_exit = _observe(root, "ended")
    _check(_read(root), 7, second_receipt, second_exit, cause=second_exit, pending=True)
    assert dash_status.observe(root, "validator", "ended") is None
    _check(_read(root), 7, second_receipt, second_exit, cause=second_exit, pending=True)
    progress = _report(root, "progress")
    _check(_show(root), 8, progress, second_exit, cause=second_exit, pending=False)


def _interrupt_native_end(root):
    """Make the ledger unavailable for one real SessionEnd, even for a privileged writer."""
    path = root / LEDGER
    saved = path.rename(path.with_suffix(".saved"))
    path.mkdir()
    notices = []
    try:
        dash_status.host_event(root, "validator", notices.append, "ended")
    finally:
        path.rmdir()
        saved.rename(path)
    assert len(notices) == 1
    assert json.loads(notices[0])["type"] == "dash-status-write-failed"


@pytest.mark.parametrize("state", ["ended", "blocked"])
@pytest.mark.parametrize("clean_end", [True, False], ids=["clean-end", "interrupted"])
def test_native_restart_after_a_resolved_blocker(root, clean_end, state):
    """A missed SessionEnd must not hide the next session's exit or new blocker."""
    notices = []
    dash_status.host_event(root, "validator", notices.append, "started")
    assert _read(root)["last_observed"]["state"] == "started"
    dash_status.host_event(root, "validator", notices.append, "blocked")
    blocker = _read(root)["last_observed"]
    assert blocker["state"] == "blocked"
    completion = _report(root, "completed")
    resolved = _read(root)
    _check(resolved, 3, completion, blocker, cause=blocker, pending=False)
    if clean_end:
        dash_status.host_event(root, "validator", notices.append, "ended")
        assert _read(root)["reporting_due"] is False
    else:
        _interrupt_native_end(root)
        assert _read(root) == resolved

    # The wrapper can exit despite the lost observation (persistent_lane.py:1815–1829).
    # Its successor resumes the retained run (run_record.py:2104–2111).
    dash_status.host_event(root, "validator", notices.append, "started")
    reopened = _read(root)
    dash_status.host_event(root, "validator", notices.append, state)
    pending = _read(root)
    receipt = _report(root, "started")
    after = _read(root)
    assert notices == []
    assert _show(root) == after
    assert after["reporting_due"] is True
    assert after["degraded"] is True
    assert reopened["last_observed"]["state"] == "started"
    assert reopened["reporting_due"] is True
    cause = pending["last_observed"]
    assert cause["state"] == state
    rows = 6 if clean_end else 5
    _check(pending, rows, completion, cause, cause=cause, pending=True)
    _check(after, rows + 1, receipt, cause, cause=cause, pending=True)


def test_delayed_startup_preserves_ordered_tester_exit(root):
    """A stale completion must not cover a lane exit ordered after the Validator reopened."""
    completion, start = _reopen(root)
    exit_row = dash_status.observe(root, "tester", "ended")
    before = _read(root)
    marker = before["last_due"]
    assert marker["source"] == "due"
    assert marker["origin_seat"] == "tester"
    assert marker["state"] == "ended"
    assert marker["event_id"] == exit_row["event_id"]
    _check(before, 3, completion, start, cause=marker, pending=True)
    receipt = _report(root, "started")
    _check(_show(root), 4, receipt, start, cause=marker, pending=True)
    confirmation = _report(root, "completed")
    _check(_read(root), 5, confirmation, start, cause=marker, pending=False)
