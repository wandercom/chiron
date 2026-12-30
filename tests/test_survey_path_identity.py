"""Host filenames retain their identity across promotion and attestation."""

from random import Random

import pytest

from factory_core.criticality import CRITICALITY_CRITICAL, CriticalityProfile
from factory_core.manifest import SegregationPolicy
from factory_core.promotion import (
    PromotionRequest,
    decide_promotion,
    promotion_attestation_subject,
)

EAST = "east/bloom.md"
WEST = "west/bloom.md"
WARNING = "disturbed-surface-unmapped-critical:"


def _accounting(paths: tuple[str, ...], bindings: dict[str, str]) -> dict[str, list[str]]:
    request = PromotionRequest(
        candidate_digest="a" * 64,
        lane="capability",
        changed_paths=paths,
        surface_map=bindings,
    )
    profile = CriticalityProfile()
    decision = decide_promotion(request, SegregationPolicy(), profile).to_dict()
    subject = promotion_attestation_subject(request, profile)
    surfaces = decision["surfaces"]
    return {
        "warnings": sorted(r for r in decision["reports"] if r.startswith(WARNING)),
        "surfaces": sorted(s["surface_id"] for s in surfaces),
        "implicit_critical": sorted(
            s["surface_id"]
            for s in surfaces
            if s["surface_id"].startswith("path:") and s["criticality"] == CRITICALITY_CRITICAL
        ),
        "recorded": sorted(subject["changed_paths"]),
    }


def test_leading_space_does_not_borrow_exact_binding() -> None:
    assert _accounting((" east/bloom.md",), {EAST: "bloom"}) == {
        "warnings": ["disturbed-surface-unmapped-critical: east/bloom.md"],
        "surfaces": ["path: east/bloom.md"],
        "implicit_critical": ["path: east/bloom.md"],
        "recorded": [" east/bloom.md"],
    }


def test_exact_match_has_no_unmapped_warning() -> None:
    assert _accounting((EAST,), {EAST: "bloom"}) == {
        "warnings": [],
        "surfaces": ["bloom"],
        "implicit_critical": [],
        "recorded": [EAST],
    }


@pytest.mark.parametrize("path", [WEST, "East/bloom.md"])
def test_same_basename_cannot_claim_east_binding(path: str) -> None:
    assert _accounting((path,), {EAST: "bloom"}) == {
        "warnings": [WARNING + path],
        "surfaces": ["path:" + path],
        "implicit_critical": ["path:" + path],
        "recorded": [path],
    }


@pytest.mark.parametrize("seed", range(10))
def test_distinct_paths_survive_mixed_diffs(seed: int) -> None:
    """Trimming or normalizing labels would merge distinct paths in one diff."""
    rng = Random(seed)
    pool = (EAST, " " + EAST, EAST + " ", WEST, WEST + " ", WEST + "\t", "East/bloom.md")
    failures = []
    for action in range(50):
        paths = tuple(rng.sample(pool, rng.randint(2, len(pool))))
        bound = rng.choice((EAST, WEST))
        unmapped = [path for path in paths if path != bound]
        implicit = sorted("path:" + path for path in unmapped)
        expected = {
            "warnings": sorted(WARNING + path for path in unmapped),
            "surfaces": sorted(implicit + (["bloom"] if bound in paths else [])),
            "implicit_critical": implicit,
            "recorded": sorted(paths),
        }
        actual = _accounting(paths, {bound: "bloom"})
        if actual != expected:
            failures.append((action, paths, bound, actual, expected))
    assert not failures, (seed, len(failures), failures[0])
