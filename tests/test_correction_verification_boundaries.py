"""S-chiron-243-1 requires correction reports to expose each blocker independently."""

from dataclasses import replace

from factory_core.correction import (
    BASELINE_RESULT_FAILED,
    BASELINE_RESULT_PASSED,
    CONTROL_GREEN_NOW,
    CONTROL_RECOGNITION_CHECK,
    CONTROL_RED_NOW,
    CONTROL_ROUTE_HUMAN,
    FAILURE_RELATION_DEFECT,
    REPRODUCTION_REPRODUCED,
    ControlObservation,
    CorrectionRecord,
    ReproductionRecord,
    verify_correction,
)
from factory_core.evidence import EvidenceIntegrity
from factory_core.manifest import digest_obj


def _record(environment_id: str = "sandbox-7") -> CorrectionRecord:
    reproduction = ReproductionRecord(
        defect_id="empty-input",
        result=REPRODUCTION_REPRODUCED,
        environment_id=environment_id,
        disposable_environment=True,
        recorded_before_repair=True,
    )
    # Bind even the incomplete record so a digest mismatch cannot mask a missing ID.
    body = reproduction.authority_body()
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    return CorrectionRecord(
        defect_id=reproduction.defect_id,
        baseline_available=True,
        reproduction=replace(reproduction, evidence=evidence),
        controls=(
            ControlObservation(
                test_id="reject-empty",
                declared_role=CONTROL_RED_NOW,
                baseline_result=BASELINE_RESULT_FAILED,
                failure_relation=FAILURE_RELATION_DEFECT,
            ),
            ControlObservation(
                test_id="accept-valid",
                declared_role=CONTROL_GREEN_NOW,
                baseline_result=BASELINE_RESULT_PASSED,
            ),
        ),
    )


def test_unrecorded_failure_relation_requires_review_and_cannot_count_as_negative() -> None:
    record = _record()
    forcing, guard = record.controls
    unexplained = replace(forcing, failure_relation="")

    report = verify_correction(replace(record, controls=(unexplained, guard)))

    (item,) = [c for c in report.classifications if c.test_id == forcing.test_id]
    assert item.disposition == CONTROL_ROUTE_HUMAN
    assert item.reason == "red-now-failure-relation-unrecorded"
    assert report.failures == ("negative-control-unsatisfied",)
    assert report.gaps == report.integrity_issues == ()
    assert report.gate_reasons == (
        "control-classification-ambiguous:reject-empty:red-now-failure-relation-unrecorded",
    )
    assert report.satisfied is False


def test_passing_red_now_requires_recognition_check_and_leaves_negative_unsatisfied() -> None:
    record = _record()
    forcing, guard = record.controls
    # A recorded defect relation cannot make a passing baseline catch the defect.
    passing = replace(forcing, baseline_result=BASELINE_RESULT_PASSED)

    report = verify_correction(replace(record, controls=(passing, guard)))

    (item,) = [c for c in report.classifications if c.test_id == forcing.test_id]
    assert item.disposition == CONTROL_RECOGNITION_CHECK
    assert report.failures == ("negative-control-unsatisfied",)
    assert report.gaps == report.integrity_issues == ()
    assert report.gate_reasons == ("recognition-check:reject-empty",)
    assert report.satisfied is False


def test_ambiguous_observation_alone_blocks_otherwise_satisfied_controls() -> None:
    record = _record()
    assert verify_correction(record).satisfied is True
    extra = replace(record.controls[1], test_id="check-spaces", declared_role="")

    report = verify_correction(replace(record, controls=(*record.controls, extra)))

    (item,) = [c for c in report.classifications if c.test_id == extra.test_id]
    assert item.disposition == CONTROL_ROUTE_HUMAN
    assert item.reason == "control-role-undeclared"
    assert report.gate_reasons == (
        "control-classification-ambiguous:check-spaces:control-role-undeclared",
    )
    assert report.gaps == report.failures == report.integrity_issues == ()
    assert report.satisfied is False


def test_duplicate_is_classified_once_and_integrity_alone_blocks_satisfaction() -> None:
    record = _record()
    forcing, guard = record.controls

    report = verify_correction(replace(record, controls=(forcing, guard, forcing)))

    assert sorted(c.test_id for c in report.classifications) == ["accept-valid", "reject-empty"]
    assert report.integrity_issues == ("control-observation-duplicate:reject-empty",)
    assert report.gaps == report.failures == report.gate_reasons == ()
    assert report.satisfied is False


def test_bound_reproduction_without_environment_id_leaves_a_gap() -> None:
    report = verify_correction(_record(environment_id=""))

    assert report.gaps == ("reproduction-environment-unrecorded",)
    assert report.failures == report.integrity_issues == report.gate_reasons == ()
    assert report.satisfied is False
