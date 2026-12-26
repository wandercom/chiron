"""Exact synthetic v2 collision fan-out boundary; no giant diagnostic output."""

import copy

import pytest

from factory_core.arch_feedback import evaluate
from tests.test_independent_arch_feedback import case, event, label, pin, prediction, sha


def bounded_fixture(variants):
    c = case()
    initial = c["observations"][0]
    observations = []
    for i in range(100):
        o = copy.deepcopy(initial)
        o["blob"] = pin("bounded-blob-" + str(i))
        o["prediction"] = prediction(o)
        observations.append(o)
    c["observations"] = observations
    rows = [event(observations[i % 100], "collision-id") for i in range(variants)]
    for i, row in enumerate(rows):
        row["evidence_pin"] = pin("bounded-evidence-" + str(i))
    # Include an unknown variant without removing known coverage.
    rows[-1]["label_key"] = pin("unknown-label")
    assert len({row["label_key"] for row in rows} & {label(o) for o in observations}) == 100
    # A duplicate must consume no additional projection reference.
    c["events"] = rows + [copy.deepcopy(rows[0])]
    return c, variants


def test_exact_100000_deduplicated_row_references_accepted():
    c, variants = bounded_fixture(1000)
    result = evaluate(c)
    # No full result repr, secondary digest serialization or second evaluation.
    assert len(result["rows"]) == 100
    assert sum(len(row["rejected_dependencies"]) for row in result["rows"]) == 100000
    assert all(len(row["rejected_dependencies"]) == variants for row in result["rows"])
    assert len(result["quarantine"]) == variants
    assert result["summary"]["quarantined_events"] == 1
    assert all(row["reason"] == "conflicting-feedback" for row in result["rows"])
    assert result["authority"] == "none" and result["dispatch"] is False
    del result, c


def test_over_limit_100100_deduplicated_references_refuses_atomically():
    c, _ = bounded_fixture(1001)
    with pytest.raises(ValueError):
        evaluate(c)


def test_unknown_only_collision_variants_have_zero_row_fanout():
    c = case()
    o = c["observations"][0]
    events = [
        dict(
            event(o, "unknown-collision"),
            label_key=pin("unknown-" + str(i)),
            evidence_pin=pin("unknown-evidence-" + str(i)),
        )
        for i in range(1001)
    ]
    c["events"] = events + [copy.deepcopy(events[0])]
    result = evaluate(c)
    (row,) = result["rows"]
    assert not row["rejected_dependencies"]
    assert row["route"] == "known_confirmed"
    assert len(result["quarantine"]) == len(events)
    expected = {sha(e) for e in events}
    assert {q["event_digest"] for q in result["quarantine"]} == expected
    assert all(q["reason"] == "duplicate-conflict" for q in result["quarantine"])
