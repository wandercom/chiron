"""Post-seal precise cap and collision precedence witness, synthetic only."""

import pytest

from factory_core.arch_feedback import evaluate
from tests.test_independent_arch_feedback import case, event, pin, sha
from tests.test_independent_arch_feedback_amend04 import bounded_fixture


def test_exact_cap_plus_one_ordinary_known_label_rejection_refuses():
    c, _ = bounded_fixture(1000)
    o = c["observations"][0]
    rejected = event(o, "one-extra")
    rejected["adapter_verified"] = False
    c["events"].append(rejected)
    with pytest.raises(ValueError):
        evaluate(c)


def test_collision_precedence_counts_otherwise_invalid_chain_once_per_payload():
    c = case()
    o = c["observations"][0]
    one = event(o, "same-id", operation="revise", predecessor="missing")
    two = dict(one, evidence_pin=pin("second-otherwise-invalid-chain"))
    c["events"] = [one, two]
    result = evaluate(c)
    (row,) = result["rows"]
    assert row["reason"] == "conflicting-feedback"
    expected = [
        {"event_id": "same-id", "reason": "duplicate-conflict", "event_digest": sha(e)}
        for e in (one, two)
    ]
    expected.sort(key=lambda r: r["event_digest"])
    assert row["rejected_dependencies"] == expected
    assert result["quarantine"] == expected
    assert result["summary"]["quarantined_events"] == 1
    assert sum(row["active_votes"].values()) == 0
