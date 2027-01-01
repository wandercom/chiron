"""U-chiron-3691-1 regression (A5). Later draft edits must never rewrite a rehearsal."""

import json
from collections.abc import Mapping
from operator import delitem, setitem
from random import Random
from types import MappingProxyType
from typing import Any

import pytest

from factory_core.build_plan import BuildPlanReport

_PHASES = ("product-specification", "architecture", "operational-maturity")


def _digest(character: str) -> str:
    return "sha256:" + character * 64


def _phases(architecture: str) -> dict[str, str]:
    return {
        "product-specification": _digest("1"),
        "architecture": _digest(architecture),
        "operational-maturity": _digest("3"),
    }


def _snapshot(
    phases: Mapping[str, str],
    step_ids: tuple[str, ...] = ("tune", "blend", "return"),
    covered: int = 2,
    links: int = 3,
    issues: tuple[str, ...] = (),
) -> tuple[BuildPlanReport, dict[str, Any]]:
    # Record the caller's values before construction, independent of either report or export.
    expected = {
        "ready": not issues,
        "catalog_digest": _digest("a"),
        "plan_digest": _digest("b"),
        "phase_artifact_digests": dict(phases),
        "verified_step_ids": list(step_ids),
        "covered_expectation_count": covered,
        "verified_oracle_link_count": links,
        "issues": list(issues),
    }
    report = BuildPlanReport(
        not issues, _digest("a"), _digest("b"), phases, step_ids, covered, links, issues
    )
    assert phases == expected["phase_artifact_digests"]
    return report, expected


def _assert_snapshot(
    report: BuildPlanReport, expected: dict[str, Any], *, context: str = "rehearsal"
) -> None:
    readback = json.loads(json.dumps(report.to_dict()))
    assert readback == expected, context
    # Python equality alone would accept 1 for true and 2.0 for an integer count.
    assert readback["ready"] is expected["ready"]
    assert type(readback["covered_expectation_count"]) is int
    assert type(readback["verified_oracle_link_count"]) is int
    assert list(readback["phase_artifact_digests"]) == sorted(expected["phase_artifact_digests"])
    assert report.ready is expected["ready"]
    assert report.catalog_digest == expected["catalog_digest"]
    assert report.plan_digest == expected["plan_digest"]
    assert report.phase_artifact_digests == expected["phase_artifact_digests"], context
    assert report.verified_step_ids == tuple(expected["verified_step_ids"])
    assert report.covered_expectation_count == expected["covered_expectation_count"]
    assert report.verified_oracle_link_count == expected["verified_oracle_link_count"]
    assert report.issues == tuple(expected["issues"])


@pytest.mark.parametrize(("before", "after"), [("2", "4"), ("4", "2")])
@pytest.mark.parametrize("copy_input", [False, True], ids=["reused", "copied"])
def test_architecture_digest_survives_draft_revision(before, after, copy_input):
    """Re-reading the ticket example in either direction must return the first digest."""
    draft = _phases(before)
    report, expected = _snapshot(draft.copy() if copy_input else draft)
    _assert_snapshot(report, expected)

    draft["architecture"] = _digest(after)
    _assert_snapshot(report, expected)


def test_read_only_input_view_is_captured_at_construction():
    """Even a read-only view follows its owner's edits unless the report takes a copy."""
    draft = _phases("2")
    report, expected = _snapshot(MappingProxyType(draft))
    draft.clear()
    _assert_snapshot(report, expected)


@pytest.mark.parametrize(
    ("edit", "args"),
    [
        pytest.param(setitem, ("architecture", _digest("4")), id="replace"),
        pytest.param(setitem, ("sound-check", _digest("5")), id="insert"),
        pytest.param(delitem, ("product-specification",), id="delete"),
    ],
)
def test_report_rejects_direct_phase_edits(edit, args):
    """A detached but writable dictionary would still let a reader change the evidence."""
    draft = _phases("2")
    report, expected = _snapshot(draft)
    phases = report.phase_artifact_digests
    with pytest.raises(TypeError):
        edit(phases, *args)
    assert draft == expected["phase_artifact_digests"]
    _assert_snapshot(report, expected)


def test_editing_export_cannot_rewrite_report():
    """A caller changing one to_dict result must leave subsequent exports intact."""
    report, expected = _snapshot(_phases("2"))
    exported = report.to_dict()
    exported["phase_artifact_digests"]["architecture"] = _digest("4")
    _assert_snapshot(report, expected)


def _random_digest(rng: Random) -> str:
    return f"sha256:{rng.getrandbits(256):064x}"


def _edit_draft(draft: dict[str, str], rng: Random) -> None:
    if not draft:
        draft.update(_phases(rng.choice("24")))
    elif rng.randrange(6) == 0:
        draft.clear()
    elif rng.randrange(3) == 0:
        del draft[rng.choice(tuple(draft))]
    else:
        # A new phase must stay out of both reports even if all original keys are intact.
        draft[rng.choice((*_PHASES, "sound-check"))] = _random_digest(rng)


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("copy_input", [False, True], ids=["reused", "copied"])
def test_original_and_revised_reports_survive_draft_reuse(seed, copy_input):
    """Neither a lazy copy nor a shared snapshot can retain both versions through 50 edits."""
    rng = Random(seed)
    instrument = rng.choice(("flute", "horn", "viola"))
    step_ids = (f"{instrument}-tune", "drum-blend", f"{instrument}-return")
    draft = {phase: _random_digest(rng) for phase in _PHASES}
    original = _snapshot(draft.copy() if copy_input else draft, step_ids)
    draft[rng.choice(_PHASES)] = _random_digest(rng)
    revised = _snapshot(
        draft.copy() if copy_input else draft,
        (*reversed(step_ids), "drum-reprise"),
        covered=seed,
        links=2 * seed,
        issues=("return cue missing", "blend cue missing"),
    )

    # A report that waits until first read to copy the draft has already lost its version.
    for action in range(1, 51):
        _edit_draft(draft, rng)
        _assert_snapshot(*original, context=f"original after edit {action}")
        _assert_snapshot(*revised, context=f"revised after edit {action}")
