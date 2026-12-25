"""Post-qualification copy-vs-move controls from explicit amendment 04."""
import pytest

from tests.test_independent_arch_layers import (
    OUTER,
    TYPE,
    classification,
    comparison,
    compiled,
    row,
)


def files(*sources):
    return {OUTER: b"export type Row = string;", **{path: TYPE for path in sources}}


def test_outer_blob_retained_and_added_inner_copy_is_new_not_relocation():
    prior = "src/transport/original.ts"
    added = "src/jobs/copied.ts"
    result = comparison(files(prior), files(prior, added), compiled())
    r = row(result, source=added)
    assert r["status"] == "new"
    assert classification(result, r) == "new_exact_rule_match"


def test_unique_removed_different_role_predecessor_is_scope_transition():
    prior = "src/transport/original.ts"
    moved = "src/jobs/moved.ts"
    result = comparison(files(prior), files(moved), compiled())
    r = row(result, source=moved)
    assert r["status"] == "new"
    assert classification(result, r) == "scope_transition"


@pytest.mark.parametrize(("old_paths", "new_paths", "target"), [
    # More than one removed old source.
    (["src/transport/a.ts", "src/transport/b.ts"], ["src/jobs/new.ts"], "src/jobs/new.ts"),
    # One removed predecessor, multiple possible destinations.
    (["src/transport/a.ts"], ["src/jobs/new.ts", "src/jobs/copy.ts"], "src/jobs/new.ts"),
    # Removed predecessor but another old exact blob retained.
    (["src/transport/a.ts", "src/drivers/b.ts"],
     ["src/drivers/b.ts", "src/jobs/new.ts"], "src/jobs/new.ts"),
    # Both a removed same-layer predecessor and removed different-role predecessor.
    (["src/transport/a.ts", "src/jobs/prior.ts"], ["src/jobs/new.ts"], "src/jobs/new.ts"),
])
def test_nonunique_relocation_is_candidate_only(old_paths, new_paths, target):
    result = comparison(files(*old_paths), files(*new_paths), compiled())
    r = row(result, source=target)
    # Existing v1 scan owns the raw differential (may identify an ambiguous
    # rename instead of a fresh edge). The layer projection must not promote.
    assert classification(result, r) == "candidate_only"
