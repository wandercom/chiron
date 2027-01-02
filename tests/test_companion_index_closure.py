"""U-chiron-3803-1 regression tests for cross-references in companion volumes.

Every declaration contributes links and evidence. Only the first supplies classification.
Keeping report IDs in their returned order checks both sorting and uniqueness.
"""

from collections import Counter
from random import Random

import pytest

from factory_core.criticality import (
    BASE_REQUIRED_EVIDENCE_IDS,
    CriticalityProfile,
    SurfaceControl,
    resolve_criticality,
)
from factory_core.independence import (
    STRUCTURAL_MODE_ISOLATED,
    IndependenceRecord,
    StructuralModeRecord,
)
from factory_core.manifest import SegregationPolicy
from factory_core.promotion import PromotionRequest, SurfaceObservation, decide_promotion


def test_later_volume_reveals_a_critical_page_despite_the_duplicate():
    """The ticket's second fold supplies the only route to p2."""
    report = _resolve(_ticket())
    assert _summary(report) == (["fold", "p2"], "critical", ["surface-id-duplicate:fold"])
    assert report["surfaces"][0]["component_id"] == "i"


def test_reversing_volumes_preserves_the_page_and_duplicate_blocker():
    """Putting volume II first must still block, even though it already reaches p2."""
    first, second, page = _ticket()
    report = _resolve((second, page, first))
    assert _summary(report) == (["fold", "p2"], "critical", ["surface-id-duplicate:fold"])
    assert report["surfaces"][0]["component_id"] == "ii"


def test_distinct_indexes_do_not_share_pages_or_block():
    """Renaming the second index cuts the route from fold alone."""
    controls = _ticket(second_index="fold-ii")
    assert _summary(_resolve(controls)) == (["fold"], "standard", [])
    assert _summary(_resolve(controls, ("fold-ii",))) == (["fold-ii", "p2"], "critical", [])
    # Disturbing p2 directly as well as through its index must still list it once.
    combined = _resolve(controls, ("p2", "fold-ii", "fold"))
    assert _summary(combined) == (["fold", "fold-ii", "p2"], "critical", [])


def test_transitive_links_from_the_middle_declaration_survive_a_cycle():
    """The middle fold alone leads to the appendix. The shared cycle must appear once."""
    controls = (
        SurfaceControl("start", "i", "standard", "0", "cover", ("fold",)),
        SurfaceControl("fold", "i", "standard", "0", "index", ("p3", "shared")),
        SurfaceControl(" fold ", "ii", "standard", "0", "index", ("p2",)),
        SurfaceControl("fold", "iii", "standard", "0", "index", ("p1", "shared")),
        SurfaceControl("shared", "i", "standard", "0", "page", ("start",)),
        SurfaceControl("p1", "iii", "standard", "0", "page", ()),
        SurfaceControl("p2", "ii", "standard", "0", "page", ("appendix",)),
        SurfaceControl("p3", "i", "standard", "0", "page", ()),
        SurfaceControl("appendix", "ii", "critical", "0", "page", ()),
    )
    ids, highest, blockers = _summary(_resolve(controls, ("start",)))
    assert ids == ["appendix", "fold", "p1", "p2", "p3", "shared", "start"]
    assert highest == "critical"
    # With three declarations the contract specifies the offending ID, not a count.
    assert set(blockers) == {"surface-id-duplicate:fold"}


def test_first_declaration_supplies_classification_in_either_order():
    """Choosing the strongest, weakest or last declaration would misclassify one order."""
    low = SurfaceControl("tab", "i", "cosmetic", "0", "layout", ())
    high = SurfaceControl("tab", "ii", "critical", "0", "page", ())
    for controls, component, level, cost in (
        ((low, high), "i", "cosmetic", "layout"),
        ((high, low), "ii", "critical", "page"),
    ):
        report = _resolve(controls, ("tab",))
        assert _summary(report) == (["tab"], level, ["surface-id-duplicate:tab"])
        tab = report["surfaces"][0]
        assert tab["component_id"] == component
        assert tab["declared_criticality"] == level
        assert tab["wrong_cost"] == cost


@pytest.mark.parametrize(
    "first, second",
    [
        pytest.param(("campaign:monitor",), (), id="monitor-first"),
        pytest.param((), ("campaign:monitor",), id="monitor-last"),
        pytest.param(("campaign:monitor", "proof"), ("campaign:monitor", "proof"), id="both"),
        pytest.param((), (), id="no-campaigns"),
        pytest.param(("campaign:oracle", "index-proof"), ("campaign:live",), id="split"),
        pytest.param(("campaign:mutation",), ("page-proof",), id="mutation-and-named"),
    ],
)
def test_promotion_enforces_the_evidence_resolved_for_duplicate_pages(first, second):
    """Round three, T44. A duplicate already blocks, so check the gap for each receipt."""
    policy = SegregationPolicy(human_ids=frozenset({"0"}))
    # An unrelated page between declarations must neither split p2 nor add requirements.
    other = _page("iii", ("campaign:live", "other-proof"), "p3")
    profile = CriticalityProfile((_page("i", first), other, _page("ii", second, " P2 ")))
    report = resolve_criticality(profile, ("p2",), policy).to_dict()
    decision = decide_promotion(_missing_evidence_request(), policy, profile)

    selected = set(first) | set(second)
    required = BASE_REQUIRED_EVIDENCE_IDS | selected
    assert _summary(report) == (["p2"], "critical", ["surface-id-duplicate:p2"])
    assert set(report["surfaces"][0]["required_evidence_ids"]) == required
    assert not decision.allowed
    assert "criticality-profile-invalid:surface-id-duplicate:p2" in decision.reasons
    (page,) = decision.surfaces
    assert page.surface_id == "p2"
    assert set(page.required_evidence_ids) == required

    # A missing campaign on a critical page is optional exactly when nobody selected it.
    campaigns = {
        "campaign:monitor": "monitor-coverage-missing",
        "campaign:oracle": "oracle-silent",
        "campaign:live": "live-verification-missing",
        "campaign:mutation": "structural-depth-mutation-evidence-missing",
    }
    for campaign, gap in campaigns.items():
        mandatory = campaign in selected
        assert (gap in page.gaps) == mandatory
        assert (f"critical-gap:p2:{gap}" in decision.reasons) == mandatory
        assert (f"optional-test-evidence-missing:{gap}" in page.reports) == (not mandatory)
    for evidence in selected - campaigns.keys():
        assert f"critical-gap:p2:evidence-missing:{evidence}" in decision.reasons


def test_monitor_follows_the_page_reached_only_through_the_second_index():
    """A change to fold reaches p2, but only p2 selects a monitor."""
    profile = CriticalityProfile((*_ticket(), _page("i", ("campaign:monitor",))))
    policy = SegregationPolicy(human_ids=frozenset({"0"}))
    decision = decide_promotion(_missing_evidence_request("fold"), policy, profile)

    assert "critical-gap:p2:monitor-coverage-missing" in decision.reasons
    assert "fold:optional-test-evidence-missing:monitor-coverage-missing" in decision.reports
    assert "p2:optional-test-evidence-missing:monitor-coverage-missing" not in decision.reports
    requirements = {row.surface_id: row.required_evidence_ids for row in decision.surfaces}
    assert "campaign:monitor" in requirements["p2"]
    assert "campaign:monitor" not in requirements["fold"]


def test_profile_round_trip_preserves_evidence_by_declaration():
    """Serializing the union would erase the middle volume's sole monitor selection."""
    profile = CriticalityProfile(
        (_page("i", ("proof",)), _page("ii", ("campaign:monitor",)), _page("iii", ()))
    )
    moved = CriticalityProfile(
        (_page("i", ("proof",)), _page("ii", ()), _page("iii", ("campaign:monitor",)))
    )
    # Same components, classifications and effective requirements, different declarations.
    assert moved.content_digest != profile.content_digest
    restored = CriticalityProfile.from_dict(profile.to_dict())
    assert restored.content_digest == profile.content_digest

    declared = {"i": ["proof"], "ii": ["campaign:monitor"], "iii": []}
    for current in (profile, restored):
        rows = current.to_dict()["surfaces"]
        assert {row["component_id"]: row["required_evidence_ids"] for row in rows} == declared
        for control, volume in zip(current.surfaces, declared, strict=True):
            assert control.component_id == volume
            assert control.to_dict()["required_evidence_ids"] == declared[volume]
            assert control.required_evidence_ids == {"campaign:monitor", "proof"}


def test_removing_the_only_monitor_declaration_makes_coverage_optional_again():
    """A retained declaration must not inherit a removed volume's selection forever."""
    profile = CriticalityProfile((_page("i", ("campaign:monitor",)), _page("ii", ("proof",))))
    remaining = CriticalityProfile(profile.surfaces[1:])
    assert remaining.surfaces[0].required_evidence_ids == {"proof"}
    policy = SegregationPolicy(human_ids=frozenset({"0"}))
    decision = decide_promotion(_missing_evidence_request(), policy, remaining)
    (page,) = decision.surfaces
    assert "criticality-profile-invalid:surface-id-duplicate:p2" not in decision.reasons
    assert "critical-gap:p2:evidence-missing:proof" in decision.reasons
    assert "campaign:monitor" not in page.required_evidence_ids
    assert "monitor-coverage-missing" not in page.gaps
    assert "optional-test-evidence-missing:monitor-coverage-missing" in page.reports


def test_reference_transfer_and_undo():
    """Only moving p2 outside both folds should remove it. Undo must restore it."""
    names = {"i": "fold", "ii": "fold", "iii": "back"}
    links = {"i": {"p1", "p2"}, "ii": set(), "iii": set()}
    blocker = ["surface-id-duplicate:fold"]
    linked = (["fold", "p1", "p2"], "critical", blocker)
    unlinked = (["fold", "p1"], "standard", blocker)
    assert _index_report(names, links) == linked
    for source, destination, expected in (
        ("i", "ii", linked),
        ("ii", "iii", unlinked),
        ("iii", "ii", linked),
        ("ii", "i", linked),
    ):
        links[source].remove("p2")
        links[destination].add("p2")
        assert _index_report(names, links) == expected, (source, destination)


def test_edited_indexes_match_independent_page_references():
    """Detect lost or stale links, wrong maxima and missing or stale duplicate warnings."""
    mismatches = []
    for seed in range(10):
        rng = Random(seed)
        original = {"i": "fold", "ii": "fold", "iii": "tab", "iv": "tab", "v": "end"}
        names = original.copy()
        links = {volume: set() for volume in names}
        incoming = {page: set() for page in ("fold", "tab", "end", "p1", "p2", "p3")}
        # Each round edits three links, reverses the volumes, then splits or rejoins an ID.
        for edit in range(1, 51):
            if edit % 5 == 0:
                volume = rng.choice(("ii", "iv"))
                names[volume] = original[volume] if names[volume] == volume else volume
            elif edit % 5 == 4:
                names = dict(reversed(names.items()))
            else:
                volume = rng.choice(tuple(names))
                target = rng.choice(tuple(incoming))
                links[volume] ^= {target}
                incoming[target] ^= {volume}

            expected = _expected_report(names, incoming)
            actual = _index_report(names, links)
            if actual != expected:
                mismatches.append((seed, edit, expected, actual))
    assert not mismatches, (
        f"{len(mismatches)} mismatches. First (seed, edit, expected, actual) = {mismatches[0]}"
    )


def _ticket(second_index="fold"):
    return (
        SurfaceControl("fold", "i", "standard", "0", "index", ()),
        SurfaceControl(second_index, "ii", "standard", "0", "index", ("p2",)),
        SurfaceControl("p2", "ii", "critical", "0", "page", ()),
    )


def _page(volume, evidence, surface_id="p2"):
    return SurfaceControl(
        surface_id,
        volume,
        "critical",
        "0",
        "A lost link can erase a page.",
        required_evidence_ids=frozenset(evidence),
    )


def _missing_evidence_request(disturbed="p2"):
    # A mapped edit and an observation reach the campaign checks. Isolated mode
    # exposes the absence of mutation evidence alongside the other missing receipts.
    return PromotionRequest(
        changed_paths=("volume/edit",),
        surface_map={"volume/edit": disturbed},
        observations=(SurfaceObservation("p2"),),
        monitors=(),
        independence=IndependenceRecord(
            shared_context=False,
            channel_open=False,
            structural_mode=StructuralModeRecord(
                mode=STRUCTURAL_MODE_ISOLATED,
                decision_package_note="The contract alone defines page membership.",
            ),
        ),
    )


def _resolve(controls, disturbed=("fold",)):
    policy = SegregationPolicy(human_ids=frozenset({"0"}))
    return resolve_criticality(CriticalityProfile(controls), disturbed, policy).to_dict()


def _summary(report):
    return (
        [surface["surface_id"] for surface in report["surfaces"]],
        report["highest_criticality"],
        report["blocking_issues"],
    )


def _index_report(names, links):
    indexes = tuple(
        SurfaceControl(name, volume, "standard", "0", "index", tuple(sorted(links[volume])))
        for volume, name in names.items()
    )
    pages = (
        SurfaceControl("p1", "i", "standard", "0", "page", ()),
        SurfaceControl("p2", "ii", "critical", "0", "page", ()),
        SurfaceControl("p3", "iii", "cosmetic", "0", "page", ()),
    )
    ids, highest, blockers = _summary(_resolve(indexes + pages))
    return ids, highest, sorted(blockers)


def _expected_report(names, incoming):
    """A page belongs if any volume that cites it has a reachable index."""
    reached = {"fold"}
    while True:
        volumes = {volume for volume, name in names.items() if name in reached}
        additions = {page for page, owners in incoming.items() if owners & volumes} - reached
        if not additions:
            break
        reached.update(additions)

    # The root is standard and p2 is the only critical page.
    highest = "critical" if "p2" in reached else "standard"
    duplicates = sorted(
        f"surface-id-duplicate:{name}"
        for name, count in Counter(names.values()).items()
        if count > 1
    )
    return sorted(reached), highest, duplicates
