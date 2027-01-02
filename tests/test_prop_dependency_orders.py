"""U-chiron-2091-1: a shared ID rename must not hide a dependency cycle."""

from dataclasses import replace
from random import Random

import pytest

from factory_core.build_plan import BuildPlanBundle, BuildPlanReport, BuildStep, verify_build_plan
from tests.test_build_plan import _authority, _bundle, _catalog, _plan

IDS = ("rack", "wand", "mask", "bell")


def _fan(description: str) -> BuildPlanBundle:
    artifacts = _authority()
    catalog = _catalog()
    plan = _plan(artifacts, catalog)
    template = plan.steps[0]
    steps = tuple(
        replace(
            template,
            step_id=name,
            depends_on=() if name == "rack" else ("rack",),
            configuration={**template.configuration, "description": description},
        )
        for name in IDS
    )
    return _bundle(artifacts, catalog, replace(plan, steps=steps))


def _rename(steps: tuple[BuildStep, ...], name: str) -> tuple[BuildStep, ...]:
    return tuple(
        replace(
            step,
            step_id=name if step.step_id == "rack" else step.step_id,
            depends_on=tuple(name if dep == "rack" else dep for dep in step.depends_on),
        )
        for step in steps
    )


def _close(steps: tuple[BuildStep, ...], endpoint: str) -> tuple[BuildStep, ...]:
    return tuple(
        replace(step, depends_on=(endpoint,)) if not step.depends_on else step for step in steps
    )


def _verify(bundle: BuildPlanBundle, steps: tuple[BuildStep, ...]) -> BuildPlanReport:
    return verify_build_plan(replace(bundle, plan=replace(bundle.plan, steps=steps)))


def _assert_ready(report: BuildPlanReport) -> None:
    assert report.ready is True, report.issues
    assert report.issues == ()
    assert tuple(name.strip() for name in report.verified_step_ids) == tuple(sorted(IDS))


def _assert_cycle(report: BuildPlanReport, endpoint: str) -> None:
    assert report.ready is False
    assert sorted(issue.rstrip() for issue in report.issues) == sorted(
        (f"build-step-dependency-cycle:{endpoint}", "build-step-dependency-cycle:rack")
    )


def _assert_padded(
    control: BuildPlanReport, cycle: BuildPlanReport, endpoint: str
) -> None:
    assert cycle.ready is False, cycle.issues
    if control.ready:
        _assert_ready(control)
        _assert_cycle(cycle, endpoint)
        return

    # A strict verifier may refuse the spelling before checking the graph.
    for report in (control, cycle):
        assert any(
            ("step" in issue or "dependency" in issue)
            and any(word in issue for word in ("canonical", "whitespace", "invalid", "trim"))
            for issue in report.issues
        ), report.issues


@pytest.mark.parametrize("length", [0, 240])
@pytest.mark.parametrize("rename_first", [True, False], ids=["rename-first", "edge-first"])
def test_shared_rack_cycle(rename_first: bool, length: int) -> None:
    """Catch a silently accepted rack/wand cycle after either two-edit history."""
    bundle = _fan("x" * length)
    steps = bundle.plan.steps
    _assert_ready(_verify(bundle, steps))
    if rename_first:
        renamed = _rename(steps, "rack ")
        control = _verify(bundle, renamed)
        final = _close(renamed, "wand")
    else:
        closed = _close(steps, "wand")
        _assert_cycle(_verify(bundle, closed), "wand")
        final = _rename(closed, "rack ")
        control = _verify(bundle, _rename(steps, "rack "))
    _assert_padded(control, _verify(bundle, final), "wand")


@pytest.mark.parametrize("seed", range(10))
def test_dependency_orders(seed: int) -> None:
    """Catch order-sensitive readiness, misattributed cycles and lost or repeated duplicates."""
    rng = Random(seed)
    accepted_cycles = []
    for action in range(50):
        bundle = _fan("x" * rng.randrange(241))
        steps = tuple(rng.sample(bundle.plan.steps, len(IDS)))
        endpoint = rng.choice(IDS[1:])
        _assert_ready(_verify(bundle, steps))
        closed = _close(steps, endpoint)
        _assert_cycle(_verify(bundle, closed), endpoint)

        # Repeat some IDs more than once. Each duplicated identity gets one diagnostic.
        extras = rng.choices(steps, k=rng.randint(1, 6))
        repeated = [*steps, *extras]
        rng.shuffle(repeated)
        duplicate = _verify(bundle, tuple(repeated))
        assert duplicate.ready is False
        assert sorted(duplicate.issues) == sorted(
            {f"build-step-id-duplicate:{step.step_id}" for step in extras}
        )

        name = "rack" + rng.choice((" ", "  ", "\t"))
        renamed = _rename(steps, name)
        final = _close(renamed, endpoint) if action % 2 else _rename(closed, name)
        control = _verify(bundle, renamed)
        cycle = _verify(bundle, final)
        if cycle.ready:
            accepted_cycles.append((action, name, endpoint))
        else:
            _assert_padded(control, cycle, endpoint)
    assert not accepted_cycles, (seed, accepted_cycles)


def test_shared_id_collision() -> None:
    """Catch a fix that loses the duplicate diagnostic when only the spelling differs."""
    bundle = _fan("")
    steps = bundle.plan.steps
    padded = replace(steps[0], step_id="rack ")
    report = _verify(bundle, (*steps, padded))
    assert report.ready is False
    assert report.issues.count("build-step-id-duplicate:rack") == 1
