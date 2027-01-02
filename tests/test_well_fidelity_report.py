"""Regression for U-chiron-3667-1. Duplicate observations must not erase location evidence.

Every declaration is observed. Each extra (source, target, relation) warrants
one mismatch, regardless of the number or order of observations.
"""

from collections.abc import Iterator
from random import Random

import pytest

from factory_core.invariant_kernel import (
    CapabilityDelta,
    CapabilityFlow,
    FidelityResult,
    SourceFacts,
    SourceFlowFact,
    check_delta_fidelity,
)

_FlowKey = tuple[str, str, str]
_LISTINGS = (("register", "leaf/7", "lists"), ("register", "leaf/07", "lists"))
_EXTRA = ("register", "leaf/70", "lists")


def _matched_listings(
    declared: tuple[_FlowKey, ...],
) -> tuple[CapabilityDelta, tuple[SourceFlowFact, ...]]:
    delta = CapabilityDelta(id="listings", flows=tuple(CapabilityFlow(*key) for key in declared))
    matches = tuple(SourceFlowFact(*key, f"match-{i}") for i, key in enumerate(declared))
    return delta, matches


def _assert_report(result: FidelityResult, expected: dict[_FlowKey, str]) -> None:
    report = result.to_dict()
    assert result.status == report["status"] == "violated"
    assert result.blocked is report["blocked"] is True
    assert result.stale_declarations == ()
    assert not report.get("stale_declarations")

    # Count before indexing so duplicate mismatches cannot disappear in a lookup.
    assert len(result.mismatches) == len(report["mismatches"]) == len(expected)
    typed = {(m.source, m.target, m.relation): m for m in result.mismatches}
    exported = {(m["source"], m["target"], m["relation"]): m for m in report["mismatches"]}
    assert typed.keys() == exported.keys() == expected.keys()
    for key, location in expected.items():
        mismatch = typed[key]
        for row in (exported[key], mismatch.to_dict()):
            assert mismatch.reason == row["reason"] == "source_flow_not_declared"
            assert (row["source"], row["target"], row["relation"]) == key
            if location:
                assert (mismatch.location, row.get("location")) == (location, location), key
            else:
                # The export may omit an unknown location or leave it empty.
                assert mismatch.location == row.get("location", "") == "", key


@pytest.mark.parametrize(
    ("locations", "expected"),
    [
        pytest.param(("tag-70", ""), "tag-70", id="blank-last"),
        pytest.param(("", "tag-70"), "tag-70", id="blank-first"),
        pytest.param(("tag-70",), "tag-70", id="single-located"),
        pytest.param(("", ""), "", id="all-blank"),
        pytest.param(("tag-70", "tag-71"), "tag-71", id="conflict"),
        pytest.param(("tag-71", "tag-70"), "tag-70", id="conflict-reversed"),
    ],
)
def test_undeclared_listing_location_on_repeated_and_fresh_reads(
    locations: tuple[str, ...], expected: str
) -> None:
    """Blanks cannot erase or invent evidence. Two known locations still use the last."""
    for _copy in range(3):
        delta, matches = _matched_listings(_LISTINGS)
        extras = tuple(
            SourceFlowFact(*_EXTRA, tag) if tag else SourceFlowFact(*_EXTRA) for tag in locations
        )
        facts = SourceFacts(flows=matches + extras)
        for _read in range(2):
            result = check_delta_fidelity(delta, facts)
            _assert_report(result, {_EXTRA: expected})


@pytest.mark.parametrize("reverse", [False, True], ids=["lists-blank-last", "reads-blank-last"])
def test_locations_stay_with_their_undeclared_flow(reverse: bool) -> None:
    """A blank must never borrow evidence from a flow differing in just one field."""
    other_source = ("index", "leaf/70", "lists")
    other_target = ("register", "leaf/700", "lists")
    other_relation = ("register", "leaf/70", "reads")
    delta, matches = _matched_listings(_LISTINGS)
    extras = (
        SourceFlowFact(*_EXTRA, "tag-70"),
        SourceFlowFact(*other_source),
        SourceFlowFact(*other_target, "tag-700"),
        SourceFlowFact(*other_relation),
        SourceFlowFact(*_EXTRA),
        SourceFlowFact(*other_source),
        SourceFlowFact(*other_relation, "read-70"),
    )
    expected = {
        _EXTRA: "tag-70",
        other_source: "",
        other_target: "tag-700",
        other_relation: "read-70",
    }
    facts = SourceFacts(flows=matches + (extras[::-1] if reverse else extras))
    _assert_report(check_delta_fidelity(delta, facts), expected)


@pytest.mark.parametrize("seed", range(150, 160))
def test_location_survives_duplicate_and_reordered_observations(seed: int) -> None:
    """A location lost to a blank or borrowed from a similar flow fails at that step."""
    target = f"leaf/{seed}"
    key = ("register", target, "lists")
    neighbors = (("index", target, "lists"), ("register", target, "reads"))
    delta, matches = _matched_listings(_LISTINGS + neighbors)
    tag = f"mark-{seed}"
    for facts in _observation_history(Random(seed), matches, SourceFlowFact(*key, tag)):
        _assert_report(check_delta_fidelity(delta, facts), {key: tag})


def _observation_history(
    rng: Random, matches: tuple[SourceFlowFact, ...], located: SourceFlowFact
) -> Iterator[SourceFacts]:
    observations = [*matches, located]
    blank = SourceFlowFact(located.source, located.target, located.relation)

    # None of these actions changes the sole known location for the extra flow.
    actions = ["append blank", "insert blank", "repeat match", "reverse", "shuffle"] * 10
    rng.shuffle(actions)
    for action in actions:
        if action == "append blank":
            observations.append(blank)
        elif action == "insert blank":
            observations.insert(rng.randrange(len(observations)), blank)
        elif action == "repeat match":
            observations.append(rng.choice(matches))
        elif action == "reverse":
            observations.reverse()
        else:
            rng.shuffle(observations)
        yield SourceFacts(flows=tuple(observations))
