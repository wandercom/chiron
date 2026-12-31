"""U-chiron-2144-1: equivalent probe labels must survive edits and serialization."""

from dataclasses import replace
from random import Random

import pytest

from factory_core.build_plan import BuildPlan, BuildStep
from factory_core.verdict import AdequacyCriterion, CoverageMap, CoverageTerritory
from factory_runtime.preflight import PreflightReport, run_preflight


def _diagram(seed: int) -> BuildPlan:
    steps = [
        BuildStep("cut", "diagram-cut", "a" * 64, delivers_verbs=("draw",),
                  promises_probes=("kerf|[a]",)),
        BuildStep("outline", "diagram-outline", "b" * 64, promises_probes=("edge",)),
    ]
    Random(seed).shuffle(steps)
    return BuildPlan.from_dict({
        "plan_id": "diagram",
        "max_build_attempts": 2,
        "steps": [step.to_dict() for step in steps],
    })


def _coverage(*probes: str) -> CoverageMap:
    return CoverageMap(
        territories=(CoverageTerritory("sheet", "scenario", "covered", "human:author", 1),),
        adequacy=(AdequacyCriterion("sheet", probes),),
        verb_ids=("draw",),
    )


def _reports(plan: BuildPlan, coverage: CoverageMap) -> tuple[PreflightReport, PreflightReport]:
    original = plan.body()
    before = run_preflight(plan=plan, coverage=coverage)
    restored = CoverageMap.from_dict(coverage.to_dict())
    assert restored.content_digest == coverage.content_digest
    after = run_preflight(plan=plan, coverage=restored)
    assert plan.body() == original
    return before, after


def _assert_promised(report: PreflightReport) -> None:
    assert report.go and report.ceiling == "pass", report.hard_no
    assert not report.hard_no
    assert "preflight-probe-promises-ok" in [note.code for note in report.notes]
    assert "probe-promises" not in report.not_applicable
    assert "preflight-probe-promises-undeclared" not in [d.code for d in report.disclosures]


@pytest.mark.parametrize("seed", range(10))
def test_required_case_edit_preserves_go_and_digest(seed: int) -> None:
    """A literal comparison falsely refuses Kerf|[A] before conversion."""
    plan = _diagram(seed)
    canonical = _coverage("kerf|[a]")
    for spelling in ("kerf|[a]", "Kerf|[A]", "KERF|[a]", "kerf|[a]"):
        coverage = _coverage(spelling)
        assert coverage.content_digest == canonical.content_digest
        before, after = _reports(plan, coverage)
        _assert_promised(after)
        _assert_promised(before)


@pytest.mark.parametrize("seed", range(10))
def test_independent_promise_edits_preserve_go(seed: int) -> None:
    """Normalizing only requirements would reject edits to either promise."""
    plan = _diagram(seed)
    coverage = _coverage("kerf|[a]", "edge")
    for description in ("", "draw | [edge] " * 512, ""):
        for index in (0, 1):
            steps = list(plan.steps)
            step = steps[index]
            steps[index] = replace(
                step,
                configuration={"description": description},
                promises_probes=(step.promises_probes[0].swapcase(),),
            )
            plan = replace(plan, steps=tuple(steps))
            reports = _reports(plan, coverage)
            restored = BuildPlan.from_dict(plan.body())
            assert restored.body() == plan.body()
            plan = restored
            for report in reports:
                _assert_promised(report)


@pytest.mark.parametrize("seed", range(10))
def test_different_promise_blocks_only_missing_probe(seed: int) -> None:
    """A shared prefix or one satisfied requirement cannot cover a missing ID."""
    plan = _diagram(seed)
    coverage = _coverage("kerf|[a]", "edge")
    for index, step in enumerate(plan.steps):
        steps = list(plan.steps)
        steps[index] = replace(step, promises_probes=(step.promises_probes[0] + "x",))
        for report in _reports(replace(plan, steps=tuple(steps)), coverage):
            assert not report.go and report.ceiling == "block"
            assert [(f.code, f.subject) for f in report.hard_no] == [
                ("preflight-probe-unpromised", step.promises_probes[0])
            ]
            assert "preflight-probe-promises-ok" not in [n.code for n in report.notes]


def test_absent_promises_are_disclosed() -> None:
    """Silent success and hard refusal both misrepresent an undeclared join."""
    plan = _diagram(0)
    legacy = replace(plan, steps=tuple(replace(s, promises_probes=()) for s in plan.steps))
    for report in _reports(legacy, _coverage("Kerf|[A]")):
        assert report.go and not report.hard_no
        assert "probe-promises" in report.not_applicable
        assert "preflight-probe-promises-undeclared" in [d.code for d in report.disclosures]
        assert "preflight-probe-promises-ok" not in [n.code for n in report.notes]
