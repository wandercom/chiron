"""Independent Amendment02 receipt and threshold tests, synthetic only."""

import copy

import pytest

from factory_core.arch_feedback import evaluate
from tests.test_independent_arch_feedback import (
    calibration,
    case,
    event,
    inspect,
    label,
    only,
    pin,
    prediction,
    sha,
    threshold,
)


@pytest.mark.parametrize("fault", ["fork", "collision"])
def test_every_rejected_payload_pinned_to_affected_decision_and_outer_receipt(fault):
    c = case()
    o = c["observations"][0]
    first = event(o)
    revise = event(o, "event-2", operation="revise", predecessor=first["id"], at=2)
    if fault == "fork":
        rejected = event(o, "event-3", operation="revise", predecessor=first["id"], at=3)
    else:
        rejected = dict(first, verdict="legitimate")
    c["events"] = [first, revise, rejected]
    row, result = only(c)
    assert row["reason"] == "conflicting-feedback"
    assert row["active_votes"]["confirmed"] == 0
    digests = {sha(e) for e in c["events"]}
    assert {e["event_digest"] for e in row["rejected_dependencies"]} == digests
    assert {e["event_digest"] for e in result["quarantine"]} == digests
    c["events"].append(copy.deepcopy(rejected))
    c["events"].reverse()
    assert inspect(c) == result
    c["events"] = [first, revise, dict(rejected, evidence_pin=pin("changed-rejected-evidence"))]
    changed, changed_result = only(c)
    assert changed["reason"] == row["reason"]
    assert changed["decision_receipt"] != row["decision_receipt"]
    assert changed_result["receipt_digest"] != result["receipt_digest"]


def test_unknown_label_rejected_payload_only_changes_outer_receipt():
    c = case()
    o = c["observations"][0]
    unknown = dict(event(o), label_key=pin("not-observed"))
    c["events"] = [unknown]
    row, outer = only(c)
    assert row["rejected_dependencies"] == []
    assert outer["quarantine"] == [
        {"event_id": unknown["id"], "reason": "unknown-label", "event_digest": sha(unknown)}
    ]
    unknown["evidence_pin"] = pin("new-unknown-pin")
    changed_row, changed_outer = only(c)
    assert row == changed_row
    assert outer["receipt_digest"] != changed_outer["receipt_digest"]


@pytest.mark.parametrize("verdict", ["confirmed", "legitimate"])
def test_exact_family_verdict_policy_and_measured_calibration_both_required(verdict):
    c = case()
    o = c["observations"][0]
    o["prediction"] = prediction(o, verdict)
    desired = next(t for t in c["policy"]["thresholds"] if t["verdict"] == verdict)
    measured = next(t for t in c["calibrations"] if t["verdict"] == verdict)
    known, _ = only(c)
    assert known["route"] == "known_" + verdict
    assert known["threshold_digest"] == sha(desired)
    assert known["calibration_digest"] == sha(measured)
    c["policy"]["thresholds"] = [t for t in c["policy"]["thresholds"] if t is not desired]
    denied, _ = only(c)
    assert denied["route"] == "review_required"
    assert denied["reason"] == denied["calibration_status"] == "missing-threshold"
    c["policy"]["thresholds"].append(desired)
    c["calibrations"] = [m for m in c["calibrations"] if m is not measured]
    absent, _ = only(c)
    assert absent["route"] == "review_required" and absent["reason"] == "missing-calibration"


def test_opposite_verdict_and_other_family_cannot_pool_sample_or_precision():
    c = case()
    o = c["observations"][0]
    weak = next(m for m in c["calibrations"] if m["verdict"] == "confirmed")
    weak.update(effective_n=1, precision_lower_bps=1)
    c["calibrations"].append(
        dict(calibration(), family="other", effective_n=999999, precision_lower_bps=10000)
    )
    strong = next(m for m in c["calibrations"] if m["verdict"] == "legitimate")
    strong.update(effective_n=999999, precision_lower_bps=10000)
    row, _ = only(c)
    assert row["route"] == "review_required" and row["reason"] == "insufficient-calibration"
    o["prediction"] = prediction(o, "legitimate")
    legitimate, _ = only(c)
    assert legitimate["route"] == "known_legitimate"


def test_independent_threshold_order_and_explicit_stricter_bound():
    c = case()
    first, result = only(c)
    c["policy"]["thresholds"].reverse()
    assert inspect(c) == result
    required = next(t for t in c["policy"]["thresholds"] if t["verdict"] == "confirmed")
    required["minimum_support_bps"] = 9201
    strict, _ = only(c)
    assert strict["route"] == "review_required" and strict["reason"] == "insufficient-calibration"
    assert strict["threshold_digest"] != first["threshold_digest"]
    assert strict["decision_receipt"] != first["decision_receipt"]


@pytest.mark.parametrize("verdict", ["confirmed", "legitimate"])
def test_exploration_retains_unchanged_counterfactual_and_selection_probability(verdict):
    c = case()
    o = c["observations"][0]
    o["prediction"] = prediction(o, verdict)
    original, _ = only(c)
    c["policy"]["exploration_bps"] = 10000
    drawn, _ = only(c)
    assert drawn["label_key"] == label(o) == original["label_key"]
    assert drawn["exploration_selected"] is True and drawn["exploration_bps"] == 10000
    assert drawn["would_have_route"] == original["route"] == "known_" + verdict
    assert drawn["would_have_reason"] == original["reason"] == "fixture-model-calibrated"
    assert drawn["route"] == "review_required" and drawn["reason"] == "exploration"


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate-threshold",
        "self-threshold",
        "threshold-missing",
        "calibration-verdict-missing",
        "threshold-uncertain",
    ],
)
def test_old_and_new_schema_cannot_be_mixed(fault):
    c = case()
    if fault == "duplicate-threshold":
        c["policy"]["thresholds"].append(threshold())
    elif fault == "self-threshold":
        c["calibrations"][0]["minimum_n"] = 1
    elif fault == "threshold-missing":
        del c["policy"]["thresholds"]
    elif fault == "calibration-verdict-missing":
        del c["calibrations"][0]["verdict"]
    else:
        c["policy"]["thresholds"][0]["verdict"] = "uncertain"
    with pytest.raises(ValueError):
        evaluate(c)
