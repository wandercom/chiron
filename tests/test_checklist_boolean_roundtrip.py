"""Regression for U-chiron-2716-1. Only genuine booleans can describe an observation.

The same malformed field is tried against both kinds of evidence. Otherwise a
reader that silently coerces it to the opposite boolean can look safe just
because the evidence no longer matches.
"""

import json
from copy import deepcopy
from pathlib import Path
from random import Random
from typing import Any

import pytest

from factory_core.checklist import ChecklistItemResult, ChecklistReport, verify_checklist
from factory_core.evidence import EvidenceIntegrity
from factory_core.manifest import digest_obj
from factory_runtime.promotion_gate import PromotionGateError, render
from tests.conftest import promoting_promotion_inputs, write_promoting_chain

ITEM = "reed/1"
SUBJECT = digest_obj({"candidate": "reed"})


def _bound_record(
    passed: bool, item_id: str = ITEM, *, detail: str = "", recorded_at: int = 1
) -> dict[str, Any]:
    # Bind the original observation independently of the reader and verifier.
    body = {
        "checklist_item_id": item_id,
        "subject_digest": SUBJECT,
        "passed": passed,
        "detail": detail,
        "recorded_at": recorded_at,
    }
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    item = ChecklistItemResult(
        id=item_id,
        passed=passed,
        detail=detail,
        recorded_at=recorded_at,
        evidence=evidence,
    )
    raw = json.loads(json.dumps(item.to_dict()))
    assert raw["passed"] is passed
    assert raw["evidence"]["body"]["passed"] is passed
    assert raw["evidence"]["claimed_digest"] == evidence.claimed_digest
    return raw


def _checked_report(item_id: str, *items: ChecklistItemResult) -> ChecklistReport:
    """The JSON view must preserve each count and the IDs behind it."""
    report = verify_checklist((item_id,), items, SUBJECT)
    assert report.required_item_ids == (item_id,)
    display = json.loads(json.dumps(report.to_dict()))
    assert display["satisfied"] is report.satisfied
    assert display["required_item_ids"] == [item_id]
    assert display["satisfied_item_ids"] == list(report.satisfied_item_ids)
    assert display["failures"] == list(report.failures)
    assert display["gaps"] == list(report.gaps)
    assert display["integrity_issues"] == list(report.integrity_issues)
    assert display["reports"] == list(report.reports)
    return report


def _assert_boolean(raw: dict[str, Any], passed: bool, item_id: str = ITEM) -> None:
    evidence = deepcopy(raw["evidence"])
    item = ChecklistItemResult.from_dict(raw)
    assert item.passed is passed
    encoded = item.to_dict()
    assert encoded["passed"] is passed
    assert encoded["evidence"] == evidence
    report = _checked_report(item_id, item)
    assert report.satisfied is passed
    assert report.satisfied_item_ids == ((item_id,) if passed else ())
    assert report.failures == (() if passed else (f"checklist-item-failed:{item_id}",))
    assert report.gaps == ()
    assert report.integrity_issues == ()


def _assert_integrity_issue(item: ChecklistItemResult, item_id: str) -> None:
    report = _checked_report(item_id, item)
    assert report.satisfied is False
    assert report.satisfied_item_ids == ()
    assert any(issue.strip() for issue in report.integrity_issues), report


def _assert_malformed(raw: dict[str, Any], item_id: str = ITEM) -> None:
    try:
        item = ChecklistItemResult.from_dict(raw)
    except ValueError:
        # An explicit refusal must survive a second read of the same input.
        with pytest.raises(ValueError):
            ChecklistItemResult.from_dict(raw)
    else:
        _assert_integrity_issue(item, item_id)


def test_textual_false_cannot_reuse_reed_passing_evidence() -> None:
    """Changing just true to "false" used to leave the checklist satisfied."""
    original = _bound_record(True)
    _assert_boolean(deepcopy(original), True)
    changed = deepcopy(original)
    changed["passed"] = "false"
    _assert_malformed(changed)


@pytest.mark.parametrize("passed", [True, False])
def test_bound_boolean_round_trips_as_one_credit_or_one_failure(passed: bool) -> None:
    _assert_boolean(_bound_record(passed), passed)


@pytest.mark.parametrize("passed", [True, False])
def test_flipping_a_boolean_cannot_rebind_the_old_evidence(passed: bool) -> None:
    raw = _bound_record(passed)
    flipped = not passed
    raw["passed"] = flipped
    item = ChecklistItemResult.from_dict(raw)
    assert item.passed is flipped
    _assert_integrity_issue(item, ITEM)


def test_absent_item_remains_one_missing_gap() -> None:
    report = _checked_report(ITEM)
    assert report.satisfied is False
    assert report.satisfied_item_ids == ()
    assert report.gaps == ("checklist-item-missing:reed/1",)
    assert report.failures == ()
    assert report.integrity_issues == ()


def test_missing_passed_cannot_default_to_either_boolean() -> None:
    for passed in (False, True):
        raw = _bound_record(passed)
        del raw["passed"]
        _assert_malformed(raw)


@pytest.mark.parametrize(
    "token",
    [
        '"false"',
        '"true"',
        '"False"',
        '" false "',
        '"0"',
        '""',
        "null",
        "0",
        "1",
        "-1",
        "0.0",
        "1.0",
        "[]",
        "[false]",
        "{}",
        '{"passed":false}',
    ],
)
def test_non_boolean_json_cannot_count_as_a_bound_observation(token: str) -> None:
    for passed in (True, False):
        raw = _bound_record(passed)
        raw["passed"] = json.loads(token)
        _assert_malformed(raw)


@pytest.mark.parametrize("seed", range(10))
def test_reordered_updates_and_rereads_cannot_transfer_credit(seed: int) -> None:
    """A previous read or an edit on another copy must not change this outcome."""
    rng = Random(seed)
    item_id = f"reed/{seed + 1}"
    detail = f"sample {rng.randrange(1000)}"
    recorded_at = rng.randint(2, 10000)
    passing = _bound_record(True, item_id, detail=detail, recorded_at=recorded_at)
    failing = _bound_record(False, item_id, detail=detail, recorded_at=recorded_at)
    changed = deepcopy(passing)
    changed["passed"] = "false"
    updates: list[tuple[bool | str, dict[str, Any]]] = [
        (True, passing),
        (False, failing),
        ("false", changed),
    ]
    rng.shuffle(updates)

    for order in (updates, reversed(updates)):
        current: dict[str, Any] = {}
        for expected, update in order:
            current.update(deepcopy(update))
            for _ in range(2):
                if isinstance(expected, bool):
                    _assert_boolean(current, expected, item_id)
                else:
                    _assert_malformed(current, item_id)


@pytest.mark.parametrize("missing", [False, True], ids=["textual-false", "missing"])
def test_promotion_cannot_publish_a_pass_for_invalid_gates(tmp_path: Path, missing: bool) -> None:
    """An otherwise promotable request must refuse or persist an integrity block."""
    control = tmp_path / "runs" / "control"
    changed = tmp_path / "runs" / "changed"
    control.mkdir(parents=True)
    changed.mkdir()
    write_promoting_chain(control)
    inputs: dict[str, Any] = promoting_promotion_inputs()
    (control / "promotion_inputs.json").write_text(json.dumps(inputs), encoding="utf-8")
    assert render(control)["allowed"] is True
    written = json.loads((control / "promotion_verdict.json").read_text(encoding="utf-8"))
    assert written["allowed"] is True

    edited = deepcopy(inputs)
    required = edited["profile"]["required_gate_ids"]
    gate = next(row for row in edited["request"]["gates"] if row["id"] in required)
    assert gate["passed"] is True
    if missing:
        del gate["passed"]
    else:
        gate["passed"] = "false"
    (changed / "promotion_inputs.json").write_text(json.dumps(edited), encoding="utf-8")
    verdict = changed / "promotion_verdict.json"
    try:
        decision = render(changed)
    except PromotionGateError as error:
        assert "promotion-inputs-malformed" in str(error)
        assert not verdict.exists()
    else:
        persisted = json.loads(verdict.read_text(encoding="utf-8"))
        for result in (decision, persisted):
            assert result["allowed"] is False
            assert result["disposition"] == "block"
            reasons = result["reasons"]
            assert any(reason.startswith("checklist-integrity:") for reason in reasons), reasons
