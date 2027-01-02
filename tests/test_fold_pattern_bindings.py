"""U-chiron-2330-1 — a stale declaration disqualifies its ID in every plan order.

The oracle uses the insertion history (intended ID and deliberate digest swaps).
First/last wins loses middle evidence, while blanket rejection loses unrelated credit.
"""

from collections import Counter
from dataclasses import replace
from random import Random

import pytest

from factory_core import BuildPlan, PatternDefinition, digest_obj, verify_build_plan
from tests.test_selected_pattern_order import _make_bundle


def _pattern(name):
    return PatternDefinition(
        name, "1", digest_obj(name), digest_obj(["qualified", name]), {"kind": name}
    )


def _exercise(actions):
    wing, leaf = _pattern("wing"), _pattern("leaf")
    bundle, template = _make_bundle([wing, leaf], "wing", wing.content_digest)
    staged = replace(bundle.plan, steps=())
    batch = []
    counts = Counter()
    stale = set()
    for name, padding, use_leaf, swapped in actions:
        selected, other = (leaf, wing) if use_leaf else (wing, leaf)
        step = replace(
            template,
            step_id=padding + name,
            pattern_id=selected.pattern_id,
            pattern_digest=(other if swapped else selected).content_digest,
            configuration={"optional": [[name, "a:b,[]!?"]]},
        )
        batch.append(step)
        staged = replace(staged, steps=(*staged.steps, step))
        counts[name] += 1
        if swapped:
            stale.add(name)
        duplicates = {key for key, count in counts.items() if count > 1}
        expected = {f"build-step-id-duplicate:{key}" for key in duplicates}
        expected.update(f"build-step-pattern-digest-mismatch:{key}" for key in stale)
        restored = BuildPlan.from_dict(staged.body())
        assert restored.body() == staged.body()
        for plan in (
            staged,
            replace(bundle.plan, steps=tuple(batch)),
            replace(bundle.plan, steps=tuple(reversed(batch))),
            restored,
        ):
            report = verify_build_plan(replace(bundle, plan=plan))
            assert report.verified_step_ids == tuple(sorted(counts.keys() - stale))
            assert sorted(report.issues) == sorted(expected)
            assert report.ready == (not expected)
            # Equal raw IDs can tie in canonical sorting, even with different bindings.
            if plan is restored:
                assert report.plan_digest == staged.content_digest
        staged = restored


def test_fold_round_trip():
    """The second insertion must revoke fold and retain both diagnostics."""
    _exercise([("fold", "", False, False), ("fold", " ", True, True)])


def test_literal_punctuation():
    """A colon inside an ID must survive mismatch reporting intact."""
    _exercise([("a:b.[*]?", "", True, False), ("a:b.[*]?", "  ", False, True)])


def test_distinct_ids_are_ready():
    """Similar literal IDs with independent correct bindings both earn credit."""
    _exercise([("fold", "", False, False), ("fold!", "", True, False)])


def test_middle_mismatch_with_identical_raw_ids():
    """Checking only the endpoints would miss the stale middle declaration."""
    _exercise([("x", "", False, False), ("x", "", True, True), ("x", "", True, False)])


@pytest.mark.parametrize("seed", range(10))
def test_binding_history(seed):
    """A later valid insertion cannot erase a mismatch or taint another ID."""
    rng = Random(seed)
    _exercise(
        [
            (
                f"fold:{rng.randrange(12)}",
                rng.choice(["", " ", "\t"]),
                rng.choice([True, False]),
                rng.randrange(4) == 0,
            )
            for _ in range(50)
        ]
    )
