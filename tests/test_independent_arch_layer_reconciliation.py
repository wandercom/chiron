"""Blind amendment05 actual Git lineage and two-way evidence reconciliation."""
from __future__ import annotations

import copy

import pytest

from factory_core.arch_diff import compare
from factory_core.arch_layers import compare_layers
from tests.arch_scan_support import (
    blob_id,
    commit_all,
    delete_paths,
    git_text,
    init_repo,
    parse_report,
    write_files,
)
from tests.test_independent_arch_layer_cli import cli, declaration_file
from tests.test_independent_arch_layers import (
    INNER,
    JOB,
    OUTER,
    PORT,
    TYPE,
    VALUE,
    classification,
    compiled,
    declaration,
    row,
)


def actual_history(root, before, after):
    home = root / "home"
    home.mkdir()
    repo = root / "repo"
    init_repo(repo, home=home)
    write_files(repo, before)
    base = commit_all(repo, "base", home=home)
    delete_paths(repo, set(before) - set(after))
    write_files(repo, after)
    head = commit_all(repo, "head", home=home)
    decl, sha = declaration_file(root / "external.json")
    report = parse_report(cli(repo, home, base, head, decl, sha))
    inventories = {
        "base": {path: blob_id(repo, base, path, home=home) for path in before},
        "head": {path: blob_id(repo, head, path, home=home) for path in after},
    }
    assert report["base"]["scanner_snapshot"]["commit"] == base
    assert report["head"]["scanner_snapshot"]["commit"] == head
    assert git_text(repo, ["status", "--porcelain=v1"], home=home) == ""
    return repo, home, base, head, decl, sha, report, inventories


def raw_diff(report, inventories, p, *, policy_only=False):
    snapshots = {}
    for label in ("base", "head"):
        snap = copy.deepcopy(report[label]["scanner_snapshot"])
        gaps = report[label]["layer_coverage"]["partial"]
        snap["scope"].update(partial=gaps, status="partial" if gaps else "conclusive")
        snapshots[label] = snap
    return compare(snapshots, inventories, p["policy"]["rules"], policy_only)["differential"]


@pytest.mark.parametrize(("variant", "expected"), [
    ("forwarding-replacement", "scope_transition"),
    ("removed-predecessor", "scope_transition"),
    ("retained-copy", "new_exact_rule_match"),
    ("changed-with-retained-competing-predecessor", "candidate_only"),
    ("changed-with-two-destinations", "candidate_only"),
    ("same-role-present-departure", "new_exact_rule_match"),
])
def test_actual_git_unchanged_blob_lineage_not_path_membership(tmp_path, variant, expected):
    predecessor = (
        "src/jobs/original.ts" if variant == "same-role-present-departure"
        else "src/transport/original.ts"
    )
    target = "src/jobs/moved.ts"
    other_old = "src/drivers/competing.ts"
    other_new = "src/jobs/second.ts"
    # Same bytes and equally-deep paths, not a claimed Git rename or symbol analysis.
    before = {OUTER: b"export type Row = string;\n", predecessor: TYPE}
    after = {OUTER: before[OUTER], target: TYPE}
    forwarding = b'export type { Row } from "../jobs/moved.ts";\n'
    if variant in ("forwarding-replacement", "changed-with-retained-competing-predecessor",
                   "changed-with-two-destinations", "same-role-present-departure"):
        after[predecessor] = forwarding
    if variant == "retained-copy":
        after[predecessor] = before[predecessor]
    if variant == "changed-with-retained-competing-predecessor":
        before[other_old] = TYPE
        after[other_old] = TYPE
    if variant == "changed-with-two-destinations":
        after[other_new] = TYPE
    *_, result, inventories = actual_history(tmp_path, before, after)
    assert inventories["base"][predecessor] == inventories["head"][target]
    if variant == "forwarding-replacement":
        assert predecessor in inventories["head"]
        assert inventories["head"][predecessor] != inventories["base"][predecessor]
    selected = row(result, source=target)
    assert selected["status"] == "new"
    assert classification(result, selected) == expected
    assert result["differential"] == raw_diff(result, inventories, compiled())


@pytest.fixture(scope="module")
def real_evidence(tmp_path_factory):
    # One file has two exact import occurrences of the same identity plus an
    # export-from group, a heuristic relative candidate, source partial gap,
    # and nonforbidden inward/same rows. A distinct head commit preserves all.
    root = tmp_path_factory.mktemp("layer-reconciliation")
    files = {
        OUTER: b"export type Row = string;\n",
        PORT: b"export interface Gateway {}\n",
        INNER: b"export const add = 1;\n",
        JOB: TYPE + VALUE + b'export type { Row } from "../drivers/store.ts";\n'
        + b'import { Row } from "../drivers/store";\n'
        + b'import { add } from "../calc/math.ts";\n'
        + b'import { Gateway } from "../ports/gateway.ts";\n'
        + b'import fs from "node:fs";\n'
        + b'const unknown = import(someDynamicPath);\n',
    }
    # Use actual constants for positive inward/same edges.
    from posixpath import relpath
    files[JOB] += ('import { add } from "' + relpath(INNER, "src/jobs") + '";\n').encode()
    files[JOB] += ('import { Gateway } from "' + relpath(PORT, "src/jobs") + '";\n').encode()
    # Separate static source isolates exact coverage mismatch without rebuilding gaps.
    exact = "src/jobs/static.ts"
    files[exact] = TYPE + VALUE
    h = actual_history(root, files, {**files, "readme.md": b"head commit only\n"})
    report, inventories = h[-2:]
    for label in ("base", "head"):
        cov = report[label]["layer_coverage"]
        edges = [e for f in cov["files"] for e in f["edges"]]
        assert any(e["status"] == "outward_exact_rule_match" for e in edges)
        assert any(e["status"] == "outward_heuristic_candidate" for e in edges)
        assert any(e["status"] == "inward_or_same_observed" for e in edges)
        assert cov["status"] == "partial"
        findings = report[label]["scanner_snapshot"]["findings"]
        assert any(len(f["occurrences"]) >= 2 for f in findings)
    return h


def _static_group(s):
    return next(f for f in s["scanner_snapshot"]["findings"]
                if f["identity"]["source_path"] == "src/jobs/static.ts")


def _partial_group(s):
    return next(f for f in s["scanner_snapshot"]["findings"]
                if f["identity"]["source_path"] == JOB and f["identity"]["edge_kind"] == "import")


def mutate(s, operation):
    findings = s["scanner_snapshot"]["findings"]
    g = _static_group(s)
    occ = g["occurrences"][0]
    if operation == "remove-group":
        findings.remove(g)
    elif operation == "remove-occurrence":
        g["occurrences"].pop(0)
    elif operation == "duplicate-group":
        findings.append(copy.deepcopy(g))
    elif operation == "empty-group":
        g["occurrences"].clear()
    elif operation == "duplicate-occurrence":
        g["occurrences"].append(copy.deepcopy(occ))
    elif operation == "changed-span":
        occ["span"]["start_byte"] += 1
    elif operation == "wrong-kind":
        g["identity"]["edge_kind"] = "export-from"
    elif operation == "wrong-rule":
        g["identity"]["rule_id"] = "layer-direction:kernel:shell"
    elif operation == "wrong-source":
        g["identity"]["source_path"] = JOB
    elif operation == "wrong-target":
        g["identity"]["target"] = "path:" + INNER
    elif operation in ("commit", "tree", "blob"):
        occ[operation] = "f" * len(occ[operation])
    elif operation == "specifier-not-string":
        occ["specifier"] = None
    elif operation == "specifier-wrong-path":
        occ["specifier"] = "../drivers/different.ts"
    elif operation == "partial-missing-occurrence":
        _partial_group(s)["occurrences"].pop()
    elif operation == "heuristic-missing-occurrence":
        q = _partial_group(s)
        idx = next(i for i, r in enumerate(q["occurrences"])
                   if r["specifier"] == "../drivers/store")
        del q["occurrences"][idx]
    elif operation == "observation-removed":
        cov = s["layer_coverage"]
        f = next(x for x in cov["files"] if x["path"] == "src/jobs/static.ts")
        e = f["edges"].pop(0)
        cov["edge_counts"][e["status"]] -= 1
    elif operation == "observation-duplicated":
        cov = s["layer_coverage"]
        f = next(x for x in cov["files"] if x["path"] == "src/jobs/static.ts")
        e = copy.deepcopy(f["edges"][0])
        f["edges"].insert(0, e)
        cov["edge_counts"][e["status"]] += 1
    else:
        raise AssertionError(operation)


@pytest.mark.parametrize("label", ["base", "head"])
@pytest.mark.parametrize("operation", [
    "remove-group", "remove-occurrence", "duplicate-group", "empty-group",
    "duplicate-occurrence", "changed-span", "wrong-kind", "wrong-rule",
    "wrong-source", "wrong-target", "commit", "tree", "blob",
    "specifier-not-string", "specifier-wrong-path", "partial-missing-occurrence",
    "heuristic-missing-occurrence", "observation-removed", "observation-duplicated",
])
def test_two_way_finding_observation_disagreement_refused_before_differential(
    real_evidence, label, operation,
):
    report, inventories = real_evidence[-2:]
    snapshots = {side: copy.deepcopy(report[side]) for side in ("base", "head")}
    mutate(snapshots[label], operation)
    with pytest.raises(ValueError):
        compare_layers(snapshots["base"], snapshots["head"], inventories, compiled())


def test_consistent_multioccurrence_exact_heuristic_partial_and_nonforbidden_records_remain_legal(
    real_evidence,
):
    report, inv = real_evidence[-2:]
    p = compiled()
    rebuilt = compare_layers(report["base"], report["head"], inv, p)
    assert rebuilt["differential"] == report["differential"] == raw_diff(report, inv, p)
    assert rebuilt["layer_review"] == report["layer_review"]
    assert all(r["status"] == "inherited" for r in rebuilt["differential"])
    assert all(r["classification"] == "not_new" for r in rebuilt["layer_review"])


def test_policy_only_snapshot_disagreement_refused(real_evidence):
    repo, home, _, head, decl, sha, _, inventories = real_evidence
    changed = declaration("revision-amendment05")
    # Same rule mapping under a new pinned revision, no code changes.
    head_decl, head_sha = declaration_file(decl.parent / "second.json", changed)
    policy_report = parse_report(cli(repo, home, head, head, head_decl, head_sha,
        ("--base-declaration", str(decl), "--base-declaration-sha256", sha)))
    p, hc = compiled(), compiled(changed)
    inv = {"base": inventories["head"], "head": inventories["head"]}
    valid = compare_layers(policy_report["base"], policy_report["head"], inv, p,
                           head_compiled=hc, policy_only=True)
    assert all(r["classification"] == "policy_change_only" for r in valid["layer_review"])
    for label in ("base", "head"):
        bad = {side: copy.deepcopy(policy_report[side]) for side in ("base", "head")}
        mutate(bad[label], "remove-group")
        with pytest.raises(ValueError):
            compare_layers(bad["base"], bad["head"], inv, p, head_compiled=hc, policy_only=True)


def test_genuinely_clean_actual_git_snapshot_remains_clean(tmp_path):
    before = {OUTER: b"export type Row = string;", PORT: b"export interface Gateway {}",
              JOB: b'const x = 1;\n'}
    after = {**before, JOB: b'const x = 2;\n'}
    *_, report, inv = actual_history(tmp_path, before, after)
    assert not report["differential"]
    assert compare_layers(report["base"], report["head"], inv, compiled())["differential"] == []
