"""Regression for U-chiron-3973-1 and T37. A duplicate must not hide a red guard."""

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
    # Per seed, 15 conflicts in both orders and 10 passing guards with and without a copy.
    conflicts = []
    passing = []
    for seed in range(3, 13):
        rng = Random(seed)
        for index in range(10):
            label = f"seed-{seed}-pair-{index}"
            if index == 0:
                guard_id = "fold" if seed == 3 else f"guard-{seed}"
                pass_id = fail_id = guard_id
                pass_role = fail_role = "green-now"
            else:
                guard_id = f"guard-{rng.randrange(1_000_000)}"
                pass_id, fail_id = rng.sample((guard_id, f" {guard_id} ", f"\t{guard_id}"), 2)
                pass_role, fail_role = rng.choices(("green-now", "positive"), k=2)
            passed = (pass_id, pass_role, "passed")
            failed = (fail_id, fail_role, "failed", "unrelated")
            passing.append(pytest.param(guard_id, passed, id=label))
            conflicts.append(pytest.param(guard_id, (passed, failed), id=label))
            if index % 2 == 0:
                # A distinct guard makes moving the classification to the last slot visible.
                other = ("seal", "green-now", "passed")
                conflicts.append(
                    pytest.param(guard_id, (passed, other, failed), id=f"{label}-separated")
                )
    return tuple(conflicts), tuple(passing)


CONFLICTS, PASSING = _guard_cases()


@pytest.mark.parametrize("guard_id, guards", CONFLICTS)
@pytest.mark.parametrize("reverse", [False, True], ids=["pass-first", "fail-first"])
def test_failure_keeps_its_review_reason_and_original_slot(
    guard_id: str, guards: tuple[tuple[str, ...], ...], reverse: bool
) -> None:
    """Taking the first or last result loses a failure in one of the two orders."""
    report = _verify(*(guards[::-1] if reverse else guards))

    expected = [
        ("ink", "red-now", "satisfied"),
        (guard_id, "green-now", "suspected-over-constraint"),
    ]
    if len(guards) == 3:
        expected.append(("seal", "green-now", "satisfied"))
    assert report.gate_reasons == (f"suspected-over-constraint:{guard_id}",)
    assert report.integrity_issues == (f"control-observation-duplicate:{guard_id}",)
    actual = [(c.test_id, c.declared_role, c.disposition) for c in report.classifications]
    assert actual == expected
    assert report.classifications[1].reason == "green-now-guard-failed-on-unrelated-behavior"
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
