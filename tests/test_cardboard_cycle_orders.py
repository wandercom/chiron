"""U-chiron-3938-1 regression tests for cycle evidence across build-plan reloads."""

from itertools import pairwise
from operator import itemgetter
from random import Random

import pytest

from factory_core.build_plan import BuildPlan, verify_build_plan
from factory_core.manifest import digest_obj
from tests.test_build_plan import _authority, _bundle, _catalog, _plan

type Declaration = tuple[str, tuple[str, ...]]


@pytest.mark.parametrize("empty_first", [False, True], ids=["edge-first", "empty-first"])
@pytest.mark.parametrize(
    ("target", "other_steps", "edge_issues"),
    [
        pytest.param(
            "shelf",
            [],
            ["build-step-dependency-self:shelf", "build-step-dependency-cycle:shelf"],
            id="self",
        ),
        pytest.param("base", [("base", ())], [], id="redirect-to-base"),
        pytest.param(
            "hook",
            [("hook", ("shelf",))],
            ["build-step-dependency-cycle:shelf", "build-step-dependency-cycle:hook"],
            id="mutual",
        ),
        pytest.param("hook", [("hook", ())], [], id="remove-return-edge"),
    ],
)
def test_shelf_declaration_orders(
    empty_first: bool, target: str, other_steps: list[Declaration], edge_issues: list[str]
) -> None:
    """Catch lost self or mutual edges, accepted duplicates and stale issues after repair."""
    pair = [("shelf", (target,)), (" shelf", ())]
    if empty_first:
        pair.reverse()
    expected = sorted(["build-step-id-duplicate:shelf", *edge_issues])
    assert _reports(pair + other_steps) == [(False, expected)] * 2


def test_nonempty_declarations_contribute_distinct_edges() -> None:
    """Picking just one nonempty list loses either the self-reference or the hook cycle."""
    steps: list[Declaration] = [
        ("shelf", ("shelf",)),
        (" shelf", (" hook ",)),
        ("shelf ", ("shelf",)),
        ("hook", ("shelf",)),
    ]
    # The repeated self-edge and the mutual edge share a single shelf endpoint.
    expected = [
        "build-step-dependency-cycle:hook",
        "build-step-dependency-cycle:shelf",
        "build-step-dependency-self:shelf",
        "build-step-id-duplicate:shelf",
    ]
    assert _reports(steps) == [(False, expected)] * 2


@pytest.mark.parametrize("empty_index", [None, 0, 1], ids=["unique", "empty-first", "edge-first"])
@pytest.mark.parametrize("closed", [True, False], ids=["closed", "remove-back-edge"])
def test_shared_diamond_endpoints(empty_index: int | None, closed: bool) -> None:
    """Catch a missing back edge or false positives on either branch of a diamond."""
    # Starting at arch, either branch reaches tray. Only tray -> arch goes back
    # to an active ancestor. The second visit to the finished tray is harmless.
    tray: list[Declaration] = [("tray ", ("arch",) if closed else ())]
    expected = []
    if empty_index is not None:
        tray.insert(empty_index, ("tray", ()))
        expected.append("build-step-id-duplicate:tray")
    steps = [("arch", ("left", "right")), ("left", ("tray",)), ("right", ("tray",)), *tray]
    if closed:
        expected += ["build-step-dependency-cycle:arch", "build-step-dependency-cycle:tray"]
    assert _reports(steps) == [(not expected, sorted(expected))] * 2


def test_deep_cycle_with_empty_duplicate() -> None:
    """A collision on a deep path must neither exhaust the stack nor implicate its interior."""
    names = [f"slot{i:04d}" for i in range(2048)]
    steps: list[Declaration] = [(source, (target,)) for source, target in pairwise(names)]
    steps.extend([(names[-1], (names[0],)), (" slot0000", ())])
    expected = [
        "build-step-dependency-cycle:slot0000",
        "build-step-dependency-cycle:slot2047",
        "build-step-id-duplicate:slot0000",
    ]
    assert _reports(steps) == [(False, expected)] * 2


@pytest.mark.parametrize("seed", range(10))
def test_independent_pieces_after_each_edit(seed: int) -> None:
    """Catch edits that hide another component's evidence or leave repaired endpoints behind."""
    rng = Random(seed)
    # Each disconnected piece has exactly one possible closing edge. Toggling
    # an empty declaration changes only the duplicate issue for that piece.
    box = f"box{seed}"
    closing_edges = {box: box, "hook": "pin", "tray": "arch"}
    empty_ids = {box: f" {box}", "hook": "\thook", "tray": "tray"}
    closed: set[str] = set()
    duplicates: set[str] = set()
    failures = []
    for action in range(50):
        name = rng.choice(tuple(closing_edges))
        toggled = rng.choice((closed, duplicates))
        toggled.symmetric_difference_update({name})
        steps: list[Declaration] = [
            ("pin", ("hook",)),
            ("left", ("tray",)),
            ("right", ("tray",)),
        ]
        for source, target in closing_edges.items():
            steps.append((source, (target,) if source in closed else ()))
            if source in duplicates:
                steps.append((empty_ids[source], ()))
        rng.shuffle(steps)
        steps.insert(0, ("arch", ("left", "right")))

        expected = [f"build-step-id-duplicate:{source}" for source in duplicates]
        if box in closed:
            expected.append(f"build-step-dependency-self:{box}")
        endpoints = closed | {closing_edges[source] for source in closed}
        expected.extend(f"build-step-dependency-cycle:{step}" for step in endpoints)
        wanted = (not expected, sorted(expected))
        for stage, actual in zip(("input", "reload"), _reports(steps), strict=True):
            if actual != wanted:
                failures.append(f"action {action} ({stage})\nexpected {wanted}\nobserved {actual}")

    # Finish every edit even when an early reload loses evidence.
    if failures:
        pytest.fail(f"Seed {seed} had {len(failures)} mismatched reports. First at {failures[0]}")


def _reports(declarations: list[Declaration]) -> list[tuple[bool, list[str]]]:
    """Verify both public reports against the original, unmerged canonical content."""
    authority, catalog = _authority(), _catalog()
    document = _plan(authority, catalog).body()
    template = document["steps"][0]
    document["steps"] = [
        dict(template, step_id=name, depends_on=list(targets)) for name, targets in declarations
    ]
    canonical = {**document, "steps": sorted(document["steps"], key=itemgetter("step_id"))}
    expected_digest = digest_obj(canonical)
    plan = BuildPlan.from_dict(document)
    reloaded = BuildPlan.from_dict(plan.body())
    reports = []
    for current in (plan, reloaded):
        report = verify_build_plan(_bundle(authority, catalog, current)).to_dict()
        assert current.body() == canonical
        assert current.content_digest == report["plan_digest"] == expected_digest
        assert isinstance(report["ready"], bool)
        # The ticket specifies multiplicity, independent of diagnostic order.
        reports.append((report["ready"], sorted(report["issues"])))
    return reports
