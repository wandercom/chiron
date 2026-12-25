"""Post-replay probes for explicit comparison boundary invariants."""
import pytest

from factory_core.arch_layers import compare_layers
from tests.test_independent_arch_layers import (
    JOB,
    OUTER,
    TYPE,
    VALUE,
    basic_files,
    blobs,
    classification,
    comparison,
    compiled,
    row,
    snapshot,
)


def test_edited_relocation_with_more_occurrences_not_verified_new():
    p = compiled()
    before = {OUTER: b"export type Row = string;", JOB: TYPE}
    moved = "src/jobs/moved.ts"
    after = {OUTER: before[OUTER], moved: TYPE + VALUE}
    report = comparison(before, after, p)
    r = row(report, source=moved)
    assert r["status"] == "worsened" and r["reason"] == "rename_ambiguous"
    assert classification(report, r) in ("candidate_only", "not_new")


def test_code_mode_requires_distinct_commits_even_with_unchanged_declaration():
    p = compiled()
    files = basic_files()
    wrapped = snapshot("same", files, p)
    inventory = {k: v[0] for k, v in blobs(files)[0].items()}
    with pytest.raises(ValueError):
        compare_layers(wrapped, wrapped, {"base": inventory, "head": inventory}, p)


def test_contradictory_layer_gap_removal_cannot_promote_new_exact_match():
    p = compiled()
    base_files = {OUTER: b"export type Row = string;", JOB: b'import type { Row } from "@alias";'}
    head_files = {OUTER: base_files[OUTER], JOB: TYPE}
    base = snapshot("before", base_files, p)
    head = snapshot("after", head_files, p)
    inv = {
        "base": {k: v[0] for k, v in blobs(base_files)[0].items()},
        "head": {k: v[0] for k, v in blobs(head_files)[0].items()},
    }
    legit = compare_layers(base, head, inv, p)
    assert row(legit)["status"] == "coverage_lost"
    assert base["layer_coverage"]["partial"]
    # Preserve the contradictory unknown edge, partial file/status and counts
    # while losing just the aggregate gap list (e.g. flawed serialization).
    base["layer_coverage"]["partial"] = []
    with pytest.raises(ValueError):
        compare_layers(base, head, inv, p)


@pytest.mark.parametrize("malformed", [None, [None]])
def test_malformed_blob_iterable_refuses_with_public_value_error(malformed):
    from factory_core.arch_layers import scan_layers

    p = compiled()
    entries, _ = blobs(basic_files())
    with pytest.raises(ValueError):
        scan_layers("commit", "tree", entries, malformed, p)
