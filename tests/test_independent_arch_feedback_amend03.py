"""Fixture-v2 collision evidence binds every affected label, not unrelated rows."""

import copy

import pytest

from factory_core.arch_feedback import evaluate
from tests.test_independent_arch_feedback import case, event, inspect, label, pin, prediction, sha


def variant(o, name):
    other = copy.deepcopy(o)
    other["blob"] = pin(name)
    other["prediction"] = prediction(other)
    return other


@pytest.mark.parametrize("other_known", [True, False])
def test_every_affected_known_label_binds_all_collision_variants(other_known):
    c = case()
    a = c["observations"][0]
    b = variant(a, "other-blob")
    untouched = variant(a, "unrelated-blob")
    c["observations"].append(untouched)
    if other_known:
        c["observations"].append(b)
    first = event(a, "shared-event")
    second = event(b, "shared-event")
    c["events"] = [first, second]
    original = inspect(c)
    rows = {r["label_key"]: r for r in original["rows"]}
    affected = [label(a), label(b)] if other_known else [label(a)]
    expected = sorted(
        [
            {"event_id": first["id"], "reason": "duplicate-conflict", "event_digest": sha(e)}
            for e in [first, second]
        ],
        key=lambda q: (q["event_id"], q["reason"], q["event_digest"]),
    )
    for key in affected:
        assert rows[key]["rejected_dependencies"] == expected
        assert rows[key]["route"] == "review_required"
        assert rows[key]["reason"] == "conflicting-feedback"
        assert sum(rows[key]["active_votes"].values()) == 0
    assert original["quarantine"] == expected
    assert original["summary"]["quarantined_events"] == 1
    assert rows[label(untouched)]["rejected_dependencies"] == []
    assert rows[label(untouched)]["route"] == "known_confirmed"

    # Duplicating exact bytes or permuting input cannot redraw a decision.
    c["events"] = [copy.deepcopy(second), first, second]
    c["observations"].reverse()
    assert inspect(c) == original

    # The second variant's bytes change, without changing affected label set.
    second_changed = dict(second, evidence_pin=pin("changed-other-evidence"))
    c["events"] = [first, second_changed]
    changed = inspect(c)
    new_rows = {r["label_key"]: r for r in changed["rows"]}
    assert changed["receipt_digest"] != original["receipt_digest"]
    for key in affected:
        assert new_rows[key]["decision_receipt"] != rows[key]["decision_receipt"]
        assert {q["event_digest"] for q in new_rows[key]["rejected_dependencies"]} == {
            sha(first),
            sha(second_changed),
        }
    assert new_rows[label(untouched)] == rows[label(untouched)]


def test_prior_incompatible_fixture_mode_refused_not_silently_migrated():
    c = case()
    assert c["mode"] == "arch-feedback-fixture-v2"
    assert inspect(c)["mode"] == "arch-feedback-fixture-v2"
    c["mode"] = "arch-feedback-fixture-v1"
    with pytest.raises(ValueError):
        evaluate(c)
