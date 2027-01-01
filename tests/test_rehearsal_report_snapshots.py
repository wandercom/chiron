"""U-chiron-3691-1 regression (A5). Later draft edits must never rewrite a rehearsal."""

import json
from collections import ChainMap
from collections.abc import Mapping
from contextlib import suppress
from operator import delitem, ior, methodcaller, setitem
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
    *,
    catalog: str = "a",
    plan: str = "b",
    copy_input: bool = False,
) -> tuple[BuildPlanReport, dict[str, Any]]:
    # Read by key before construction. dict(phases) can bypass a subclass's pending edits.
    expected = {
        "ready": not issues,
        "catalog_digest": _digest(catalog),
        "plan_digest": _digest(plan),
        "phase_artifact_digests": {phase: phases[phase] for phase in phases},
        "verified_step_ids": list(step_ids),
        "covered_expectation_count": covered,
        "verified_oracle_link_count": links,
        "issues": list(issues),
    }
    if copy_input:
        phases = dict(phases.items())
    report = BuildPlanReport(
        not issues, _digest(catalog), _digest(plan), phases, step_ids, covered, links, issues
    )
    assert dict(phases.items()) == expected["phase_artifact_digests"]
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
    for phase, digest in expected["phase_artifact_digests"].items():
        assert report.phase_artifact_digests[phase] == digest, context
    assert report.verified_step_ids == tuple(expected["verified_step_ids"])
    assert report.covered_expectation_count == expected["covered_expectation_count"]
    assert report.verified_oracle_link_count == expected["verified_oracle_link_count"]
    assert report.issues == tuple(expected["issues"])


@pytest.mark.parametrize(("before", "after"), [("2", "4"), ("4", "2")])
@pytest.mark.parametrize("copy_input", [False, True], ids=["reused", "copied"])
def test_architecture_digest_survives_draft_revision(before, after, copy_input):
    """Re-reading the ticket example in either direction must return the first digest."""
    draft = _phases(before)
    report, expected = _snapshot(draft, copy_input=copy_input)
    _assert_snapshot(report, expected)

    draft["architecture"] = _digest(after)
    _assert_snapshot(report, expected)


@pytest.mark.parametrize("copy_input", [False, True], ids=["reused", "copied"])
def test_read_only_input_view_is_captured_at_construction(copy_input):
    """A live view loses both versions if its owner clears it before the first read."""
    draft = _phases("2")
    view = MappingProxyType(draft)
    original = _snapshot(view, copy_input=copy_input)

    # A phase can disappear, and two different phases can have the same digest.
    del draft["operational-maturity"]
    draft["sound-check"] = draft["architecture"]
    revised = _snapshot(
        view, catalog="c", plan="d", issues=("missing phase",), copy_input=copy_input
    )
    draft.clear()
    _assert_snapshot(*original, context="original before the phase change")
    _assert_snapshot(*revised, context="revised with a different set of phases")


def test_empty_phase_snapshot_stays_empty_and_read_only():
    """Skipping an empty draft or substituting a writable default lets later phases leak in."""
    draft: dict[str, str] = {}
    report, expected = _snapshot(draft, (), covered=0, links=0, issues=("no phase digests",))
    draft.update(_phases("2"))
    _assert_snapshot(report, expected)

    with pytest.raises(TypeError):
        setitem(report.phase_artifact_digests, "architecture", _digest("4"))
    _assert_snapshot(report, expected)


class _PendingDraft(dict[str, str]):
    """Expose pending replacements for existing phases before saving them in the dict."""

    def __init__(self, pending: dict[str, str], saved: dict[str, str]) -> None:
        super().__init__(saved)
        self.pending = pending

    def __getitem__(self, phase: str) -> str:
        if phase in self.pending:
            return self.pending[phase]
        return super().__getitem__(phase)

    # Keep public reads consistent with lookup while the saved entries stay unchanged.
    get = Mapping.get
    items = Mapping.items
    values = Mapping.values


@pytest.mark.parametrize(("before", "after"), [("2", "4"), ("4", "2")])
@pytest.mark.parametrize(
    "draft_type", [_PendingDraft, ChainMap], ids=["dict-subclass", "chain-map"]
)
@pytest.mark.parametrize("copy_input", [False, True], ids=["reused", "copied"])
def test_reports_capture_pending_phase_revisions(draft_type, before, after, copy_input):
    """Copying saved entries loses the visible revision. A live view loses it on the next edit."""
    saved = _phases("0")
    pending = {"architecture": _digest(before)}
    draft = draft_type(pending, saved)

    original, first = _snapshot(draft, copy_input=copy_input)
    pending["architecture"] = _digest(after)
    revised, second = _snapshot(draft, plan="c", copy_input=copy_input)
    assert revised.phase_artifact_digests["architecture"] == _digest(after)
    assert original.phase_artifact_digests["architecture"] == _digest(before)

    pending.clear()
    saved.clear()
    draft.clear()
    _assert_snapshot(original, first, context="original after clearing draft")
    _assert_snapshot(revised, second, context="revised after clearing draft")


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


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(methodcaller("update", {"architecture": _digest("4")}), id="update"),
        pytest.param(methodcaller("setdefault", "sound-check", _digest("5")), id="setdefault"),
        pytest.param(methodcaller("pop", "architecture"), id="pop"),
        pytest.param(methodcaller("popitem"), id="popitem"),
        pytest.param(methodcaller("clear"), id="clear"),
        pytest.param(lambda phases: ior(phases, {"architecture": _digest("4")}), id="merge"),
    ],
)
def test_dictionary_operations_cannot_change_report_phases(edit):
    """A dict can reject item assignment and deletion while still allowing bulk edits."""
    draft = _phases("2")
    report, expected = _snapshot(draft, issues=("missing cue",))
    phases = report.phase_artifact_digests
    # A read-only mapping may omit the method, reject the edit, or return a new mapping.
    with suppress(AttributeError, TypeError):
        edit(phases)
    assert phases == expected["phase_artifact_digests"]
    assert draft == expected["phase_artifact_digests"]
    _assert_snapshot(report, expected)


def test_report_rejects_replacing_the_entire_phase_mapping():
    """Rebinding the field would bypass the read-only view of a frozen report."""
    report, expected = _snapshot(_phases("2"))
    with pytest.raises(AttributeError):
        report.phase_artifact_digests = _phases("4")
    _assert_snapshot(report, expected)


def test_editing_export_cannot_rewrite_report():
    """A caller changing one to_dict result must leave subsequent exports intact."""
    draft = _phases("2")
    report, expected = _snapshot(draft)
    exported = report.to_dict()
    exported["phase_artifact_digests"]["architecture"] = _digest("4")
    assert draft == expected["phase_artifact_digests"]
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
        # Adding a phase must leave each earlier report's set of keys intact.
        draft[rng.choice((*_PHASES, "sound-check"))] = _random_digest(rng)


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("copy_input", [False, True], ids=["reused", "copied"])
def test_original_and_revised_reports_survive_draft_reuse(seed, copy_input):
    """Lazy or shared copies lose earlier rehearsals as the same draft changes."""
    rng = Random(seed)
    instrument = rng.choice(("flute", "horn", "viola"))
    # The same instrument returns under a distinct step ID. Keep both in rehearsal order.
    step_ids = (f"{instrument}-tune", "drum-blend", f"{instrument}-return")
    draft = {phase: _random_digest(rng) for phase in _PHASES}
    original = _snapshot(draft, step_ids, copy_input=copy_input)
    draft[rng.choice(_PHASES)] = _random_digest(rng)

    revisions = []
    for action in range(1, 51):
        revised = _snapshot(
            draft,
            (*reversed(step_ids), f"drum-reprise-{action}"),
            covered=seed,
            links=2 * seed,
            issues=("return cue missing", "blend cue missing"),
            copy_input=copy_input,
        )
        revisions.append(revised)
        # Edit before the first read so a copy deferred to serialization is already too late.
        _edit_draft(draft, rng)
        _assert_snapshot(*original, context=f"original after edit {action}")
        for number, snapshot in enumerate(revisions, start=1):
            _assert_snapshot(*snapshot, context=f"revision {number} after edit {action}")
