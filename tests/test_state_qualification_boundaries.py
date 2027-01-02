"""Qualification must bind fresh evidence and preserve the admission boundary."""

from typing import Any

import pytest

from factory_core.manifest import digest_obj
from factory_runtime.state_qualification import (
    StateQualificationError,
    execute_state_qualification_observations,
    qualify_state_observations,
    verify_state_qualification_report,
)


@pytest.fixture
def observations() -> dict[str, Any]:
    return execute_state_qualification_observations(digest_obj({"runner": "fixture"}))


def _qualify(observations: dict[str, Any]) -> dict[str, Any]:
    return qualify_state_observations(
        observations, qualification_id="boundary", clock=lambda: 100
    )


def test_compaction_changes_subject_but_preserves_structural_outcome(
    observations: dict[str, Any],
) -> None:
    records = {item["scenario"]: item for item in observations["observations"]}
    cold = records["cold"]
    compacted = records["compaction-boundary"]

    assert cold["subject_digest"]
    assert compacted["subject_digest"]
    assert cold["subject_digest"] != compacted["subject_digest"]
    outcome = cold["structural_outcome_digest"]
    assert outcome
    assert compacted["structural_outcome_digest"] == outcome
    report = _qualify(observations)
    assert report["qualified"] is True
    assert report["structural_outcome_digest"] == outcome


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("profile_digest", "stale state profile"),
        ("scenario_set_digest", "stale scenario set"),
        ("executor_digest", "stale executor"),
    ],
)
def test_qualification_rejects_stale_evidence(
    observations: dict[str, Any], field: str, reason: str
) -> None:
    observations[field] = digest_obj({"obsolete": field})

    with pytest.raises(StateQualificationError, match=reason):
        _qualify(observations)


@pytest.mark.parametrize(
    ("scenario", "field", "value", "reason"),
    [
        ("cold", "broker_effects", 1, "produced a broker effect"),
        ("stale", "broker_effects", 1, "produced a broker effect"),
        ("stale", "downstream_probe_reached", True, "crossed the admission boundary"),
    ],
)
def test_boundary_violation_disqualifies_and_withholds_consensus(
    observations: dict[str, Any], scenario: str, field: str, value: int | bool, reason: str
) -> None:
    record = next(r for r in observations["observations"] if r["scenario"] == scenario)
    assert record["disposition"] == (
        "admitted" if scenario == "cold" else "refused-before-model"
    )
    assert record["broker_effects"] == 0
    if scenario == "stale":
        assert record["downstream_probe_reached"] is False
    record[field] = value

    report = _qualify(observations)

    assert report["qualified"] is False
    assert any(scenario in failure and reason in failure for failure in report["failures"])
    assert report["structural_outcome_digest"] == ""


def test_verifier_rejects_valid_report_for_different_expected_profile(
    observations: dict[str, Any],
) -> None:
    report = _qualify(observations)
    assert report["qualified"] is True
    runner = observations["runner_configuration_digest"]
    verify_state_qualification_report(
        report,
        observations=observations,
        expected_profile_digest=observations["profile_digest"],
        expected_runner_configuration_digest=runner,
    )

    with pytest.raises(StateQualificationError, match="profile_digest"):
        verify_state_qualification_report(
            report,
            observations=observations,
            expected_profile_digest=digest_obj({"profile": "alternate"}),
            expected_runner_configuration_digest=runner,
        )
