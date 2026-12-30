"""S-chiron-211-1. Keeper holds must identify the evidence behind the latest checks for a commit."""

import json

import pytest

from harness.keeper_validation import Validation, recorded

COMMIT = "a" * 40
EARLY = "2026-01-01T10:00:00+00:00"
LATE = "2026-01-01T11:00:00+00:00"


def check(status, finished=EARLY, command="unit"):
    return {"candidate": {"commit": COMMIT}, "command": ["check", command],
            "finished_at": finished, "status": status}


def write_result(root, folder, body):
    path = root / "validation" / folder / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_timeout_blocks_validation_and_names_the_check(tmp_path):
    write_result(tmp_path, "slow", json.dumps(check("tests-timed-out")))
    assert recorded(tmp_path, COMMIT) == Validation(
        "validation-failed", ("validation/slow/result.json",))


def test_pass_cannot_hide_damage_or_appear_among_unreadable_paths(tmp_path):
    write_result(tmp_path, "broken", "{")
    write_result(tmp_path, "good", json.dumps(check("tests-passed")))
    write_result(tmp_path, "truncated", '{"candidate":')
    assert recorded(tmp_path, COMMIT) == Validation(
        "validation-unreadable",
        ("validation/broken/result.json", "validation/truncated/result.json"))


@pytest.mark.parametrize("status", ["tests-failed", "tests-timed-out"])
def test_damage_cannot_override_a_known_failure(tmp_path, status):
    write_result(tmp_path, "broken", "{")
    write_result(tmp_path, "failed", json.dumps(check(status)))
    assert recorded(tmp_path, COMMIT) == Validation(
        "validation-failed", ("validation/failed/result.json",))


@pytest.mark.parametrize("field", ["candidate", "status"])
def test_missing_required_field_is_reported_as_unreadable(tmp_path, field):
    result = check("tests-passed")
    del result[field]
    write_result(tmp_path, "incomplete", json.dumps(result))
    assert recorded(tmp_path, COMMIT) == Validation(
        "validation-unreadable", ("validation/incomplete/result.json",))


@pytest.mark.parametrize("candidate", [{}, None, []], ids=["missing-commit", "null", "array"])
def test_invalid_candidate_is_reported_as_unreadable(tmp_path, candidate):
    result = check("tests-passed")
    result["candidate"] = candidate
    write_result(tmp_path, "invalid", json.dumps(result))
    assert recorded(tmp_path, COMMIT) == Validation(
        "validation-unreadable", ("validation/invalid/result.json",))


def test_swapping_completion_times_reverses_the_same_commands_outcome(tmp_path):
    # Keep both directories in place so even an arbitrary traversal sees the same pair.
    for failed_at, passed_at, reason in [
        (EARLY, LATE, "needs-independent-validation"),
        (LATE, EARLY, "validation-failed"),
    ]:
        write_result(tmp_path, "a", json.dumps(check("tests-failed", failed_at)))
        write_result(tmp_path, "z", json.dumps(check("tests-passed", passed_at)))
        assert recorded(tmp_path, COMMIT) == Validation(
            reason, ("validation/a/result.json", "validation/z/result.json"))


@pytest.mark.parametrize("rerun", ["unit", "integration"])
def test_successful_rerun_cannot_clear_another_commands_failure(tmp_path, rerun):
    write_result(tmp_path, "a", json.dumps(check("tests-failed")))
    write_result(tmp_path, "b", json.dumps(check("tests-failed", command="integration")))
    write_result(tmp_path, "c", json.dumps(check("tests-passed", LATE, command=rerun)))
    assert recorded(tmp_path, COMMIT) == Validation(
        "validation-failed", ("validation/a/result.json", "validation/b/result.json",
                              "validation/c/result.json"))


def test_successful_rerun_leaves_only_damaged_evidence_unreadable(tmp_path):
    write_result(tmp_path, "z", json.dumps(check("tests-timed-out", EARLY)))
    write_result(tmp_path, "broken", "{")
    write_result(tmp_path, "a", json.dumps(check("tests-passed", LATE)))
    assert recorded(tmp_path, COMMIT) == Validation(
        "validation-unreadable", ("validation/broken/result.json",))
