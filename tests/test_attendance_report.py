"""Subprocess acceptance of closed, nonsecret receipt metadata only."""

import json
import subprocess
import sys
from pathlib import Path

from harness.attendance_report import report


def test_report_exact_observation_and_unknown_inference():
    raw = {
        "seats": {"validator": {"phase": "stop-reported", "process_state": "alive"}},
        "dash": {"coder": {"last_observed": {"state": "started", "ts": "2026-12-26T20:00:00Z"}}},
        "validation": [
            {
                "status": "tests-passed",
                "finished_at": "2026-12-26T20:10:00Z",
                "candidate": {"commit": "a" * 40},
            },
            {
                "status": "tests-failed",
                "finished_at": "2026-12-26T20:05:00Z",
                "requested_commit": "b" * 40,
            },
        ],
    }
    path = Path(__file__).parents[1] / "harness" / "attendance_report.py"
    proc = subprocess.run(
        [sys.executable, str(path)],
        input=json.dumps(raw),
        text=True,
        capture_output=True,
        check=True,
    )
    result = json.loads(proc.stdout)
    assert result == report(raw)
    workers = {row["role"]: row for row in result["workers"]}
    assert workers["validator"]["recorded_process"] == "alive"
    assert workers["validator"]["recorded_session_phase"] == "stop-reported"
    assert workers["coder"]["last_observed_state"] == "started"
    assert workers["tester"]["recorded_process"] == "unknown"
    assert all(
        row["inference_activity"] == "unknown" and row["idle"] == "unknown"
        for row in workers.values()
    )
    assert result["last_terminal_validation"]["commit"] == "a" * 40


def test_cli_rejects_nonmetadata_and_no_terminal_claim():
    path = Path(__file__).parents[1] / "harness" / "attendance_report.py"
    proc = subprocess.run(
        [sys.executable, str(path)],
        input='{"prompt":"fixture-marker"}',
        text=True,
        capture_output=True,
    )
    assert proc.returncode == 65
    assert "fixture-marker" not in proc.stdout + proc.stderr
    result = report({"validation": [{"status": "tests-passed", "candidate": {"commit": "a" * 40}}]})
    assert result["last_terminal_validation"] is None


def test_equal_time_conflicting_terminal_receipts_are_not_a_pass():
    passed = {
        "status": "tests-passed",
        "finished_at": "2026-12-26T20:10:00Z",
        "candidate": {"commit": "a" * 40},
    }
    failed = {**passed, "status": "tests-failed", "finished_at": "2026-12-26T21:10:00+01:00"}
    same_time_failed = {**passed, "status": "tests-failed"}
    for results in (
        [passed, same_time_failed],
        [same_time_failed, passed],
        [passed, failed],
        [failed, passed],
    ):
        actual = report({"validation": results})["last_terminal_validation"]
        assert actual["status"] == "conflict"
        assert actual["commit"] is None
    duplicate = report({"validation": [passed, passed]})["last_terminal_validation"]
    assert duplicate["status"] == "tests-passed"
    assert duplicate["commit"] == "a" * 40


def test_later_validation_failure_or_unavailability_cannot_leave_stale_pass():
    path = Path(__file__).parents[1] / "harness" / "attendance_report.py"
    earlier = {
        "status": "tests-passed",
        "finished_at": "2026-12-26T20:10:00Z",
        "candidate": {"commit": "a" * 40},
    }
    for status in ("validation-failed", "validation-unavailable"):
        for identity in ({}, {"requested_commit": "b" * 40}):
            later = {"status": status, "finished_at": "2026-12-26T20:11:00Z", **identity}
            proc = subprocess.run(
                [sys.executable, str(path)],
                input=json.dumps({"validation": [earlier, later]}),
                text=True,
                capture_output=True,
                check=True,
            )
            actual = json.loads(proc.stdout)["last_terminal_validation"]
            assert actual == {
                "finished_at": later["finished_at"],
                "status": status,
                "commit": identity.get("requested_commit"),
            }


def test_preserves_producer_recorded_states_without_inference():
    # Published v0.8.35 persistent_lane reports "stopped" as process state
    # and these two phases; these are recorded labels rather than activity.
    result = report({
        "seats": {
            "validator": {"process_state": "stopped", "phase": "waiting-for-input",
                          "session_started": True},
            "orchestrator": {"process_state": "running", "phase": "asking-operator",
                             "session_started": None},
        }
    })
    workers = {row["role"]: row for row in result["workers"]}
    assert workers["validator"]["recorded_process"] == "stopped"
    assert workers["validator"]["recorded_session_phase"] == "waiting-for-input"
    assert workers["orchestrator"]["recorded_session_phase"] == "asking-operator"
    assert all(row["last_observed_state"] == "unknown" for row in workers.values())
    assert all(row["inference_activity"] == row["idle"] == "unknown" for row in workers.values())


def test_every_incomplete_terminal_failure_supersedes_pass_or_conflicts():
    passed = {"status": "tests-passed", "finished_at": "2026-12-26T20:10:00Z",
              "candidate": {"commit": "a" * 40}}
    failures = ("tests-failed", "command-not-found", "command-not-executable",
                "tests-timed-out", "validation-failed", "validation-unavailable")
    for status in failures:
        for identity in ({}, {"requested_commit": "bad"}):
            newer = {"status": status, "finished_at": "2026-12-26T20:11:00Z", **identity}
            actual = report({"validation": [passed, newer]})["last_terminal_validation"]
            assert actual == {"status": status, "finished_at": newer["finished_at"],
                              "commit": None}
            tied = {**newer, "finished_at": "2026-12-26T21:10:00+01:00"}
            for rows in ([passed, tied], [tied, passed]):
                actual = report({"validation": rows})["last_terminal_validation"]
                assert actual["status"] == "conflict"
                assert actual["commit"] is None


def test_cli_rejects_structured_scalars_and_unrepresentable_instants():
    marker = {"prompt": "synthetic-rejected-marker"}
    path = Path(__file__).parents[1] / "harness" / "attendance_report.py"
    cases = [
        {"seats": {"coder": {"session_started": marker}}},
        {"seats": {"coder": {"session_started": 1}}},
        {"seats": {"coder": {"phase": marker}}},
        {"seats": {"coder": {"process_state": []}}},
        {"dash": {"coder": {"last_observed": []}}},
        {"dash": {"coder": {"last_observed": {"state": marker}}}},
        {"dash": {"coder": {"last_observed": {"ts": marker}}}},
        {"validation": [{"status": marker}]},
        {"validation": [{"finished_at": marker}]},
        {"validation": [{"requested_commit": marker}]},
        {"validation": [{"candidate": {"commit": marker}}]},
        {"validation": [{"candidate": False}]},
        {"validation": [{"status": "tests-passed",
                         "finished_at": "2026-12-26T20:10:00Z"}]},
        {"validation": [{"status": "tests-failed",
                         "finished_at": "0001-01-01T00:00:00+01:00"}]},
        {"validation": [{"status": "tests-failed",
                         "finished_at": "9999-12-31T23:59:59-01:00"}]},
    ]
    for raw in cases:
        proc = subprocess.run(
            [sys.executable, str(path)], input=json.dumps(raw), text=True,
            capture_output=True,
        )
        assert proc.returncode == 65, raw
        assert proc.stdout == ""
        assert proc.stderr == "factory attendance: metadata unavailable\n"
