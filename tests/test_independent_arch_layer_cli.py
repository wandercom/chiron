"""Source-free command-boundary tests against disposable local Git objects."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.arch_scan_support import (
    REPO_ROOT,
    blob_id,
    checkout,
    commit_all,
    create_branch,
    git_text,
    init_repo,
    parse_report,
    scanner_env,
    tree_id,
    write_files,
)
from tests.test_independent_arch_layers import (
    INNER,
    JOB,
    OUTER,
    PORT,
    PORT_EDGE,
    TYPE,
    declaration,
    pin,
    raw,
)


def cli(repo, home, base, head, decl, sha, extra=(), *, override=None):
    arguments = [
        "--repo", str(repo), "--base", base, "--head", head,
        "--declaration", str(decl), "--declaration-sha256", sha,
    ]
    if override:
        old, new = override
        arguments[arguments.index(old)] = new
    return subprocess.run(
        [sys.executable, "-m", "factory_runtime.cli", "arch-layer-scan", *arguments, *extra],
        cwd=REPO_ROOT,
        env=scanner_env(home),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def refusal(result):
    assert result.returncode == 2, (result.returncode, result.stderr)
    assert result.stdout == ""
    assert result.stderr.strip()


def declaration_file(path: Path, value=None):
    body = raw(declaration() if value is None else value)
    path.write_bytes(body)
    return path, pin(body)


@pytest.fixture
def history(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    marker = tmp_path / "MARKER_SHOULD_NOT_EXIST"
    files = {
        OUTER: "export type Row = string;\n",
        PORT: "export interface Gateway { read(): string }\n",
        INNER: "export const add = 1;\n",
        JOB: PORT_EDGE.decode(),
        "danger.sh": f"#!/bin/sh\ntouch '{marker}'\n",
    }
    write_files(repo, files)
    (repo / "danger.sh").chmod(0o700)
    start = commit_all(repo, "common base", home=home)
    create_branch(repo, "other", start, home=home)
    write_files(repo, {"docs/other.md": "independent branch modification\n"})
    other = commit_all(repo, "other branch", home=home)
    checkout(repo, start, home=home)
    create_branch(repo, "feature", start, home=home)
    write_files(repo, {JOB: (TYPE + PORT_EDGE).decode()})
    head = commit_all(repo, "new outward type-only", home=home)
    decl, sha = declaration_file(tmp_path / "external.json")
    return repo, home, start, other, head, decl, sha, marker


def unchanged_snapshot(repo, home):
    paths = [
        p for p in repo.rglob("*") if p.is_file()
        and ".git" not in p.relative_to(repo).parts and not p.is_symlink()
    ]
    return {
        "status": git_text(repo, ["status", "--porcelain=v1", "-uall"], home=home),
        "head": git_text(repo, ["rev-parse", "HEAD"], home=home),
        "bytes": {
            str(p.relative_to(repo)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mode)
            for p in paths
        },
    }


def test_actual_cli_exact_git_merge_base_type_only_port_and_no_target_execution(history):
    repo, home, common, other, head, decl, sha, marker = history
    # Deliberately poison the worktree. Report must use immutable Git objects,
    # not the checked-out file, and must preserve our local uncommitted bytes.
    (repo / JOB).write_text("uncommitted worktree content; should not enter scanner")
    before = unchanged_snapshot(repo, home)
    result = cli(repo, home, other, head, decl, sha)
    report = parse_report(result)
    assert report["schema"] == "factory-arch-layer-scan/1"
    assert report["mode"] == "code-differential"
    assert report["requested"] == {"base": other, "head": head}
    assert report["scanner"]["name"] == "arch-layer-scan"
    assert report["scanner"]["version"] == "1"
    assert report["base"]["scanner_snapshot"]["commit"] == common
    assert report["base"]["scanner_snapshot"]["tree"] == tree_id(repo, common, home=home)
    assert report["head"]["scanner_snapshot"]["commit"] == head
    assert report["head"]["scanner_snapshot"]["tree"] == tree_id(repo, head, home=home)
    assert report["head"]["layer_coverage"]["declaration_sha256"] == sha
    assert len(report["differential"]) == 1
    finding = report["differential"][0]
    assert finding["identity"] == {
        "rule_id": "layer-direction:logic:shell", "source_path": JOB,
        "target": "path:" + OUTER, "edge_kind": "import",
    }
    assert finding["status"] == "new"
    assert report["layer_review"][0]["classification"] == "new_exact_rule_match"
    head_file = next(f for f in report["head"]["layer_coverage"]["files"] if f["path"] == JOB)
    assert head_file["blob"] == blob_id(repo, head, JOB, home=home)
    edges = {e["target"]: e for e in head_file["edges"]}
    assert edges["path:" + OUTER]["target_blob"] == blob_id(repo, head, OUTER, home=home)
    assert edges["path:" + PORT]["status"] == "inward_or_same_observed"
    assert edges["path:" + PORT]["rule_id"] is None
    assert not marker.exists()
    assert unchanged_snapshot(repo, home) == before
    # Canonically deterministic for the exact same invocation.
    another = cli(repo, home, other, head, decl, sha)
    assert another.returncode == 0 and another.stdout == result.stdout


def test_policy_only_requires_same_exact_commit_and_distinct_pins(history):
    repo, home, common, _, head, decl, sha, _ = history
    revised = copy.deepcopy(declaration("revision-2"))
    revised["layers"][0], revised["layers"][1] = revised["layers"][1], revised["layers"][0]
    changed, changed_sha = declaration_file(decl.parent / "revised.json", revised)
    extra = ("--base-declaration", str(decl), "--base-declaration-sha256", sha)
    result = cli(repo, home, head, head, changed, changed_sha, extra)
    report = parse_report(result)
    assert report["mode"] == "policy-only"
    assert report["base"]["scanner_snapshot"]["commit"] == head
    assert report["head"]["scanner_snapshot"]["commit"] == head
    assert report["base"]["layer_coverage"]["declaration_sha256"] == sha
    assert report["head"]["layer_coverage"]["declaration_sha256"] == changed_sha
    assert {r["status"] for r in report["differential"]} == {"policy_retired"}
    assert {r["classification"] for r in report["layer_review"]} == {"policy_change_only"}
    refusal(cli(repo, home, common, head, changed, changed_sha, extra))
    refusal(cli(repo, home, head, head, decl, sha, extra))
    refusal(cli(repo, home, head, head, decl, sha))


@pytest.mark.parametrize("variant", [
    "bad-pin", "upper-pin", "duplicate-pin", "duplicate-path", "abbrev-pin",
    "abbrev-path", "abbrev-commit", "unknown-commit", "missing-base-pin", "missing-base-path",
    "duplicate-base-pin", "duplicate-json", "non-regular-directory", "inside", "symlink-inside",
    "oversized",
])
def test_cli_strict_typed_refusal_stdout_empty(history, variant):
    repo, home, common, _, head, decl, sha, marker = history
    before = unchanged_snapshot(repo, home)
    extra = ()
    override = None
    base = common
    if variant == "bad-pin":
        sha = "f" * 64
    elif variant == "upper-pin":
        sha = sha.upper()
    elif variant == "duplicate-pin":
        extra = ("--declaration-sha256", sha)
    elif variant == "duplicate-path":
        extra = ("--declaration", str(decl))
    elif variant == "abbrev-pin":
        override = ("--declaration-sha256", "--declaration-sha")
    elif variant == "abbrev-path":
        override = ("--declaration", "--declar")
    elif variant == "abbrev-commit":
        base = common[:12]
    elif variant == "unknown-commit":
        base = "f" * 40
    elif variant == "missing-base-pin":
        extra = ("--base-declaration", str(decl))
    elif variant == "missing-base-path":
        extra = ("--base-declaration-sha256", sha)
    elif variant == "duplicate-base-pin":
        extra = (
            "--base-declaration", str(decl), "--base-declaration-sha256", sha,
            "--base-declaration-sha256", sha,
        )
    elif variant == "duplicate-json":
        data = raw(declaration()).replace(
            b'"revision":"fixture-1"', b'"revision":"x","revision":"y"'
        )
        decl.write_bytes(data)
        sha = pin(data)
    elif variant == "non-regular-directory":
        decl = decl.parent / "directory"
        decl.mkdir()
    elif variant in ("inside", "symlink-inside"):
        inside = repo / "inside.json"
        inside.write_bytes(raw(declaration()))
        sha = pin(inside.read_bytes())
        if variant == "inside":
            decl = inside
        else:
            decl = decl.parent / "link.json"
            decl.symlink_to(inside)
        # The fixture itself wrote this untracked file; report must not change it.
        before = unchanged_snapshot(repo, home)
    elif variant == "oversized":
        data = raw(declaration()) + b" " * 65536
        assert len(data) > 65536 and json.loads(data)["schema"] == "factory-layer-direction/1"
        decl.write_bytes(data)
        sha = pin(data)
    refusal(cli(repo, home, base, head, decl, sha, extra, override=override))
    assert not marker.exists()
    assert unchanged_snapshot(repo, home) == before


def test_fifo_never_read_or_blocked(history):
    repo, home, common, _, head, decl, sha, _ = history
    fifo = decl.parent / "named-pipe"
    os.mkfifo(fifo, 0o600)
    refusal(cli(repo, home, common, head, fifo, sha))
