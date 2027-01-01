"""Pin inclusive feedback limits and keep vote counts independent of weight."""

import pytest

from factory_core.arch_feedback import evaluate
from tests.test_independent_arch_feedback import case, event


@pytest.mark.parametrize(
    "metric,threshold_key",
    [
        ("effective_n", "minimum_n"),
        ("coverage_bps", "minimum_coverage_bps"),
        ("support_bps", "minimum_support_bps"),
    ],
)
@pytest.mark.parametrize(
    "offset,status,route,reason",
    [
        (0, "fixture-adequate", "known_confirmed", "fixture-model-calibrated"),
        (-1, "insufficient", "review_required", "insufficient-calibration"),
    ],
    ids=["at-minimum", "one-below"],
)
def test_calibration_minimum(metric, threshold_key, offset, status, route, reason):
    fixture = case()
    threshold = fixture["policy"]["thresholds"][0]
    prediction = fixture["observations"][0]["prediction"]
    record = prediction if metric == "support_bps" else fixture["calibrations"][0]
    record[metric] = threshold[threshold_key] + offset

    (row,) = evaluate(fixture)["rows"]
    assert row["calibration_status"] == status
    assert row["route"] == route
    assert row["reason"] == reason


def test_maximum_timestamp_is_accepted():
    fixture = case()
    fixture["events"] = [event(fixture["observations"][0], at=2**53 - 1)]
    result = evaluate(fixture)
    assert result["quarantine"] == []
    assert result["summary"]["active_votes"] == 1


def test_timestamp_above_maximum_is_rejected():
    fixture = case()
    fixture["events"] = [event(fixture["observations"][0], at=2**53)]
    with pytest.raises(ValueError):
        evaluate(fixture)


def test_duplicate_reviewer_repository_is_rejected():
    fixture = case()
    repos = fixture["reviewers"][0]["repos"]
    repos.append(repos[0])
    with pytest.raises(ValueError):
        evaluate(fixture)


def test_one_capped_vote_counts_once():
    fixture = case()
    fixture["events"] = [event(fixture["observations"][0], evaluator="r1")]
    result = evaluate(fixture)
    (row,) = result["rows"]
    assert row["weighted_votes"] == {"confirmed": 5, "legitimate": 0, "uncertain": 0}
    assert result["summary"]["active_votes"] == 1
