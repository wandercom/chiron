"""Regression for U-chiron-3973-1 (T37, T44). Keep one review reason per distinct failure."""

from random import Random

import pytest

from factory_core.correction import (
    ControlObservation,
    CorrectionRecord,
    CorrectionReport,
    ReproductionRecord,
    verify_correction,
)
from factory_core.evidence import EvidenceIntegrity


def _verify(*guards: tuple[str, ...]) -> CorrectionReport:
    body = {
        "defect_id": "p7",
        "result": "reproduced",
        "environment_id": "box",
        "disposable_environment": True,
    }
    evidence = EvidenceIntegrity(
        body, "sha256:a4136e9b6c753659a0f251d32faca4b9aeeaa07d1492a8c5dccd7ec0c0d41768"
    )
    attempt = ReproductionRecord("p7", "reproduced", "box", True, True, evidence=evidence)
    ink = ControlObservation("ink", "negative", "failed", "defect")
    observations = tuple(ControlObservation(*guard) for guard in guards)
    return verify_correction(CorrectionRecord("p7", True, (ink, *observations), attempt))


def _guard_cases():
    # Each of five pairs per seed gets two conflicts in both orders, adjacent and
    # separated, plus a single pass and a duplicate pass. That gives 50 actions.
    conflicts = []
    passing = []
    for seed in range(3, 13):
        rng = Random(seed)
        for index in range(5):
            label = f"seed-{seed}-pair-{index}"
            if index == 0:
                guard_id = "fold" if seed == 3 else f"guard-{seed}"
                other_id = unrelated_id = guard_id
                other_role = unrelated_role = "green-now"
            else:
                guard_id = f"guard-{rng.randrange(1_000_000)}"
                spellings = (guard_id, f" {guard_id} ", f"\t{guard_id}")
                other_id, unrelated_id = rng.sample(spellings, 2)
                other_role, unrelated_role = rng.choices(("green-now", "positive"), k=2)
            passed = (other_id, other_role, "passed")
            defect = (other_id, other_role, "failed", "defect")
            unrelated = (unrelated_id, unrelated_role, "failed", "unrelated")
            suspected = f"suspected-over-constraint:{guard_id}"
            ambiguous = (
                f"control-classification-ambiguous:{guard_id}:"
                "green-now-guard-failed-on-defect-behavior"
            )
            passing.append(pytest.param(guard_id, passed, id=label))
            conflicts.append(
                pytest.param(guard_id, passed, unrelated, (suspected,), id=f"{label}-pass")
            )
            conflicts.append(
                pytest.param(
                    guard_id, defect, unrelated, (suspected, ambiguous), id=f"{label}-defect"
                )
            )
    return tuple(conflicts), tuple(passing)


CONFLICTS, PASSING = _guard_cases()


@pytest.mark.parametrize("guard_id, other, unrelated, reasons", CONFLICTS)
@pytest.mark.parametrize("reverse", [False, True], ids=["unrelated-last", "unrelated-first"])
@pytest.mark.parametrize("separated", [False, True], ids=["adjacent", "separated"])
def test_failure_keeps_its_review_reason_and_original_slot(
    guard_id: str,
    other: tuple[str, ...],
    unrelated: tuple[str, ...],
    reasons: tuple[str, ...],
    reverse: bool,
    separated: bool,
) -> None:
    """A pass cannot hide an unrelated failure, which in turn cannot hide a defect failure."""
    first, last = (unrelated, other) if reverse else (other, unrelated)
    ink = ("ink", "red-now", "satisfied")
    failed = (guard_id, "green-now", "suspected-over-constraint")
    if separated:
        # Surround the first occurrence so moving it to either end is visible.
        guards = [("seal", "green-now", "passed"), first, ("arch", "green-now", "passed"), last]
        expected = [
            ink,
            ("seal", "green-now", "satisfied"),
            failed,
            ("arch", "green-now", "satisfied"),
        ]
    else:
        guards = [first, last]
        expected = [ink, failed]

    report = _verify(*guards)

    # Each distinct failure requires exactly one reason, in either presentation order.
    assert report.gate_reasons in (reasons, reasons[::-1])
    assert report.integrity_issues == (f"control-observation-duplicate:{guard_id}",)
    actual = [(c.test_id, c.declared_role, c.disposition) for c in report.classifications]
    assert actual == expected
    guard = report.classifications[expected.index(failed)]
    assert guard.reason == "green-now-guard-failed-on-unrelated-behavior"
    assert report.satisfied is False


@pytest.mark.parametrize("guard_id, passed", PASSING)
@pytest.mark.parametrize("duplicate", [False, True], ids=["single", "identical-duplicate"])
def test_only_a_duplicate_blocks_an_otherwise_complete_record(
    guard_id: str, passed: tuple[str, ...], duplicate: bool
) -> None:
    """A second pass must block on integrity alone, never invent a failed guard."""
    report = _verify(passed, passed) if duplicate else _verify(passed)

    assert [(c.test_id, c.declared_role, c.disposition) for c in report.classifications] == [
        ("ink", "red-now", "satisfied"),
        (guard_id, "green-now", "satisfied"),
    ]
    assert report.gate_reasons == ()
    assert report.gaps == ()
    assert report.failures == ()
    issues = (f"control-observation-duplicate:{guard_id}",) if duplicate else ()
    assert report.integrity_issues == issues
    assert report.satisfied is (not duplicate)
