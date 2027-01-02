"""F-chiron-731-1: dependency depth and numbering must not change verification."""

from __future__ import annotations

import sys
from dataclasses import replace

import pytest

from factory_core.build_plan import BuildPlanBundle, verify_build_plan
from tests.test_build_plan import _authority, _bundle, _catalog, _plan

STEP_IDS = tuple(f"s{i:04d}" for i in range(10_000))


def _chain(ids: tuple[str, ...], *, closed: bool = False) -> BuildPlanBundle:
    artifacts = _authority()
    catalog = _catalog()
    plan = _plan(artifacts, catalog)
    template = plan.steps[0]
    dependencies = dict(zip(ids[:-1], ids[1:], strict=True))
    if closed:
        dependencies[ids[-1]] = ids[0]

    # Keep declaration order fixed so only the dependency direction changes.
    steps = tuple(
        replace(
            template,
            step_id=step_id,
            depends_on=(dependencies[step_id],) if step_id in dependencies else (),
        )
        for step_id in STEP_IDS
    )
    return _bundle(artifacts, catalog, replace(plan, steps=steps))


@pytest.mark.parametrize("ids", [STEP_IDS, STEP_IDS[::-1]], ids=["ascending", "descending"])
def test_deep_chain_verifies_every_step_once(ids: tuple[str, ...]) -> None:
    """Catch stack exhaustion, rejection, or omitted or duplicated IDs in either direction."""
    bundle = _chain(ids)
    limit = sys.getrecursionlimit()

    report = verify_build_plan(bundle)

    assert sys.getrecursionlimit() == limit
    assert report.ready is True
    assert report.issues == ()
    assert len(report.verified_step_ids) == 10_000
    assert set(report.verified_step_ids) == set(STEP_IDS)
    assert report.covered_expectation_count == 2
    assert report.verified_oracle_link_count == 2


def test_deep_cycle_rejects_with_both_closing_edge_endpoints() -> None:
    """Catch acceptance, stack exhaustion, or diagnostics for the wrong steps."""
    bundle = _chain(STEP_IDS, closed=True)
    limit = sys.getrecursionlimit()

    report = verify_build_plan(bundle)

    assert sys.getrecursionlimit() == limit
    assert report.ready is False
    # The round-three clarification identifies the closing edge s9999 -> s0000.
    assert sorted(report.issues) == [
        "build-step-dependency-cycle:s0000",
        "build-step-dependency-cycle:s9999",
    ]
