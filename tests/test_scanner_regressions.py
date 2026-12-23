"""Regression authority: pinned source evidence must not invent changes or bytes.

These public maintenance tests run after acceptance. They are not the independent
Factory oracle. The inputs are synthetic Git trees or inert source, never a live
repository, target program, deployed service, or provider.
"""

import argparse
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from factory_core.arch_lexer import edges
from factory_core.manifest import digest_bytes, digest_obj
from factory_core.refactor_policy import Refusal, projection
from factory_runtime.cli import main
from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.mutation_policy import MutationPolicy
from factory_runtime.refactor_objects import load_tree
from factory_runtime.refactor_plan import compile_plan
from factory_runtime.refactor_scan import advisory
from factory_runtime.refactor_scan import architecture as refactor_architecture
from factory_runtime.review_lenses import architecture, portfolio
from factory_runtime.review_mutations import mutations
from factory_runtime.review_objects import read_pair
from factory_runtime.review_policy import Authority
from factory_runtime.review_scope import ReviewScope
from tests.arch_scan_support import commit_all, git_text, init_repo, tree_id, write_files

_OLD = "src/ui/entry.ts"
_NEW = "src/ui/renamed.ts"
_DB = "src/db/store.ts"
_DEPENDENCY = 'import "../db/store";\n'
_POLICY: dict[str, Any] = {
    "architecture": {
        "schema": "factory-arch-policy/1",
        "revision": "fixture",
        "rules": [{
            "id": "ui-to-store",
            "kind": "forbidden-dependency",
            "from": ["src/ui/"],
            "to": ["src/db/"],
            "to_packages": [],
        }],
    },
    "owners": [{"prefix": "src/", "owner": "fixture-owner"}],
}
_BUDGET = 160 * 1024


@dataclass(frozen=True)
class _Repo:
    path: Path
    home: Path

    def pair(
        self, before: Mapping[str, str | bytes], after: Mapping[str, str | bytes]
    ) -> tuple[str, str]:
        write_files(self.path, before)
        base = commit_all(self.path, "before", home=self.home)
        for p in before.keys() - after.keys():
            (self.path / p).unlink()
        write_files(self.path, after)
        head = commit_all(self.path, "after", home=self.home)
        return base, head

    def snapshot(self, commit: str) -> ObjectSnapshot:
        return load_tree(self.path, commit, tree_id(self.path, commit, home=self.home))

    def scope(self, base: str, head: str, *paths: str) -> ReviewScope:
        _, before, after = read_pair(self.path, base, base, head)
        return ReviewScope.read(paths, before, after)


@pytest.fixture
def repo(tmp_path: Path) -> _Repo:
    path = tmp_path / "repo"
    init_repo(path, home=tmp_path)
    return _Repo(path, tmp_path)


@pytest.mark.parametrize(
    ("before", "after", "status"),
    [
        ('"unfinished', _DEPENDENCY, "coverage_lost"),
        (_DEPENDENCY + '"unfinished', _DEPENDENCY * 2, "coverage_lost"),
        ("export const x = 1;\n", _DEPENDENCY, "new"),
    ],
    ids=["repair-is-not-new", "repair-is-not-worse", "clean-baseline-new-edge"],
)
def test_native_diff_needs_a_baseline_that_can_disprove_the_edge(
    repo: _Repo, before: str, after: str, status: str,
) -> None:
    target = "export const value = 1;\n"
    base, head = repo.pair({_OLD: before, _DB: target}, {_OLD: after, _DB: target})
    report = refactor_architecture(base, repo.snapshot(base), repo.snapshot(head), _POLICY)
    summary = report["architecture"]["summary"]
    assert summary[status] == 1
    assert sum(summary.values()) == 1


def test_native_diff_does_not_call_a_move_from_unreadable_source_new(repo: _Repo) -> None:
    target = "export const value = 1;\n"
    b, h = repo.pair({_OLD: '"unfinished', _DB: target}, {_NEW: _DEPENDENCY, _DB: target})
    summary = refactor_architecture(b, repo.snapshot(b), repo.snapshot(h), _POLICY)[
        "architecture"
    ]["summary"]
    assert summary["rename_ambiguous"] == 1 and not summary["new"] and not summary["worsened"]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (
            b'if (ready(check())) /require("not-a-call")/.test(text); require("actual");',
            [("require", "actual")],
        ),
        (b'const length = object.if(x) / require("actual");', [("require", "actual")]),
        (
            b'import("actual", {with: {type: "json"}});',
            [("dynamic-import", "actual")],
        ),
        (b'import(moduleName, {with: {type: "json"}});', [("dynamic-specifier", None)]),
        (b'import("actual", {with: {type: "json"});', [("dynamic-specifier", None)]),
        ('require("a\u2028b\u2029c");'.encode(), [("require", "a\u2028b\u2029c")]),
        ('if (ready) /a\u2028require("not-a-call")/.test(text);'.encode(), [("unparseable", None)]),
    ],
    ids=[
        "control-header-regex", "expression-division", "bounded-import-options",
        "computed-specifier", "unbalanced-options", "unicode-string", "unicode-regex",
    ],
)
def test_lexical_edges_preserve_literal_boundaries(
    data: bytes, expected: list[tuple[str, str | None]],
) -> None:
    assert [(kind, spec) for kind, spec, _ in edges(data, tsx=False)] == expected


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ('write( /* layout */ "right" );', 'write(\n"left"\n);', "uncertain"),
        ('write("right");', 'write("left");', "uncertain"),
        ('write( /* layout */ "left" );', 'write(\n"right"\n);', "history"),
        ('write("left"); write("third");', 'write("right");', "findings"),
    ],
    ids=["formatted-swap", "exact-swap", "formatting-in-place", "real-increase"],
)
def test_mutation_moves_compare_tokens_without_changing_evidence(
    repo: _Repo, first: str, second: str, expected: str,
) -> None:
    def module(a: str, b: str) -> str:
        return (
            'import { write } from "fixture-store";\n'
            f"function first() {{ {a} }}\nfunction second() {{ {b} }}\n"
        )

    old = module('write("left");', 'write("right");')
    new = module(first, second)
    b, h = repo.pair({_OLD: old}, {_OLD: new})
    policy = {
        "schema": "factory-mutation-policy/2",
        "revision": "fixture",
        "call_grammar": "nested-explicit/1",
        "owners": _POLICY["owners"],
        "rules": [{
            "id": "fixture-write",
            "kind": "direct-foreign-mutation",
            "from": ["src/ui/"],
            "owner": "store",
            "module": "fixture-store",
            "export": "write",
            "arity": 1,
        }],
    }
    report = mutations(
        repo.scope(b, h, _OLD), MutationPolicy(policy, {"projection_digest": "fixture"})
    )
    if expected == "uncertain":
        assert len(report["uncertain"]) == 2
        assert {row["reason"] for row in report["uncertain"]} == {"scope-ambiguous"}
        assert not report["findings"] and not report["history"]
    elif expected == "history":
        assert [row["status"] for row in report["history"]] == ["inherited", "inherited"]
        assert not report["uncertain"] and not report["findings"]
    else:
        row, = report["findings"]
        assert row["status"] == "worsened" and row["head"]["count"] == 2
        assert not report["uncertain"]
    for row in report[expected]:
        for label, data in (("base", old.encode()), ("head", new.encode())):
            for witness in row[label]["occurrences"]:
                call = witness["call"]
                span = call["span"]
                actual = data[span["start_byte"] : span["end_byte"]]
                assert actual.startswith(b"write(")
                assert call["span_sha256"] == digest_bytes(actual)


@pytest.mark.parametrize(("path", "eligible"), [(_OLD, False), (_NEW, True)])
def test_move_history_follows_either_selection_but_repairs_only_selected_head(
    repo: _Repo, path: str, eligible: bool,
) -> None:
    target = "export const value = 1;\n"
    base, head = repo.pair({_OLD: _DEPENDENCY, _DB: target}, {_NEW: _DEPENDENCY, _DB: target})
    authority = Authority(_POLICY, projection(_POLICY), {})
    report = architecture(base, repo.scope(base, head, path), authority)
    row, = report["history"]
    assert row["status"] == "inherited"
    assert row["base"]["source"]["path"] == _OLD and row["head"]["source"]["path"] == _NEW
    repairs = portfolio(report, {"leads": []})
    assert [r["evidence_id"] for r in repairs] == ([row["id"]] if eligible else [])


@pytest.mark.parametrize("same_path_gap", [False, True])
def test_unchanged_partial_sibling_is_not_a_retirement_veto(
    repo: _Repo, same_path_gap: bool,
) -> None:
    fixed = "import(computed);\n" if same_path_gap else "export const local = 3;\n"
    common = {_DB: "export const value = 1;\n", "src/ui/helper.ts": "import(computed);\n"}
    b, h = repo.pair({_OLD: _DEPENDENCY, **common}, {_OLD: fixed, **common})
    report = architecture(b, repo.scope(b, h, _OLD), Authority(_POLICY, projection(_POLICY), {}))
    if same_path_gap:
        assert not report["history"]
        assert [r["status"] for r in report["uncertain"]] == ["unknown"]
    else:
        assert [r["status"] for r in report["history"]] == ["resolved"]
        assert not report["uncertain"]


def test_plan_prepare_ref_is_exact_even_after_same_tree_advance(repo: _Repo) -> None:
    b, h = repo.pair({"a.py": "data = 0\n"}, {"a.py": "data = 1\n"})
    ref = git_text(repo.path, ["symbolic-ref", "HEAD"], home=repo.home)
    args = argparse.Namespace(
        repo=repo.path.resolve(), repo_id="fixture", ref=ref, base=b, head=h,
        expect_merge_base=b, path=["a.py"], expect_patch="a" * 64,
        owner_policy_sha256="b" * 64, owner_policy=repo.home / "absent-policy.json",
    )
    # A live ref reaches the deliberate missing-policy sentinel. The stale ref may not.
    with pytest.raises(Refusal, match="^policy-digest-mismatch$"):
        compile_plan(args, {})
    moved = commit_all(repo.path, "same tree, different commit", home=repo.home)
    assert moved != h and repo.snapshot(moved).tree == repo.snapshot(h).tree
    with pytest.raises(Refusal, match="^stale-head$"):
        compile_plan(args, {})
    git_text(repo.path, ["update-ref", "-d", ref], home=repo.home)
    with pytest.raises(Refusal, match="^stale-head$"):
        compile_plan(args, {})


def test_base_only_selection_proves_absence_without_hiding_an_eligible_patch(repo: _Repo) -> None:
    baseline = "def check(value):\n    return True\n"
    proposed = (
        "def check(value):\n    if value:\n        return True\n    else:\n        return False\n"
    )
    b, h = repo.pair({"old.py": "gone = True\n", "keep.py": baseline}, {"keep.py": proposed})
    before, after = repo.snapshot(b), repo.snapshot(h)
    report = advisory(repo.path, b, ["old.py", "keep.py"], before, after)
    candidate, = report["patch_candidates"]
    assert candidate["path"] == "keep.py"
    scope = report["snapshots"]["head"]["scope"]
    assert scope["files_scanned"] == 1
    absent, = scope["proven_absent"]
    assert absent["path"] == "old.py" and absent["status"] == "absent"
    with pytest.raises(Refusal, match="^incomplete-scope$"):
        advisory(repo.path, b, ["absent.py", "keep.py"], before, after)


def _closure_policy(base: str, root: str) -> dict:
    return {
        **_POLICY, "effective_merge_base": base,
        "architecture": {**_POLICY["architecture"], "rules": []},
        "reachability": {
            "paths": ["src/"], "entrypoints": [root],
            "resolver": "literal-relative-accepted-arch-lexer",
            "public_external_entrypoints": "none",
        },
    }


def test_empty_owner_rule_scope_does_not_hide_reachability_uncertainty(repo: _Repo) -> None:
    source = "src/tool.ts"
    b, h = repo.pair({source: "export const x = 1;\n"}, {source: "import(computed);\n"})
    before, after = repo.snapshot(b), repo.snapshot(h)
    policy = _closure_policy(b, source)
    control = refactor_architecture(b, before, before, policy)
    result = refactor_architecture(b, before, after, policy)
    assert control["owner_drift"]["status"] == result["owner_drift"]["status"] == "no-new-findings"
    assert control["reachability"]["status"] == "complete"
    assert result["reachability"]["status"] == "unknown"
    unrelated = refactor_architecture(
        b, before, after, {**policy, "architecture": _POLICY["architecture"]}
    )
    assert unrelated["owner_drift"]["status"] == "no-new-findings"
    applicable = {
        **_POLICY["architecture"],
        "rules": [{**_POLICY["architecture"]["rules"][0], "from": ["src/"]}],
    }
    matching = refactor_architecture(b, before, after, {**policy, "architecture": applicable})
    assert matching["owner_drift"]["status"] == "unknown"


def _chain(size: int) -> dict[str, str]:
    paths = ["src/root.ts", *(f"src/part_{i:03}_{'x' * 48}.ts" for i in range(1, size))]
    files = {
        path: f'import "./{Path(child).stem}";\n'
        for path, child in zip(paths, paths[1:], strict=False)
    }
    return {**files, paths[-1]: "export const tip = true;\n"}


def test_graph_budget_applies_to_full_witness_envelope(repo: _Repo) -> None:
    # The 84-node pair fit before classification/witnesses (about 147 KiB of JSON),
    # so a guard on only the unclassified graph cannot pass this control.
    b, h = repo.pair(_chain(12), _chain(84))
    before, after = repo.snapshot(b), repo.snapshot(h)
    policy = _closure_policy(b, "src/root.ts")
    complete = refactor_architecture(b, before, before, policy)["reachability"]
    assert complete["status"] == "complete"
    assert len(json.dumps(complete).encode()) <= _BUDGET
    assert all(
        row["status"] == "reachable" and row["witness"]
        for row in complete["snapshots"]["head"]["nodes"]
    )
    large_policy = _closure_policy(h, "src/root.ts")
    large = refactor_architecture(h, after, after, large_policy)["reachability"]
    assert large["status"] == "unknown" and large["reason"] == "graph-receipt-limit"
    assert not {"snapshots", "gained", "lost"}.intersection(large)


def test_python_bom_keeps_original_first_line_spans(repo: _Repo) -> None:
    raw = b"\xef\xbb\xbfdef test_shape(): assert True\n"
    plain = raw[3:]
    b, h = repo.pair({}, {"test_bom.py": raw, "test_plain.py": plain})
    before, after = repo.snapshot(b), repo.snapshot(h)
    report = advisory(repo.path, b, ["test_bom.py", "test_plain.py"], before, after)
    scope = report["snapshots"]["head"]["scope"]
    assert scope["files_scanned"] == 2 and not scope["unknowns"]
    proof, = [r for r in report["test_evidence"] if r["path"] == "test_bom.py"]
    span = proof["span"]
    first_line = plain.rstrip(b"\n")
    assert raw[span["start_byte"] : span["end_byte"]] == first_line
    assert proof["span_sha256"] == digest_bytes(first_line)


def test_python_cookie_requires_actual_preamble_placement(repo: _Repo) -> None:
    files = {
        "lookalike.py": b"item = 1\n# coding: latin-1\n",
        "declared.py": b"#!/usr/bin/env python3\n# coding: latin-1\n",
    }
    b, h = repo.pair(files, files)
    before, after = repo.snapshot(b), repo.snapshot(h)
    report = advisory(repo.path, b, ["lookalike.py"], before, after)
    assert report["snapshots"]["head"]["scope"]["files_scanned"] == 1
    with pytest.raises(Refusal, match="^incomplete-scope$"):
        advisory(repo.path, b, ["declared.py"], before, after)


def test_python_bom_does_not_admit_code_that_fails_compilation(repo: _Repo) -> None:
    b, h = repo.pair({}, {"invalid.py": b"\xef\xbb\xbfbreak\n"})
    with pytest.raises(Refusal, match="^incomplete-scope$"):
        advisory(repo.path, b, ["invalid.py"], repo.snapshot(b), repo.snapshot(h))


def test_owner_policy_pins_external_regular_file_and_base_anchor(repo: _Repo) -> None:
    arch = _POLICY["architecture"]
    raw = json.dumps(arch).encode()
    anchor = "ARCHITECTURE.json"
    base, head = repo.pair({anchor: raw}, {anchor: raw, "sample.txt": b"head"})
    _, before, _ = read_pair(repo.path, base, base, head)
    owner = repo.home / "policy.json"
    owner.write_bytes(raw)
    args = argparse.Namespace(
        policy=owner, policy_sha256=digest_bytes(raw),
        anchor_path=anchor, anchor_blob=before.objects[anchor], anchor_sha256=digest_bytes(raw),
    )
    verified = Authority.read(repo.path.resolve(), args, before)
    assert verified.arch["rules"] == arch["rules"]
    assert verified.evidence["anchor"]["commit"] == base

    for path, refusal in (
        (repo.path / anchor, "policy-inside-repository"),
        (owner.with_name("linked-policy.json"), "policy-digest-mismatch"),
    ):
        if not path.exists():
            path.symlink_to(owner)
        args.policy = path
        with pytest.raises(Refusal, match=f"^{refusal}$"):
            Authority.read(repo.path.resolve(), args, before)
    args.policy = owner
    args.anchor_sha256 = "0" * 64
    with pytest.raises(Refusal, match="^anchor-mismatch$"):
        Authority.read(repo.path.resolve(), args, before)


@pytest.mark.parametrize("suffix, expected", [
    (".ts", "owner-drift"), (".js", "unknown"), (".md", "no-new-findings"),
])
def test_refactor_owner_coverage_distinguishes_unobserved_js_from_prose(
    repo: _Repo, suffix: str, expected: str,
) -> None:
    path = "src/ui/entry" + suffix
    shared = {_DB: "export const store = 1;\n"}
    b, h = repo.pair({path: "", **shared}, {path: _DEPENDENCY, **shared})
    report = refactor_architecture(b, repo.snapshot(b), repo.snapshot(h), _POLICY)
    assert report["owner_drift"]["status"] == expected


@pytest.mark.parametrize("name,status", [
    ("README.md", "complete"),
    ("config/deno.json", "unknown"),
    ("nested/deno.jsonc", "unknown"),
])
def test_refactor_reachability_accounts_for_unvalidated_deno_configuration(
    repo: _Repo, name: str, status: str,
) -> None:
    entry = "src/entry.ts"
    b, h = repo.pair({entry: "export const root = 1;\n"}, {
        entry: "export const root = 1;\n", name: "{}\n",
    })
    report = refactor_architecture(
        b, repo.snapshot(b), repo.snapshot(h), _closure_policy(b, entry),
    )
    assert report["reachability"]["status"] == status


def test_refactor_plan_binds_prose_separately_and_rechecks_live_ref(
    repo: _Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from factory_runtime import refactor_plan

    baseline = "def check(value):\n    return True\n"
    candidate = (
        "def check(value):\n    if value:\n        return True\n    else:\n        return False\n"
    )
    b, h = repo.pair({"keep.py": baseline, "README.md": "Before\n"}, {
        "keep.py": candidate, "README.md": "After\n",
    })
    before, after = repo.snapshot(b), repo.snapshot(h)
    patch, = advisory(repo.path, b, ["keep.py"], before, after)["patch_candidates"]
    owner_policy = repo.home / "owner-policy.json"
    raw = json.dumps({
        **_POLICY, "schema": "factory-owner-refactor/1", "repo": "fixture",
        "effective_merge_base": b, "revision": "fixture",
        "owners": [{"prefix": "keep.py", "owner": "fixture"}],
        "refactors": [{"kind": "simplify-boolean-return", "owner": "fixture",
                       "max_changed_lines": 5, "paths": ["keep.py"]}],
    }).encode()
    owner_policy.write_bytes(raw)
    ref = git_text(repo.path, ["symbolic-ref", "HEAD"], home=repo.home)
    args = argparse.Namespace(
        repo=repo.path.resolve(), repo_id="fixture", ref=ref, base=b, head=h,
        expect_merge_base=b, path=["keep.py", "README.md"], expect_patch=patch["digest"],
        owner_policy_sha256=digest_bytes(raw), owner_policy=owner_policy,
    )
    evidence: dict[str, Any] = {}
    assert compile_plan(args, evidence).patch == patch
    for label, snapshot in (("base", before), ("head", after)):
        scope = evidence["advisory"]["snapshots"][label]["scope"]
        assert scope["files_scanned"] == 1
        assert scope["non_source"] == [
            dict(path="README.md", status="not-source", blob=snapshot.objects["README.md"]),
        ]
    token = refactor_plan.toolchain

    def advance(path: Path):
        result = token(path)
        moved = commit_all(repo.path, "same tree during analysis", home=repo.home)
        assert moved != h and repo.snapshot(moved).tree == after.tree
        return result

    monkeypatch.setattr(refactor_plan, "toolchain", advance)
    with pytest.raises(Refusal, match="^stale-head$"):
        compile_plan(args, {})


_HELPER = "aux/flags.py"
_README = "aux/notes/README"
_SIMPLE = "def check(value):\n    return True\n"
_BRANCH = "def check(value):\n    if value:\n        return True\n    else:\n        return False\n"


def _refactor_request(repo: _Repo, base: str, head: str, capsys: pytest.CaptureFixture):
    pins = [
        "--repo", str(repo.path), "--base", base, "--head", head,
    ]
    assert main(["advisory-scan", *pins, "--path", _HELPER]) == 0
    patch, = json.loads(capsys.readouterr().out)["patch_candidates"]
    policy_path = repo.home / "policy.json"
    policy = {
        **_POLICY, "schema": "factory-owner-refactor/1", "repo": "fixture",
        "effective_merge_base": base, "revision": "fixture",
        "owners": [
            {"prefix": "aux/", "owner": "tools"}, {"prefix": "src/ui/", "owner": "ui"},
            {"prefix": "src/db/", "owner": "storage"},
        ],
        "refactors": [{"kind": "simplify-boolean-return", "owner": "tools",
                       "max_changed_lines": 5, "paths": [_HELPER]}],
    }
    policy_bytes = json.dumps(policy).encode()
    policy_path.write_bytes(policy_bytes)
    ref = git_text(repo.path, ["symbolic-ref", "HEAD"], home=repo.home)

    def request(selector: str | tuple[str, ...], status: int) -> dict[str, Any]:
        selectors = (selector,) if isinstance(selector, str) else selector
        path_flags = [word for path in selectors for word in ("--path", path)]
        assert main([
            "refactor-candidate", *pins, "--repo-id", "fixture", "--ref", ref,
            *path_flags, "--expect-merge-base", base, "--expect-patch", patch["digest"],
            "--owner-policy", str(policy_path), "--owner-policy-sha256", digest_bytes(policy_bytes),
        ]) == status
        result = json.loads(capsys.readouterr().out)
        assert "patch" not in result and "verification" not in result
        return result

    return request


@pytest.mark.parametrize(("pathname", "prior", "current", "reason"), [
    ("src/ui/use.js", "", _DEPENDENCY, "incomplete-scope"),
    ("src/vendor/use.js", "", _DEPENDENCY, None),
    (_OLD, "", _DEPENDENCY, "owner-drift"),
    (_OLD, _DEPENDENCY, _DEPENDENCY, None),
    (_OLD, "", "export const answer = 42;\n", None),
])
def test_refactor_cli_checks_owner_rule_outside_literal_python_scope(
    repo: _Repo, capsys: pytest.CaptureFixture, pathname: str, prior: str, current: str,
    reason: str | None,
) -> None:
    target = {_DB: "export const store = 1;\n"}
    b, h = repo.pair({**target, _HELPER: _SIMPLE, pathname: prior}, {
        **target, _HELPER: _BRANCH, pathname: current,
    })
    packet = _refactor_request(repo, b, h, capsys)(_HELPER, 2 if reason else 0)
    owner = packet["evidence"]["owner_drift"]
    if reason:
        assert packet["reason"] == reason and "plan" not in packet
    if reason == "incomplete-scope":
        assert owner["status"] == "unknown"
        assert "unsupported-language" in owner["reasons"]
    elif reason == "owner-drift":
        finding, = owner["findings"]
        assert finding["status"] == "new"
        assert (finding["source_owner"], finding["target_owner"]) == ("ui", "storage")
        assert (finding["head"]["source"]["path"], finding["head"]["target"]["path"]) == (
            pathname, _DB,
        )
    else:
        assert owner["status"] == "no-new-findings" and not owner["reasons"]


def test_refactor_cli_directory_scopes_regular_docs_without_editing_them(
    repo: _Repo, capsys: pytest.CaptureFixture,
) -> None:
    b, h = repo.pair({_HELPER: _SIMPLE, _README: "Old\n"}, {
        _HELPER: _BRANCH, _README: "New\n", "aux/notes/guide.rst": "Guide\n",
    })
    request = _refactor_request(repo, b, h, capsys)
    file = request(_HELPER, 0)
    directory = request("aux", 0)
    for result, literal in ((file, _HELPER), (directory, "aux")):
        assert result["plan"]["paths"] == [literal]
        assert result["plan_digest"] == digest_obj(result["plan"])
        assert result["plan"]["evidence_digest"] == digest_obj(result["evidence"])
    assert directory["plan_digest"] != file["plan_digest"]
    assert directory["plan"]["patch"] == file["plan"]["patch"]
    assert directory["plan"]["delta"] == file["plan"]["delta"]
    scans = directory["evidence"]["advisory"]["snapshots"]
    assert scans["base"]["scope"]["non_source"] == [
        dict(path=_README, status="not-source", blob=repo.snapshot(b).objects[_README]),
    ]
    assert scans["head"]["scope"]["non_source"] == [
        dict(path=path, status="not-source", blob=repo.snapshot(h).objects[path])
        for path in (_README, "aux/notes/guide.rst")
    ]
    refused = request(_README, 2)
    assert refused["reason"] == "incomplete-scope" and "plan" not in refused


def test_refactor_cli_does_not_exempt_symlink_named_readme(
    repo: _Repo, capsys: pytest.CaptureFixture,
) -> None:
    b, _ = repo.pair({_HELPER: _SIMPLE}, {_HELPER: _BRANCH})
    link = repo.path / _README
    link.parent.mkdir()
    link.symlink_to("../flags.py")
    h = commit_all(repo.path, "nonregular leaf", home=repo.home)
    packet = _refactor_request(repo, b, h, capsys)("aux", 2)
    assert packet["reason"] == "incomplete-scope" and "plan" not in packet


def test_refactor_cli_unclassified_regular_leaf_remains_incomplete(
    repo: _Repo, capsys: pytest.CaptureFixture,
) -> None:
    b, h = repo.pair({_HELPER: _SIMPLE}, {_HELPER: _BRANCH, "aux/local.data": "unclassified\n"})
    request = _refactor_request(repo, b, h, capsys)
    assert request(_HELPER, 0)["status"] == "plan"
    refused = request("aux", 2)
    assert refused["reason"] == "incomplete-scope" and "plan" not in refused


@pytest.mark.parametrize("added", [True, False], ids=["added", "removed"])
def test_refactor_verified_docs_root_absence_is_symmetric(
    repo: _Repo, capsys: pytest.CaptureFixture, added: bool,
) -> None:
    docs = {
        "notes/reference/README": "An inert overview.\n",
        "notes/reference/guide.md": "# A guide\n",
        "notes/reference/appendix.rst": "An inert appendix.\n",
    }
    root = "notes/reference"
    b, h = repo.pair(
        {_HELPER: _SIMPLE, **({} if added else docs)},
        {_HELPER: _BRANCH, **(docs if added else {})},
    )
    request = _refactor_request(repo, b, h, capsys)
    baseline = request(_HELPER, 0)
    selected = request((_HELPER, root), 0)
    assert selected["plan"]["paths"] == [_HELPER, root]
    assert selected["plan_digest"] == digest_obj(selected["plan"])
    assert selected["plan"]["evidence_digest"] == digest_obj(selected["evidence"])
    assert selected["plan_digest"] != baseline["plan_digest"]
    assert selected["plan"]["patch"] == baseline["plan"]["patch"]
    assert selected["plan"]["delta"] == baseline["plan"]["delta"]
    assert selected["plan"]["delta"]["path"] == _HELPER

    present, absent = ("head", "base") if added else ("base", "head")
    present_tree = repo.snapshot(h if added else b)
    absent_tree = repo.snapshot(b if added else h)
    scopes = selected["evidence"]["advisory"]["snapshots"]
    assert scopes[present]["scope"]["non_source"] == [
        dict(path=path, status="not-source", blob=present_tree.objects[path])
        for path in sorted(docs)
    ]
    assert scopes[absent]["scope"]["proven_absent"] == [
        dict(path=root, status="absent", component=root, tree=absent_tree.tree),
    ]
    assert "non_source" not in scopes[absent]["scope"]
    for side in (present, absent):
        assert scopes[side]["scope"]["files_scanned"] == 1
        assert scopes[side]["scope"]["excluded_files"] == 0
        assert scopes[side]["scope"]["unmatched_paths"] == []
    assert request((root,), 2)["reason"] == "incomplete-scope"
    assert request((_HELPER, "notes/missing"), 2)["reason"] == "incomplete-scope"
    assert git_text(repo.path, ["status", "--porcelain=v1"], home=repo.home) == ""


@pytest.mark.parametrize("case", ["ancestor-file", "unsupported-format", "nonregular"])
def test_mixed_refactor_does_not_waive_unavailable_root(
    repo: _Repo, capsys: pytest.CaptureFixture, case: str,
) -> None:
    root = "notes/reference"
    before: dict[str, str | bytes] = {_HELPER: _SIMPLE}
    after: dict[str, str | bytes] = {_HELPER: _BRANCH, root + "/guide.md": "known prose\n"}
    if case == "ancestor-file":
        before["notes"] = "a regular file, not a directory\n"
    elif case == "unsupported-format":
        after[root + "/opaque.unknown"] = "unclassified\n"
    b, h = repo.pair(before, after)
    if case == "nonregular":
        (repo.path / root / "symbolic.md").symlink_to("guide.md")
        h = commit_all(repo.path, "nonregular doc leaf", home=repo.home)
    packet = _refactor_request(repo, b, h, capsys)((_HELPER, root), 2)
    assert packet["reason"] == "incomplete-scope" and "plan" not in packet
    assert git_text(repo.path, ["status", "--porcelain=v1"], home=repo.home) == ""


@pytest.mark.parametrize("blocked", ["notes", "notes/reference"])
@pytest.mark.parametrize("blocked_before", [True, False], ids=["before", "after"])
def test_exact_doc_leaf_blocked_by_regular_ancestor_is_not_absent(
    repo: _Repo, capsys: pytest.CaptureFixture, blocked: str, blocked_before: bool,
) -> None:
    leaf = "notes/reference/guide.md"
    file = {blocked: "ordinary blocking file\n"}
    docs = {leaf: "ordinary documentation\n"}
    before, after = (file, docs) if blocked_before else (docs, file)
    write_files(repo.path, {_HELPER: _SIMPLE, **before})
    b = commit_all(repo.path, "before", home=repo.home)
    for path in before:
        (repo.path / path).unlink()
    if not blocked_before:
        parent = (repo.path / leaf).parent
        while parent != repo.path and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    write_files(repo.path, {_HELPER: _BRANCH, **after})
    h = commit_all(repo.path, "after", home=repo.home)
    request = _refactor_request(repo, b, h, capsys)
    assert request(_HELPER, 0)["status"] == "plan"
    for selector in (leaf, blocked):
        refused = request((_HELPER, selector), 2)
        assert refused["reason"] == "incomplete-scope" and "plan" not in refused
    assert git_text(repo.path, ["status", "--porcelain=v1"], home=repo.home) == ""


@pytest.mark.parametrize("present", ["before", "after", "both", "neither"])
def test_exact_doc_leaf_keeps_genuine_absence_and_present_evidence(
    repo: _Repo, capsys: pytest.CaptureFixture, present: str,
) -> None:
    leaf = "notes/reference/guide.md"
    docs = {leaf: "ordinary documentation\n"}
    b, h = repo.pair(
        {_HELPER: _SIMPLE, **(docs if present in ("before", "both") else {})},
        {_HELPER: _BRANCH, **(docs if present in ("after", "both") else {})},
    )
    request = _refactor_request(repo, b, h, capsys)
    baseline = request(_HELPER, 0)
    if present == "neither":
        assert request((_HELPER, leaf), 2)["reason"] == "incomplete-scope"
        return
    packet = request((_HELPER, leaf), 0)
    assert packet["plan"]["paths"] == [_HELPER, leaf]
    assert packet["plan"]["patch"] == baseline["plan"]["patch"]
    assert packet["plan"]["delta"] == baseline["plan"]["delta"]
    assert packet["plan_digest"] != baseline["plan_digest"]
    assert packet["plan_digest"] == digest_obj(packet["plan"])
    assert packet["plan"]["evidence_digest"] == digest_obj(packet["evidence"])
    for side, commit in (("base", b), ("head", h)):
        scope = packet["evidence"]["advisory"]["snapshots"][side]["scope"]
        assert scope["files_scanned"] == 1
        assert not scope["unmatched_paths"]
        observed = repo.snapshot(commit)
        if leaf in observed.objects:
            assert scope["non_source"] == [
                dict(path=leaf, status="not-source", blob=observed.objects[leaf]),
            ]
        else:
            assert scope["proven_absent"] == [
                dict(path=leaf, status="absent", component=leaf, tree=observed.tree),
            ]
    assert git_text(repo.path, ["status", "--porcelain=v1"], home=repo.home) == ""


@pytest.mark.parametrize("added", [True, False], ids=["added", "removed"])
@pytest.mark.parametrize("selection", ["leaf", "multiple", "overlap", "directory"])
def test_refactor_non_source_inventory_contains_only_present_blobs(
    repo: _Repo, capsys: pytest.CaptureFixture, added: bool, selection: str,
) -> None:
    root = "notes/reference"
    guide = root + "/guide.md"
    appendix = root + "/appendix.rst"
    stable = root + "/README"
    changed = {guide: "guide prose\n", appendix: "appendix prose\n"}
    common = {stable: "stable prose\n"}
    b, h = repo.pair(
        {_HELPER: _SIMPLE, **common, **({} if added else changed)},
        {_HELPER: _BRANCH, **common, **(changed if added else {})},
    )
    selectors = {
        "leaf": (guide,),
        "multiple": (guide, appendix),
        "overlap": (root, guide, appendix),
        "directory": (root,),
    }[selection]
    request = _refactor_request(repo, b, h, capsys)
    baseline = request(_HELPER, 0)
    packet = request((_HELPER, *selectors), 0)
    assert packet["plan"]["paths"] == sorted((_HELPER, *selectors))
    assert packet["plan"]["patch"] == baseline["plan"]["patch"]
    assert packet["plan"]["delta"] == baseline["plan"]["delta"]
    assert packet["plan_digest"] != baseline["plan_digest"]
    assert packet["plan_digest"] == digest_obj(packet["plan"])
    assert packet["plan"]["evidence_digest"] == digest_obj(packet["evidence"])
    for side, commit in (("base", b), ("head", h)):
        scope = packet["evidence"]["advisory"]["snapshots"][side]["scope"]
        snapshot = repo.snapshot(commit)
        selected_docs = [
            path for path in sorted((*common, *changed))
            if any(path == s or path.startswith(s + "/") for s in selectors)
        ]
        present = [
            dict(path=path, status="not-source", blob=snapshot.objects[path])
            for path in selected_docs if path in snapshot.objects
        ]
        absent = [
            dict(path=path, status="absent", component=path, tree=snapshot.tree)
            for path in sorted(selectors)
            if path in changed and path not in snapshot.objects
        ]
        assert scope.get("non_source", []) == present
        assert scope.get("proven_absent", []) == absent
        assert scope["files_scanned"] == 1 and scope["excluded_files"] == 0
        assert not scope["unmatched_paths"]
    assert git_text(repo.path, ["status", "--porcelain=v1"], home=repo.home) == ""
