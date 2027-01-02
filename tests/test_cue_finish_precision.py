"""U-chiron-1280-1 regression for the terminal rules in docs/ATTENDANCE-REPORT.md.

Exercise the real CLI with fresh JSON copies. Only the terminal projection
depends on these receipts. Seat and observation fields are unrelated.
"""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

SECOND = "2032-01-01T00:00:00"
COMMIT = "a" * 40


def run_cli(tmp_path, rows, *args):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "harness.attendance_report", *args],
        input=json.dumps({"validation": rows}),
        cwd=tmp_path,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert list(tmp_path.iterdir()) == []
    return result


def terminal(tmp_path, rows):
    result = run_cli(tmp_path, rows)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return json.loads(result.stdout)["last_terminal_validation"]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("suffix", [".0000001Z", ".000001Z", ".0000009Z"])
def test_later_failure_supersedes_pass(tmp_path, reverse, suffix):
    """Truncation or input order must never turn a later failure into a tie."""
    finish = SECOND + suffix
    rows = [
        {"status": "tests-passed", "requested_commit": COMMIT, "finished_at": SECOND + "Z"},
        {"status": "tests-failed", "finished_at": finish},
    ]
    if reverse:
        rows.reverse()
    assert terminal(tmp_path, rows) == {
        "status": "tests-failed",
        "commit": None,
        "finished_at": finish,
    }


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("status", "commit", "finish"),
    [
        ("tests-failed", COMMIT, SECOND + ".0000001Z"),
        ("tests-passed", "b" * 40, SECOND + ".0000001Z"),
        ("tests-failed", COMMIT, "2032-01-01T01:00:00.000000100+01:00"),
    ],
)
def test_simultaneous_disagreement_is_conflict(tmp_path, reverse, status, commit, finish):
    """Neither differing offsets nor trailing zeros may break a genuine tie."""
    instant = SECOND + ".0000001Z"
    rows = [
        {"status": "tests-passed", "requested_commit": COMMIT, "finished_at": instant},
        {"status": status, "requested_commit": commit, "finished_at": finish},
    ]
    if reverse:
        rows.reverse()
    actual = terminal(tmp_path, rows)
    assert actual["status"] == "conflict"
    assert actual["commit"] is None
    # A conflict has no winning receipt. Its timestamp spelling is unspecified.


def test_identical_retries_keep_pass_on_fresh_reads(tmp_path):
    """A duplicate must neither create a conflict nor lose commit evidence."""
    finish = SECOND + ".123456789Z"
    passed = {"status": "tests-passed", "candidate": {"commit": COMMIT}, "finished_at": finish}
    expected = {"status": "tests-passed", "commit": COMMIT, "finished_at": finish}
    for count in (1, 2):
        assert terminal(tmp_path, [passed] * count) == expected


@pytest.mark.parametrize("seed", range(10))
def test_latest_pass_after_older_conflict(tmp_path, seed):
    """Reject fixed precision caps, local-time sorting and failure preference."""
    rng = random.Random(seed)
    # Both clocks show the same UTC second. Appending a positive decimal
    # tail makes the pass strictly later, even beyond nanosecond precision.
    prefix = f"{rng.randrange(10**6):06d}"
    earlier = f"2032-01-01T01:00:00.{prefix}+01:00"
    later = f"{SECOND}.{prefix}{'0' * seed}{rng.randint(1, 9)}Z"
    rows = [
        {"status": "tests-failed", "finished_at": earlier},
        {"status": "tests-passed", "requested_commit": COMMIT, "finished_at": earlier},
        {"status": "tests-passed", "requested_commit": "b" * 40, "finished_at": later},
    ]
    rng.shuffle(rows)
    assert terminal(tmp_path, rows) == {
        "status": "tests-passed",
        "commit": "b" * 40,
        "finished_at": later,
    }


def test_precise_pass_without_commit_is_rejected(tmp_path):
    """A valid fractional time cannot authorize a pass without a commit."""
    result = run_cli(tmp_path, [{"status": "tests-passed", "finished_at": SECOND + ".0000001Z"}])
    assert result.returncode == 65
    assert result.stdout == ""
    assert result.stderr == "factory attendance: metadata unavailable\n"


def test_unexpected_argument_refuses_report(tmp_path):
    result = run_cli(tmp_path, [], "--unexpected")
    assert result.returncode == 64
    assert result.stdout == ""
