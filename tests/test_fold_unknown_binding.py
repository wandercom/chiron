"""An absent catalog entry cannot borrow a colliding step's valid digest."""

from dataclasses import replace

from factory_core import BuildPlan, PatternDefinition, digest_obj, verify_build_plan
from tests.test_selected_pattern_order import _make_bundle


def test_unknown_binding_revokes_only_its_normalized_id():
    """Skipping a trailing duplicate would silently credit the unknown binding."""
    wing = PatternDefinition("wing", "1", digest_obj(1), digest_obj(2), {"kind": "wing"})
    bundle, step = _make_bundle([wing], "wing", wing.content_digest)
    valid = replace(step, step_id="fold")
    missing = replace(step, step_id="\u2003fold\t", pattern_id="absent")
    other = replace(step, step_id="fold!")
    plan = replace(bundle.plan, steps=(valid, missing, other))
    reordered = replace(plan, steps=(missing, valid, other))
    for candidate in (plan, reordered, BuildPlan.from_dict(plan.body())):
        report = verify_build_plan(replace(bundle, plan=candidate))
        assert not report.ready
        assert report.verified_step_ids == ("fold!",)
        assert set(report.issues) == {
            "build-step-id-duplicate:fold",
            "build-step-pattern-unknown:fold:absent",
        }
