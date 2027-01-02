"""Regression for F-chiron-free-criticality-repeated-profile-digest-1.

The ticket sets a count, independent of machine speed. Profile.runcall forwards
one resolution to the real implementation and observes digest_obj without
patching the classifier or substituting a digest.
"""

from cProfile import Profile
from dataclasses import replace

import pytest

from factory_core import criticality
from factory_core.criticality import CriticalityProfile, CriticalityResolution, SurfaceControl
from factory_core.manifest import SegregationPolicy


def _ring(size: int) -> CriticalityProfile:
    return CriticalityProfile(
        surfaces=tuple(
            SurfaceControl(
                surface_id=f"tile-{i}",
                component_id="mosaic",
                criticality="standard",
                wrong_cost="Repaint the tiles",
                decided_by="reviewer",
                side_effect_surface_ids=(f"tile-{(i + 1) % size}",),
            )
            for i in range(size)
        )
    )


def _delegation(profile: CriticalityProfile) -> SegregationPolicy:
    return SegregationPolicy(
        delegated_classification_deciders=frozenset({(profile.content_digest, "reviewer", 10, 20)})
    )


def _resolve_counted(
    profile: CriticalityProfile,
    roots: tuple[str, ...],
    policy: SegregationPolicy,
    evaluated_at: int,
) -> tuple[CriticalityResolution, int]:
    calls = Profile(builtins=False)
    result = calls.runcall(
        criticality.resolve_criticality, profile, roots, policy, evaluated_at=evaluated_at
    )
    count = sum(
        entry.callcount
        for entry in calls.getstats()
        if entry.code is criticality.digest_obj.__code__
    )
    return result, count


@pytest.mark.parametrize("size", [256, 512])
def test_ring_hashes_the_full_profile_once_regardless_of_cycle_length(size: int) -> None:
    """Rehashing per visit or dropping part of the ring must fail."""
    profile = _ring(size)
    policy = _delegation(profile)

    result, count = _resolve_counted(profile, ("tile-0",), policy, 15)

    assert count == 1
    assert result.surface_ids == tuple(sorted(f"tile-{i}" for i in range(size)))
    assert result.highest_criticality == "standard"
    assert result.reports == ()
    assert result.blocking_issues == ()


def test_each_resolution_recomputes_the_digest_and_checks_the_delegation_window() -> None:
    """A shared digest skips work on later calls. A shared decision can outlive the grant."""
    profile = _ring(2)
    policy = _delegation(profile)
    denied = ("classification-decider-invalid:tile-1", "classification-decider-invalid:tile-0")

    # Repeat identical inputs before crossing the inclusive validity boundaries.
    for when, expected, reports in (
        (10, "standard", ()),
        (10, "standard", ()),
        (20, "standard", ()),
        (21, "critical", denied),
        (9, "critical", denied),
    ):
        result, count = _resolve_counted(profile, ("tile-1",), policy, when)
        assert count == 1, when
        assert result.surface_ids == ("tile-0", "tile-1")
        assert tuple(s.effective_criticality for s in result.surfaces) == (expected, expected)
        assert result.highest_criticality == expected
        assert result.reports == reports
        assert result.blocking_issues == ()


def test_delegation_binds_unvisited_controls_and_only_the_named_decider() -> None:
    """Hashing just the closure or trusting every decider would admit an unreviewed tile."""
    first, second = _ring(2).surfaces
    second = replace(second, decided_by="other", required_evidence_ids=frozenset({"swatch"}))
    spare = replace(first, surface_id="spare", side_effect_surface_ids=())
    profile = CriticalityProfile(surfaces=(first, second, spare))
    policy = _delegation(profile)
    changed = replace(profile, surfaces=(first, second, replace(spare, wrong_cost="Replace grout")))

    reviewed, reviewed_count = _resolve_counted(profile, ("tile-0",), policy, 15)
    revised, revised_count = _resolve_counted(changed, ("tile-0",), policy, 15)

    assert reviewed_count == revised_count == 1
    assert reviewed.surface_ids == revised.surface_ids == ("tile-0", "tile-1")
    assert tuple(s.effective_criticality for s in reviewed.surfaces) == ("standard", "critical")
    assert reviewed.reports == ("classification-decider-invalid:tile-1",)
    assert tuple(s.effective_criticality for s in revised.surfaces) == ("critical", "critical")
    assert revised.reports == (
        "classification-decider-invalid:tile-0",
        "classification-decider-invalid:tile-1",
    )
    for result in (reviewed, revised):
        assert result.highest_criticality == "critical"
        assert result.blocking_issues == ()
        assert result.surfaces[0].required_evidence_ids == criticality.BASE_REQUIRED_EVIDENCE_IDS
        assert result.surfaces[1].required_evidence_ids == (
            criticality.BASE_REQUIRED_EVIDENCE_IDS | {"swatch"}
        )


def test_empty_and_unknown_roots_skip_hashing() -> None:
    """Characterization of the empty traversal. Eager hashing adds work to both cases."""
    profile = _ring(2)
    policy = _delegation(profile)

    unknown, unknown_count = _resolve_counted(profile, (" OTHER ", "other"), policy, 15)
    empty, empty_count = _resolve_counted(profile, (), policy, 15)

    assert unknown_count == empty_count == 0
    assert unknown.surface_ids == ("other",)
    assert unknown.highest_criticality == "critical"
    assert unknown.reports == ("surface-unclassified:other",)
    assert unknown.blocking_issues == ()
    assert empty.surface_ids == ()
    assert empty.highest_criticality == "critical"
    assert empty.reports == ()
    assert empty.blocking_issues == ("disturbed-surfaces-missing",)
