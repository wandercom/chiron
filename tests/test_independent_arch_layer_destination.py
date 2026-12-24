"""Amendment06 blind, actual immutable Git destination-side blob lineage."""
from __future__ import annotations

import pytest

from tests.test_independent_arch_layer_reconciliation import actual_history, raw_diff
from tests.test_independent_arch_layers import OUTER, TYPE, classification, compiled, row

PRIOR = "src/transport/prior.ts"
OTHER_PRIOR = "src/drivers/second-prior.ts"
FIRST = "src/jobs/overwrite-a.ts"
SECOND = "src/jobs/overwrite-b.ts"
OUTER_BYTES = b"export type Row = string;\n"
STUB_A = b"export const oldA = 11;\n"
STUB_B = b"export const oldB = 12;\n"
REPLACEMENT = b"export const newPrior = 13;\n"


def fixture(tmp_path, base, head):
    # Real Git object inventory and independent raw comparator equality.
    *_, report, inv = actual_history(tmp_path, base, head)
    assert report["differential"] == raw_diff(report, inv, compiled())
    return report, inv


@pytest.mark.parametrize(
    ("variant", "overwrite", "depart", "other", "dest_count", "expected"),
    [
        ("added-and-overwritten", (FIRST,), True, None, 2, "candidate_only"),
        ("both-overwritten-distinct", (FIRST, SECOND), True, None, 2, "candidate_only"),
        ("unique-overwrite", (FIRST,), True, None, 1, "scope_transition"),
        ("unique-absent", (), True, None, 1, "scope_transition"),
        ("old-source-replaced", (FIRST,), "replaced", None, 1, "scope_transition"),
        ("retained-copy-overwrite", (FIRST,), False, None, 1, "new_exact_rule_match"),
        ("two-departed-predecessors", (FIRST,), True, "departed", 1, "candidate_only"),
        ("retained-and-departed-predecessors", (FIRST,), True, "retained", 1, "candidate_only"),
        ("old-source-replaced-two-arrivals", (FIRST, SECOND), "replaced", None, 2,
         "candidate_only"),
    ],
)
def test_actual_arriving_blob_overwrite_destination_counts(
    tmp_path, variant, overwrite, depart, other, dest_count, expected,
):
    before = {OUTER: OUTER_BYTES, PRIOR: TYPE}
    after = {OUTER: OUTER_BYTES, FIRST: TYPE}
    if dest_count == 2:
        after[SECOND] = TYPE
    for target in overwrite:
        before[target] = STUB_A if target == FIRST else STUB_B
    if depart is False:
        after[PRIOR] = TYPE
    elif depart == "replaced":
        after[PRIOR] = REPLACEMENT
    if other is not None:
        before[OTHER_PRIOR] = TYPE
        if other == "retained":
            after[OTHER_PRIOR] = TYPE
    report, inv = fixture(tmp_path, before, after)
    old_blob = inv["base"][PRIOR]
    targets = (FIRST, SECOND) if dest_count == 2 else (FIRST,)
    assert all(inv["head"][target] == old_blob for target in targets)
    assert {target for target in targets if target in inv["base"]} == set(overwrite)
    assert all(inv["base"][target] != old_blob for target in overwrite)
    if len(overwrite) == 2:
        assert inv["base"][FIRST] != inv["base"][SECOND]
    assert (inv["head"].get(PRIOR) != old_blob) == bool(depart)
    arriving = {
        path for path, blob in inv["head"].items()
        if blob == old_blob and inv["base"].get(path) != blob
    }
    assert arriving == set(targets)
    departed = {
        path for path, blob in inv["base"].items()
        if blob == old_blob and inv["head"].get(path) != blob
    }
    assert departed == (
        ({PRIOR} if depart else set()) | ({OTHER_PRIOR} if other == "departed" else set())
    )
    observed = {}
    for target in targets:
        selected = row(report, source=target)
        assert selected["status"] == "new"
        assert selected["head_occurrences"] == 1
        observed[target] = classification(report, selected)
    assert observed == {target: expected for target in targets}


def test_same_layer_overwritten_unique_arrival_not_cross_layer_transition(tmp_path):
    old = "src/jobs/same-layer-prior.ts"
    before = {OUTER: OUTER_BYTES, old: TYPE, FIRST: STUB_A}
    after = {OUTER: OUTER_BYTES, FIRST: TYPE}
    report, inv = fixture(tmp_path, before, after)
    assert inv["base"][old] == inv["head"][FIRST] != inv["base"][FIRST]
    selected = row(report, source=FIRST)
    assert selected["status"] == "new"
    assert classification(report, selected) == "new_exact_rule_match"


def test_genuinely_new_authored_blob_at_existing_path_no_predecessor(tmp_path):
    fresh = TYPE + b"// separate fixture authored bytes\n"
    before = {OUTER: OUTER_BYTES, PRIOR: TYPE, FIRST: STUB_A}
    after = {OUTER: OUTER_BYTES, FIRST: fresh}
    report, inv = fixture(tmp_path, before, after)
    new_blob = inv["head"][FIRST]
    assert new_blob not in inv["base"].values()
    assert inv["base"][FIRST] != new_blob
    selected = row(report, source=FIRST)
    assert selected["status"] == "new"
    assert classification(report, selected) == "new_exact_rule_match"


def test_unchanged_head_blob_newly_resolves_exact_target_not_arrival(tmp_path):
    # Both predecessor and inner source existed with same blob. Target becomes
    # resolvable only at head. Old source departure cannot turn existing inner
    # path into an arriving blob, even though it now has a head finding.
    # Actual raw scanner records the prior unresolved-target coverage gap.
    before = {PRIOR: TYPE, FIRST: TYPE}
    after = {OUTER: OUTER_BYTES, FIRST: TYPE}
    report, inv = fixture(tmp_path, before, after)
    assert inv["base"][FIRST] == inv["head"][FIRST] == inv["base"][PRIOR]
    assert PRIOR not in inv["head"]
    selected = row(report, source=FIRST)
    assert selected["status"] == "coverage_lost"
    assert selected["head_occurrences"] == 1
    assert classification(report, selected) == "not_new"


def test_old_side_rename_ambiguous_never_promoted_even_with_head_arrivals(tmp_path):
    old = "src/jobs/old-inner.ts"
    before = {OUTER: OUTER_BYTES, old: TYPE}
    after = {OUTER: OUTER_BYTES, FIRST: TYPE, SECOND: TYPE}
    report, inv = fixture(tmp_path, before, after)
    assert inv["base"][old] == inv["head"][FIRST] == inv["head"][SECOND]
    old_row = row(report, source=old)
    assert old_row["status"] == "rename_ambiguous"
    assert old_row["head_occurrences"] == 0
    assert classification(report, old_row) == "not_new"
    for target in (FIRST, SECOND):
        selected = row(report, source=target)
        assert selected["head_occurrences"] > 0
        assert selected["status"] == "worsened"
        assert selected["reason"] == "rename_ambiguous"
        assert classification(report, selected) == "candidate_only"


def test_inherited_arrival_stays_not_new_while_overwritten_sibling_is_ambiguous(tmp_path):
    old = "src/jobs/old-inner.ts"
    before = {OUTER: OUTER_BYTES, old: TYPE, FIRST: STUB_A}
    after = {OUTER: OUTER_BYTES, FIRST: TYPE, SECOND: TYPE}
    report, inv = fixture(tmp_path, before, after)
    assert inv["base"][old] == inv["head"][FIRST] == inv["head"][SECOND]
    assert inv["base"][FIRST] != inv["head"][FIRST]
    new_row = row(report, source=FIRST)
    inherited_row = row(report, source=SECOND)
    assert new_row["status"] == "new"
    assert inherited_row["status"] == "inherited"
    assert classification(report, inherited_row) == "not_new"
    assert classification(report, new_row) == "candidate_only"
