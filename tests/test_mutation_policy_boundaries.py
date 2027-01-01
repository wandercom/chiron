"""S-chiron-442-1: pinned scans must validate atomic rules and bind evidence to scope."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from factory_core.manifest import digest_obj
from factory_runtime.cli import main
from tests.arch_scan_support import (
    blob_id,
    commit_all,
    default_policy_obj,
    init_repo,
    write_files,
    write_policy,
)


def atomic_rule(**changes):
    return {
        "id": "seed-rule",
        "kind": "required-atomic-argument",
        "from": ["src/"],
        "owner": "db",
        "module": "@fixture/owner",
        "export": "seed",
        "arity": 1,
        "argument": 0,
        "property": "onlyMissing",
        "value": True,
        **changes,
    }


def pinned_scan(home, *rules):
    policy = {
        "schema": "factory-mutation-policy/2",
        "call_grammar": "nested-explicit/1",
        "revision": "r1",
        "owners": [{"prefix": "src/", "owner": "ui"}, {"prefix": "src/db/", "owner": "db"}],
        "rules": list(rules),
    }
    repo = home / "repo"
    init_repo(repo, home=home)
    arch, arch_pin = write_policy(home / "arch.json", default_policy_obj())
    calls, calls_pin = write_policy(home / "calls.json", policy)
    arch_path = ".rule-review/rules/arch.json"
    calls_path = ".rule-review/rules/calls.json"
    write_files(repo, {arch_path: arch.read_bytes(), calls_path: calls.read_bytes()})
    base = commit_all(repo, "pin policies", home=home)
    source = 'import { seed } from "@fixture/owner"; seed({ onlyMissing: true });'
    write_files(repo, {"src/ui/a.ts": source, "src/ui/b.ts": source})
    head = commit_all(repo, "add calls", home=home)
    return [
        "review-scan", "--repo", str(repo), "--mode", "pr",
        "--base", base, "--expect-merge-base", base, "--head", head,
        "--policy", str(arch), "--policy-sha256", arch_pin,
        "--anchor-path", arch_path, "--anchor-sha256", arch_pin,
        "--anchor-blob", blob_id(repo, base, arch_path, home=home),
        "--mutation-policy", str(calls), "--mutation-policy-sha256", calls_pin,
        "--mutation-anchor-path", calls_path, "--mutation-anchor-sha256", calls_pin,
        "--mutation-anchor-blob", blob_id(repo, base, calls_path, home=home),
    ]


def scan(argv, *paths, repo_id="fixture"):
    out, err = io.StringIO(), io.StringIO()
    args = [*argv, "--repo-id", repo_id]
    for path in paths:
        args.extend(["--path", path])
    with redirect_stdout(out), redirect_stderr(err):
        code = main(args)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize(
    "rules",
    [
        pytest.param([atomic_rule(argument=1)], id="argument-equals-arity"),
        pytest.param([atomic_rule(value=1)], id="integer-instead-of-true"),
        pytest.param([atomic_rule(), atomic_rule(id="second-rule")], id="duplicate-callable"),
    ],
)
def test_invalid_atomic_rule(tmp_path, rules):
    assert scan(pinned_scan(tmp_path, *rules), "src/ui/a.ts") == (
        2, "", "factory review-scan refused (mutation-policy-invalid)\n"
    )


def scope(argv, *paths, repo_id="fixture"):
    code, out, err = scan(argv, *paths, repo_id=repo_id)
    assert (code, err) == (0, "")
    return json.loads(out)["lenses"]["runtime_write_authority"]["policy"]["scope_digest"]


def test_distinct_exports_allow_two_rules(tmp_path):
    argv = pinned_scan(tmp_path, atomic_rule(), atomic_rule(id="second-rule", export="plant"))
    path = "src/ui/a.ts"
    assert scope(argv, path) == digest_obj({"repo_id": "fixture", "paths": [path]})


def test_argument_zero_and_literal_true_bind_sorted_scope(tmp_path):
    argv = pinned_scan(tmp_path, atomic_rule())
    a, b = "src/ui/a.ts", "src/ui/b.ts"
    expected = digest_obj({"repo_id": "fixture", "paths": [a, b]})
    assert scope(argv, b, a) == expected
    assert scope(argv, a, b) == expected
    changed = scope(argv, b)
    assert changed == digest_obj({"repo_id": "fixture", "paths": [b]})
    assert changed != expected


def test_scope_digest_changes_with_repo_id_for_identical_paths(tmp_path):
    argv = pinned_scan(tmp_path, atomic_rule())
    paths = ["src/ui/a.ts", "src/ui/b.ts"]
    original = scope(argv, *paths, repo_id="fixture")
    changed = scope(argv, *paths, repo_id="alternate")
    assert original == digest_obj({"repo_id": "fixture", "paths": paths})
    assert changed == digest_obj({"repo_id": "alternate", "paths": paths})
    assert changed != original
