"""Regression for U-chiron-3667-1. Duplicate observations must not erase location evidence.

Every declaration is observed. Only one listing is extra, regardless of
the number or order of observations of that (source, target, relation).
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


def _assert_report(result: FidelityResult, key: _FlowKey, location: str) -> None:
    report = result.to_dict()
    assert result.status == report["status"] == "violated"
    assert result.blocked is report["blocked"] is True
    assert result.stale_declarations == ()
    assert len(result.mismatches) == len(report["mismatches"]) == 1

    mismatch = result.mismatches[0]
    assert (mismatch.source, mismatch.target, mismatch.relation) == key
    for exported in (report["mismatches"][0], mismatch.to_dict()):
        assert mismatch.reason == exported["reason"] == "source_flow_not_declared"
        assert (exported["source"], exported["target"], exported["relation"]) == key
        if location:
            assert (mismatch.location, exported.get("location")) == (location, location)
        else:
            assert mismatch.location == ""
            assert "location" not in exported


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
            _assert_report(result, _EXTRA, expected)


@pytest.mark.parametrize("seed", range(150, 160))
def test_location_survives_duplicate_and_reordered_observations(seed: int) -> None:
    """A location lost to a blank or borrowed from a similar flow fails at that step."""
    target = f"leaf/{seed}"
    key = ("register", target, "lists")
    neighbors = (("index", target, "lists"), ("register", target, "reads"))
    delta, matches = _matched_listings(_LISTINGS + neighbors)
    tag = f"mark-{seed}"
    for facts in _observation_history(Random(seed), matches, SourceFlowFact(*key, tag)):
        _assert_report(check_delta_fidelity(delta, facts), key, tag)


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
