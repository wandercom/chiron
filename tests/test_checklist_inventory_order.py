"""A duplicate invalidates the checklist without erasing observed negative evidence."""

from copy import deepcopy
from random import Random

import pytest

from factory_core.checklist import ChecklistItemResult, verify_checklist


def _row(name: str, passed: bool) -> ChecklistItemResult:
    return ChecklistItemResult(id=name, passed=passed, detail="fold", recorded_at=1)


def _inventory(required: list[str], rows: list[ChecklistItemResult]):
    original = deepcopy((required, rows))
    report = verify_checklist(required, rows, "paper")
    assert (required, rows) == original
    assert verify_checklist(iter(required), rows, "paper") == report
    assert (required, rows) == original
    assert report.satisfied is False
    assert report.satisfied_item_ids == ()
    return (
        report.failures,
        report.integrity_issues,
        tuple(sorted(report.gaps)),
        report.reports,
    )


FAILED = ("checklist-item-failed:wing",)
DUPLICATE = ("checklist-item-duplicate:wing",)
UNCITED = ("checklist-item-evidence-missing:wing",)
OUTSIDE = ("checklist-item-outside-definition:kite",)


@pytest.mark.parametrize("first_passed", [True, False], ids=["pass-fail", "fail-pass"])
def test_duplicate_cannot_hide_a_failure(first_passed: bool) -> None:
    """Choosing only the first or last observation loses one of these failures."""
    rows = [_row("wing", first_passed), _row("wing", not first_passed)]
    assert _inventory(["wing"], rows) == (FAILED, DUPLICATE, UNCITED, ())


@pytest.mark.parametrize(
    ("passes", "failures", "issues"),
    [((False,), FAILED, ()), ((True, True), (), DUPLICATE)],
    ids=["single-failure", "two-passes"],
)
def test_failure_and_duplication_are_independent(passes, failures, issues) -> None:
    """A duplicate alone cannot create a failure or be necessary to report one."""
    rows = [_row("wing", passed) for passed in passes]
    assert _inventory(["wing"], rows) == (failures, issues, UNCITED, ())


@pytest.mark.parametrize("position", [0, 2], ids=["unknown-first", "unknown-last"])
def test_aliases_keep_all_diagnostics_around_unknown_rows(position: int) -> None:
    """Stopping at an unknown or treating an alias as unrelated drops diagnostics."""
    rows = [_row("wing", True), _row(" WING ", False)]
    rows.insert(position, _row("kite", True))
    gaps = (*UNCITED, "checklist-item-missing:tail")
    assert _inventory(["wing", "tail"], rows) == (FAILED, DUPLICATE, gaps, OUTSIDE)


@pytest.mark.parametrize("seed", range(10))
def test_inventory_after_each_edit(seed: int) -> None:
    """Reordering cannot hide a failure, and removing it cannot leave a stale one."""
    random = Random(seed)
    # One switch per observation or requirement makes the oracle independent of row order.
    passing = failing = outside = absent_tail = False
    mismatches = []
    for step in range(50):
        action = random.choice(("pass", "fail", "outside", "tail", "shuffle"))
        passing ^= action == "pass"
        failing ^= action == "fail"
        outside ^= action == "outside"
        absent_tail ^= action == "tail"

        required = ["wing", "tail"] if absent_tail else ["wing"]
        rows = []
        if passing:
            rows.append(_row("wing", True))
        if failing:
            rows.append(_row(random.choice(("wing", " Wing ")), False))
        if outside:
            rows.append(_row("kite", True))
        random.shuffle(rows)

        gaps: tuple[str, ...] = UNCITED if passing or failing else ("checklist-item-missing:wing",)
        if absent_tail:
            gaps = tuple(sorted((*gaps, "checklist-item-missing:tail")))
        expected = (
            FAILED if failing else (),
            DUPLICATE if passing and failing else (),
            gaps,
            OUTSIDE if outside else (),
        )
        actual = _inventory(required, rows)
        if actual != expected:
            mismatches.append((step, required, rows, actual, expected))

    assert not mismatches, (seed, mismatches)
