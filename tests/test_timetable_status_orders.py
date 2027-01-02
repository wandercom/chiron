"""U-chiron-1800-1 regression and normative sequence checks.

docs/HARNESS.md, Start and inspect a task: retain observations in order.
A delivered progress report covers earlier obligations. Reads cover none.
"""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from harness import dash_status
from tests.dash_status_support import seat_log, write_run_root


def _cli(root, command, *args):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "harness.dash_status", command, "--root", root, *args],
        cwd=Path(__file__).resolve().parents[1],
        env={"PATH": os.defpath, "HOME": str(root)},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _check_status(view, count, observed, agent, due):
    assert view["rows"] == count
    assert view["last_observed"] == observed
    assert view["last_agent"] == agent
    assert view["reporting_due"] is due
    assert view["degraded"] is (agent is None or due)


def _check_ledger(data, rows):
    assert data.endswith(b"\n")
    assert [json.loads(line) for line in data[:-1].split(b"\n")] == rows


@pytest.mark.parametrize("interrupt", [False, True], ids=["control", "missing-newline"])
def test_resumed_progress(tmp_path, interrupt):
    """A joined, overwritten or blank row, or a lingering obligation, fails this trace."""
    root = write_run_root(tmp_path / "run")
    ledger = seat_log(root, "validator")
    blocked = dash_status.observe(root, "validator", "blocked")
    assert blocked["state"] == "blocked"
    assert blocked["delivered"] is False
    original = ledger.read_bytes()
    _check_ledger(original, [blocked])
    before = original[:-1] if interrupt else original
    if interrupt:
        ledger.write_bytes(before)
    _check_status(_cli(root, "show")["validator"], 1, blocked, None, True)
    assert ledger.read_bytes() == before

    progress = _cli(root, "record", "--seat", "validator", "--state", "progress", "--delivered")
    assert progress["state"] == "progress"
    assert progress["delivered"] is True
    after = ledger.read_bytes()
    for _ in range(2):
        _check_status(_cli(root, "show")["validator"], 2, blocked, progress, False)
        assert ledger.read_bytes() == after
    assert after.startswith(original)
    _check_ledger(after, [blocked, progress])


def test_observation_after_unterminated_delivery(tmp_path):
    """A resumed observation must preserve both prior rows and reopen reporting."""
    root = write_run_root(tmp_path / "run")
    ledger = seat_log(root, "validator")
    first = dash_status.observe(root, "validator", "progress")
    delivered = dash_status.record(root, "validator", "progress", "resumed", delivered=True)
    original = ledger.read_bytes()
    _check_ledger(original, [first, delivered])
    ledger.write_bytes(original[:-1])
    _check_status(dash_status.status(root)["validator"], 2, first, delivered, False)
    assert ledger.read_bytes() == original[:-1]

    blocked = dash_status.observe(root, "validator", "blocked")
    assert blocked["state"] == "blocked"
    assert blocked["delivered"] is False
    after = ledger.read_bytes()
    assert after.startswith(original)
    _check_ledger(after, [first, delivered, blocked])
    _check_status(dash_status.status(root)["validator"], 3, blocked, delivered, True)


@pytest.mark.parametrize("length", [279, 280, 281])
def test_summary_at_limit(tmp_path, length):
    """Early clipping or retaining character 281 changes the stored progress text."""
    root = write_run_root(tmp_path / "run")
    summary = "a" * 278 + "xyz"[: length - 278]
    row = dash_status.record(root, "validator", "progress", summary, delivered=True)
    assert row["summary"] == summary[:280]
    _check_ledger(seat_log(root, "validator").read_bytes(), [row])
    _check_status(dash_status.status(root)["validator"], 1, None, row, False)


@pytest.mark.parametrize("seed", range(10))
def test_status_orders(tmp_path, seed):
    """Lost history, duplicate observations or reads that change reporting fail at the step."""
    root = write_run_root(tmp_path / "run")
    ledger = seat_log(root, "validator")
    rng = random.Random(seed)
    rows = []
    observed = agent = None
    due = False
    previous = b""
    actions = ["blocked", "progress", "deliver", "deliver", "read"] * 10
    rng.shuffle(actions)
    for step, action in enumerate(actions):
        count = len(rows)
        if action == "deliver":
            agent = dash_status.record(root, "validator", "progress", "resumed", delivered=True)
            assert agent["state"] == "progress"
            assert agent["delivered"] is True
            assert agent["summary"] == "resumed"
            rows.append(agent)
            due = False
        elif action != "read":
            row = dash_status.observe(root, "validator", action)
            if observed and observed["state"] == action:
                assert row is None
            else:
                assert row["state"] == action
                assert row["delivered"] is False
                observed = row
                rows.append(row)
                due = True

        current = ledger.read_bytes() if ledger.exists() else b""
        if count == len(rows):
            assert current == previous, (step, action)
        else:
            assert current.startswith(previous), (step, action)
            _check_ledger(current, rows)
        view = dash_status.status(root)["validator"]
        _check_status(view, len(rows), observed, agent, due)
        assert (ledger.read_bytes() if ledger.exists() else b"") == current
        previous = current
