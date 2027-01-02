"""U-chiron-1550-1 regression tests for host filenames in promotion and attestation.

The host supplies literal filenames. Only the first matching plan pattern can
replace one with a label. Each unmatched name owns its own Critical evidence.
"""

from dataclasses import replace
from random import Random

import pytest

from factory_core.criticality import (
    BASE_REQUIRED_EVIDENCE_IDS,
    CRITICALITY_CRITICAL,
    CRITICALITY_STANDARD,
    CriticalityProfile,
    SurfaceControl,
)
from factory_core.manifest import SegregationPolicy, digest_obj
from factory_core.promotion import (
    DISPOSITION_BLOCK,
    EvidenceIntegrity,
    Monitor,
    PromotionRequest,
    SurfaceObservation,
    decide_promotion,
    promotion_attestation_subject,
)
from factory_core.provenance import (
    CLAIM_MONITOR,
    PHASE_OPERATIONAL_MATURITY,
    IntentItem,
    PhaseArtifact,
    ProvenanceBundle,
    ProvenanceClaim,
)

CANDIDATE = digest_obj({"revision": "sprout"})
EAST = "east/bloom.md"
WEST = "west/bloom.md"
WARNING = "disturbed-surface-unmapped-critical:"


def _accounting(paths: tuple[str, ...], bindings: dict[str, str]) -> dict[str, list[str]]:
    request = PromotionRequest(
        candidate_digest=CANDIDATE,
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
    """Trimming would suppress the warning and record a different file."""
    assert _accounting((" east/bloom.md",), {EAST: "bloom"}) == {
        "warnings": ["disturbed-surface-unmapped-critical: east/bloom.md"],
        "surfaces": ["path: east/bloom.md"],
        "implicit_critical": ["path: east/bloom.md"],
        "recorded": [" east/bloom.md"],
    }


def test_exact_match_has_no_unmapped_warning() -> None:
    """Treating every filename as unmapped would lose the ordinary binding."""
    assert _accounting((EAST,), {EAST: "bloom"}) == {
        "warnings": [],
        "surfaces": ["bloom"],
        "implicit_critical": [],
        "recorded": [EAST],
    }


@pytest.mark.parametrize("path", [WEST, "East/bloom.md"])
def test_same_basename_cannot_claim_east_binding(path: str) -> None:
    """Basename matching or case folding would give a sibling the wrong identity."""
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


@pytest.mark.parametrize(
    ("path", "surface"),
    [(" " + EAST, "dew"), (EAST + " ", "dusk"), (EAST, "garden"), ("East/bloom.md", "mist")],
)
def test_first_matching_pattern_sees_the_literal_filename(path: str, surface: str) -> None:
    """Trimming, sorting patterns, or preferring exact matches changes the winner."""
    bindings = {
        " " + EAST: "dew",
        EAST + " ": "dusk",
        "east/*.md*": "garden",
        EAST: "bloom",
        "East/bloom.md": "mist",
    }
    request = PromotionRequest.from_dict(
        {
            "candidate_digest": CANDIDATE,
            "lane": "capability",
            "changed_paths": [path],
            "surface_map": bindings.copy(),
        }
    )
    profile = CriticalityProfile()
    decision = decide_promotion(request, SegregationPolicy(), profile)
    subject = promotion_attestation_subject(request, profile)
    assert [s.surface_id for s in decision.surfaces] == [surface]
    assert f"disturbed-surface-derived:{surface}" in decision.reports
    assert not any(r.startswith(WARNING) for r in decision.reports)
    assert subject["changed_paths"] == [path]
    assert subject["surface_map"] == bindings


@pytest.mark.parametrize(
    "paths",
    [("bud", "leaf"), (" ", "\t", "leaf", "Leaf", "leaf ", "leaf\n", "leaf\u00a0")],
    ids=["ordinary", "whitespace"],
)
def test_no_map_preserves_even_whitespace_only_filenames(paths: tuple[str, ...]) -> None:
    """A nonempty host filename cannot vanish as a blank label during decoding."""
    request = PromotionRequest.from_dict(
        {"candidate_digest": CANDIDATE, "lane": "capability", "changed_paths": list(paths)}
    )
    profile = CriticalityProfile()
    decision = decide_promotion(request, SegregationPolicy(), profile).to_dict()
    subject = promotion_attestation_subject(request, profile)
    assert sorted(subject["changed_paths"]) == sorted(paths)
    assert "surface-map-missing" in decision["reports"]
    assert sorted(r for r in decision["reports"] if r.startswith(WARNING)) == sorted(
        WARNING + path for path in paths
    )
    implicit = sorted(("path:" + path, CRITICALITY_CRITICAL) for path in paths)
    assert sorted((s["surface_id"], s["criticality"]) for s in decision["surfaces"]) == implicit
    resolution = decision["criticality"]
    resolved = [(s["surface_id"], s["effective_criticality"]) for s in resolution["surfaces"]]
    assert sorted(resolved) == implicit
    assert sorted(r for r in resolution["reports"] if r.startswith("surface-unclassified:")) == [
        "surface-unclassified:" + surface_id for surface_id, _ in implicit
    ]


@pytest.mark.parametrize("sibling", [WEST, " " + EAST])
def test_profile_obligations_stay_with_their_surface(sibling: str) -> None:
    """A Standard binding cannot downgrade its unobserved Critical sibling."""
    control = SurfaceControl(
        surface_id="bloom",
        component_id="garden",
        criticality=CRITICALITY_STANDARD,
        decided_by="review-role",
        wrong_cost="A missing bloom can be restored from the planting plan.",
        required_evidence_ids=frozenset({"planting-plan"}),
    )
    policy = SegregationPolicy(
        human_ids=frozenset({"review-role"}), human_aliases={"review-role": "review-role"}
    )
    profile = CriticalityProfile(surfaces=(control,))
    request = PromotionRequest(
        candidate_digest=CANDIDATE,
        lane="capability",
        changed_paths=(EAST, sibling),
        surface_map={EAST: " Bloom "},
    )
    decision = decide_promotion(request, policy, profile)
    implicit = "path:" + sibling
    assert not decision.allowed and decision.disposition == DISPOSITION_BLOCK
    assert decision.highest_criticality == CRITICALITY_CRITICAL
    assert not any(r.startswith("surface-id-reserved:") for r in decision.reasons)
    assert f"surface-unclassified:{implicit}" in decision.reports
    assert f"critical-gap:{implicit}:surface-observation-missing" in decision.reasons
    assert sorted(
        (s.surface_id, s.criticality, set(s.required_evidence_ids)) for s in decision.surfaces
    ) == [
        ("bloom", CRITICALITY_STANDARD, BASE_REQUIRED_EVIDENCE_IDS | {"planting-plan"}),
        (implicit, CRITICALITY_CRITICAL, BASE_REQUIRED_EVIDENCE_IDS),
    ]

    # A profile cannot turn an implicit path into a declared Standard surface.
    reserved = replace(control, surface_id=implicit)
    invalid = decide_promotion(request, policy, CriticalityProfile(surfaces=(control, reserved)))
    assert not invalid.allowed and invalid.disposition == DISPOSITION_BLOCK
    assert f"surface-id-reserved:{implicit}" in invalid.reasons


@pytest.mark.parametrize("sibling", [WEST, " " + EAST, EAST + " ", "East/bloom.md"])
def test_attestation_cannot_be_reused_for_a_sibling_on_the_same_surface(sibling: str) -> None:
    """A matching glob does not make a different spelling the same decision input."""
    profile = CriticalityProfile()
    policy = SegregationPolicy()
    request = PromotionRequest(
        candidate_digest=CANDIDATE,
        lane="capability",
        changed_paths=(EAST,),
        surface_map={"*": "bloom"},
    )
    body = promotion_attestation_subject(request, profile)
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    attested = replace(request, evidence=evidence)
    original = decide_promotion(attested, policy, profile)
    assert not any(r.startswith("attestation-") for r in original.reasons)
    assert "attestation-missing" not in original.surfaces[0].gaps

    changed = replace(attested, changed_paths=(sibling,))
    replay = decide_promotion(changed, policy, profile)
    assert [s.surface_id for s in replay.surfaces] == ["bloom"]
    assert not replay.allowed and replay.disposition == DISPOSITION_BLOCK
    assert "attestation-subject-mismatch" in replay.reasons


@pytest.mark.parametrize(("failed", "flaked"), [("y", "z"), ("X", "x "), ("x ", "X")])
@pytest.mark.parametrize("raw", [False, True], ids=["constructor", "from_dict"])
def test_observations_belong_only_to_their_filenames(failed: str, flaked: str, raw: bool) -> None:
    """Folding IDs would combine two findings or transfer them to the unobserved file."""
    live_id, flake_id = "path:" + failed, "path:" + flaked
    if raw:
        request = PromotionRequest.from_dict(
            {
                "candidate_digest": CANDIDATE,
                "lane": "capability",
                "changed_paths": ["x", failed, flaked],
                "observations": [
                    {"surface_id": live_id, "live_result": "failed"},
                    {"surface_id": flake_id, "flake_count": 1},
                ],
            }
        )
    else:
        request = PromotionRequest(
            candidate_digest=CANDIDATE,
            lane="capability",
            changed_paths=("x", failed, flaked),
            observations=(
                SurfaceObservation(surface_id=live_id, live_result="failed"),
                SurfaceObservation(surface_id=flake_id, flake_count=1),
            ),
        )

    profile = CriticalityProfile()
    decision = decide_promotion(request, SegregationPolicy(), profile)
    subject = promotion_attestation_subject(request, profile)
    expected = [(live_id, "failed", 0), (flake_id, "missing", 1)]
    assert sorted(
        (o["surface_id"], o["live_result"], o["flake_count"]) for o in subject["observations"]
    ) == sorted(expected)
    missing = "surface-observation-missing"
    assert [s.surface_id for s in decision.surfaces if missing in s.gaps] == ["path:x"]
    assert sorted(
        (s.surface_id, s.live_result, s.flake_count)
        for s in decision.surfaces
        if missing not in s.gaps
    ) == sorted(expected)
    assert not decision.allowed and decision.disposition == DISPOSITION_BLOCK
    assert [r for r in decision.reasons if r.endswith(":surface-observation-missing")] == [
        "critical-gap:path:x:surface-observation-missing"
    ]
    assert [r for r in decision.reasons if r.endswith(":live-verification-failed")] == [
        f"negative-evidence:{live_id}:live-verification-failed"
    ]
    assert [r for r in decision.reasons if r.endswith(":critical-test-flaked:1")] == [
        f"negative-evidence:{flake_id}:critical-test-flaked:1"
    ]


def _monitored_request(sibling: str, raw: bool) -> PromotionRequest:
    # Give both monitors a resolvable criterion so coverage depends on the path alone.
    item = IntentItem(item_id="coverage", canonical_statement="Report every missing bloom.")
    artifact = PhaseArtifact(
        artifact_id="garden-checks",
        phase=PHASE_OPERATIONAL_MATURITY,
        version="1",
        source_digest=digest_obj({"criterion": item.canonical_statement}),
        human_ratifier="review-role",
        validator_ratifier="validation-role",
        items=(item,),
    )
    reference = artifact.backreference(item)
    claim = ProvenanceClaim(claim_id="coverage", kind=CLAIM_MONITOR, backreference=reference)
    provenance = ProvenanceBundle(
        artifacts=(artifact,),
        claims=(claim,),
        trusted_artifact_digests={artifact.artifact_id: artifact.content_digest},
    )
    records = [
        {
            "monitor_id": name,
            "surface_id": "path:" + path,
            "derivation": "specification",
            "authorship": "generated",
            "author_identity": "generator",
        }
        for name, path in (("first", "x"), ("second", sibling))
    ]
    if raw:
        return PromotionRequest.from_dict(
            {
                "candidate_digest": CANDIDATE,
                "lane": "capability",
                "changed_paths": ["x", sibling],
                "provenance": provenance.to_dict(),
                "monitors": [{**m, "backreference": reference.to_dict()} for m in records],
            }
        )
    return PromotionRequest(
        candidate_digest=CANDIDATE,
        lane="capability",
        changed_paths=("x", sibling),
        provenance=provenance,
        monitors=tuple(Monitor(**m, backreference=reference) for m in records),
    )


@pytest.mark.parametrize("sibling", ["y", "X", "x "])
@pytest.mark.parametrize("raw", [False, True], ids=["constructor", "from_dict"])
def test_monitors_cover_only_their_recorded_filenames(sibling: str, raw: bool) -> None:
    """Merged monitor targets would mask a missing monitor or leave a false gap."""
    request = _monitored_request(sibling, raw)
    profile = CriticalityProfile()
    policy = SegregationPolicy()
    subject = promotion_attestation_subject(request, profile)
    targets = [("first", "path:x"), ("second", "path:" + sibling)]
    assert sorted((m["monitor_id"], m["surface_id"]) for m in subject["monitors"]) == targets
    complete = decide_promotion(request, policy, profile)
    assert complete.monitors is not None and complete.monitors.satisfied
    assert sorted(complete.monitors.monitor_ids) == ["first", "second"]
    assert complete.monitors.surface_gaps == ()
    assert sorted(s.surface_id for s in complete.surfaces) == sorted(sid for _, sid in targets)
    assert not any(r.endswith(":monitor-coverage-missing") for r in complete.reasons)

    for removed, uncovered in targets:
        remaining = tuple(m for m in request.monitors if m.monitor_id != removed)
        partial = decide_promotion(replace(request, monitors=remaining), policy, profile)
        assert partial.monitors is not None
        assert not partial.monitors.satisfied
        assert partial.monitors.surface_gaps == ((uncovered, "monitor-coverage-missing"),)
        assert [s.surface_id for s in partial.surfaces if "monitor-coverage-missing" in s.gaps] == [
            uncovered
        ]
        assert [r for r in partial.reasons if r.endswith(":monitor-coverage-missing")] == [
            f"critical-gap:{uncovered}:monitor-coverage-missing"
        ]
