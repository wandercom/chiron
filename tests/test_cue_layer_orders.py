"""U-chiron-1507-1 regression against the shared-target example in ARCH-LAYER-SCAN.

A lexical rule hit survives even when its destination has no supported layer.
The two identical source blobs deliberately test path versus blob accounting.
"""

import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from factory_core.arch_layers import (
    compare_layers,
    compile_layer_policy,
    parse_layer_declaration,
    scan_layers,
)
from factory_core.arch_scan import scan

ROOT = Path(__file__).resolve().parents[1]
DECLARATION = b"""{
    "schema":"factory-layer-direction/1", "revision":"r1",
    "layers":[{"id":"outer","paths":["stage/"]},{"id":"inner","paths":["cues/"]}]
}"""
PIN = hashlib.sha256(DECLARATION).hexdigest()
SOURCES = ("cues/left.ts", "cues/right.ts")
RULE = "layer-direction:inner:outer"
BASE = ("ts", 1, 1)


def files(state):
    suffix, left, right = state
    line = f'import "../stage/bell.{suffix}";\n'.encode()
    return {
        f"stage/bell.{suffix}": b"export const bell = 1;\n",
        "cues/rest.ts": b"export const rest = 0;\n",
        SOURCES[0]: line * left,
        SOURCES[1]: line * right,
    }


def check_findings(scanner, inventory, target, counts, member_count):
    assert scanner["scope"] == {
        "status": "conclusive", "partial": [], "files_scanned": member_count,
    }
    spans = {}
    assert sorted(f["identity"]["source_path"] for f in scanner["findings"]) == sorted(SOURCES)
    for finding in scanner["findings"]:
        source = finding["identity"]["source_path"]
        assert finding["identity"] == {
            "source_path": source, "target": "path:" + target,
            "edge_kind": "import", "rule_id": RULE,
        }
        assert len(finding["occurrences"]) == counts[source]
        spans[source] = [item["span"] for item in finding["occurrences"]]
        assert sorted(span["line"] for span in spans[source]) == list(range(1, counts[source] + 1))
        for occurrence in finding["occurrences"]:
            assert occurrence["blob"] == inventory[source]
            assert occurrence["specifier"] == "../" + target
            assert occurrence["commit"] == scanner["commit"]
            assert occurrence["tree"] == scanner["tree"]
    return spans


def check_snapshot(snapshot, state, inventory):
    suffix, left, right = state
    unsupported = suffix == "js"
    target = f"stage/bell.{suffix}"
    members = sorted(path for path in inventory if path.endswith(".ts"))
    counts = dict(zip(SOURCES, (left, right), strict=True))
    coverage = snapshot["layer_coverage"]
    scanner = snapshot["scanner_snapshot"]
    assert coverage["declaration_sha256"] == PIN
    assert sorted(row["path"] for row in coverage["files"]) == members
    assert coverage["outside_typescript_files"] == int(unsupported)
    assert coverage["commit"] == scanner["commit"]
    assert coverage["tree"] == scanner["tree"]
    spans = check_findings(scanner, inventory, target, counts, len(members))

    partial = set(SOURCES) if unsupported else set()
    assert coverage["status"] == ("partial" if partial else "static-only")
    assert {gap["path"] for gap in coverage["partial"]} == partial
    assert coverage["file_counts"] == {
        "declared": len(members), "undeclared": 0, "partial": len(partial),
        "static_only": len(members) - len(partial),
    }
    check_edges(coverage, inventory, target, counts, spans, unsupported)


def check_edges(coverage, inventory, target, counts, spans, unsupported):
    total = sum(counts.values())
    status = "unknown_target_role" if unsupported else "outward_exact_rule_match"
    observed = Counter()
    for row in coverage["files"]:
        path = row["path"]
        assert row["blob"] == inventory[path]
        assert row["layer"] == ("outer" if path == target else "inner")
        assert row["status"] == ("partial" if unsupported and path in counts else "static-only")
        assert len(row["edges"]) == counts.get(path, 0)
        assert sorted(e["span"]["line"] for e in row["edges"]) == sorted(
            span["line"] for span in spans.get(path, [])
        )
        for edge in row["edges"]:
            assert edge["span"] in spans[path]
            assert edge["resolution"] == "exact-relative-tree-path"
            observed[edge["status"]] += 1
            assert edge["status"] == status
            assert edge["kind"] == "import"
            assert edge["target"] == "path:" + target
            assert edge["target_blob"] == inventory[target]
            assert edge["source_layer"] == "inner"
            assert edge["target_layer"] == (None if unsupported else "outer")
    assert observed == {status: total}
    assert Counter(coverage["edge_counts"]) == observed
    exact = 0 if unsupported else total
    assert coverage["edge_counts"]["outward_exact_rule_match"] == exact
    assert coverage["edge_counts"]["unknown_target_role"] == (total if unsupported else 0)


def check_report(report, state, inventories):
    check_snapshot(report["base"], BASE, inventories["base"])
    check_snapshot(report["head"], state, inventories["head"])
    check_review(report, state)


def check_review(report, state):
    suffix, left, right = state
    # A changed extension creates a new identity and leaves the old one in the diff.
    expected = {}
    for path, count in zip(SOURCES, (left, right), strict=True):
        if suffix == "js":
            expected[path, "path:stage/bell.ts"] = (1, 0)
        expected[path, "path:stage/bell." + suffix] = (int(suffix == "ts"), count)
    diffs = report["differential"]
    assert len(diffs) == len(report["layer_review"]) == len(expected)
    assert Counter(report["summary"]) == Counter(d["status"] for d in diffs)
    for diff in diffs:
        identity = diff["identity"]
        key = identity["source_path"], identity["target"]
        assert identity["rule_id"] == RULE and identity["edge_kind"] == "import"
        before, after = expected.pop(key)
        assert (diff["base_occurrences"], diff["head_occurrences"]) == (before, after)
        (review,) = [r for r in report["layer_review"] if r["identity"] == identity]
        assert review["status"] == diff["status"]
        if not after:
            assert diff["status"] == "resolved"
            assert review["classification"] != "new_exact_rule_match"
        elif suffix == "js":
            assert diff["status"] == "new"
            assert review["classification"] == "candidate_only"
        elif after == before:
            assert diff["status"] == "inherited"
            assert review["classification"] == "not_new"
        else:
            assert diff["status"] == "worsened"
            assert review["classification"] == "new_exact_rule_match"


def synthetic_report(state, policy, reverse):
    snapshots = {}
    inventories = {}
    for side, revision in (("base", BASE), ("head", state)):
        items = sorted(files(revision).items(), reverse=reverse)
        entries = {p: (hashlib.sha1(data).hexdigest(), len(data)) for p, data in items}
        blobs = {entries[p][0]: data for p, data in items if p.endswith(".ts")}
        inventories[side] = {p: entry[0] for p, entry in entries.items()}
        tree = hashlib.sha1(json.dumps(inventories[side], sort_keys=True).encode()).hexdigest()
        commit = hashlib.sha1((side + tree).encode()).hexdigest()
        snapshots[side] = scan_layers(commit, tree, entries, iter(blobs.items()), policy)
        # Agreement with the standalone public scanner catches changes to spans and scope.
        assert snapshots[side]["scanner_snapshot"] == scan(
            commit, tree, entries, iter(blobs.items()), policy["policy"]
        )
    result = compare_layers(snapshots["base"], snapshots["head"], inventories, policy)
    return json.loads(json.dumps(result)), inventories


@pytest.mark.parametrize("seed", range(10))
def test_shared_target_orders(seed):
    """Reject stale roles, collapsed duplicate imports and order-dependent reviews."""
    rng = random.Random(seed)
    actions = ["read", "switch", "read", "reopen", "switch"]
    actions += rng.choices(["switch", "left", "right", "reverse", "read", "reopen"], k=45)
    state = BASE
    reverse = False
    policy = compile_layer_policy(parse_layer_declaration(DECLARATION, PIN))
    seen = {}
    failures = []
    for step, action in enumerate(actions):
        suffix, left, right = state
        if action == "switch":
            suffix = "js" if suffix == "ts" else "ts"
        elif action == "left":
            left = left % 3 + 1
        elif action == "right":
            right = right % 3 + 1
        elif action == "reverse":
            reverse = not reverse
        elif action == "reopen":
            policy = compile_layer_policy(parse_layer_declaration(DECLARATION, PIN))
        state = suffix, left, right
        report, inventories = synthetic_report(state, policy, reverse)
        assert report == seen.setdefault(state, report), (step, action, state)
        try:
            check_report(report, state, inventories)
        except AssertionError as error:
            # Exercise the full history even on the broken base, retaining the first witness.
            failures.append((step, action, state, str(error)))
    assert not failures, (len(failures), failures[0])


def history(root):
    repo = root / "repo"
    repo.mkdir()
    (root / "layers.json").write_bytes(DECLARATION)
    env = {
        "PATH": os.environ["PATH"], "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "fixture", "GIT_COMMITTER_NAME": "fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
    }

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True,
            timeout=5,
        ).stdout.strip()

    git("init", "-q")
    commits = []
    inventories = []
    trees = []
    for state in (BASE, BASE, ("js", 1, 1)):
        if state[0] == "js":
            (repo / "stage/bell.ts").unlink()
        for path, data in files(state).items():
            (repo / path).parent.mkdir(exist_ok=True)
            (repo / path).write_bytes(data)
        git("add", "-A")
        git("commit", "--allow-empty", "-qm", "fixture")
        commits.append(git("rev-parse", "HEAD"))
        trees.append(git("rev-parse", "HEAD^{tree}"))
        listing = git("ls-tree", "-r", "HEAD").splitlines()
        inventories.append({
            line.split("\t")[1]: line.split()[2] for line in listing
        })
    return commits, inventories, trees


def disk(root):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def command(root, base, head, pin):
    before = disk(root)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "factory_runtime.cli", "arch-layer-scan",
         "--repo", str(root / "repo"), "--base", base, "--head", head,
         "--declaration", str(root / "layers.json"), "--declaration-sha256", pin],
        cwd=root, env={"PATH": os.environ["PATH"], "HOME": str(root), "PYTHONPATH": str(ROOT)},
        capture_output=True, text=True, timeout=10,
    )
    assert disk(root) == before
    return result


@pytest.mark.parametrize("index,state", [(1, BASE), (2, ("js", 1, 1))])
def test_repeated_and_reopened_cli(tmp_path, index, state):
    """Reject lost scanner evidence, false exact matches and checkout-dependent results."""
    original = tmp_path / "original"
    original.mkdir()
    commits, inventories, trees = history(original)
    fresh = shutil.copytree(original, tmp_path / "fresh")
    reports = []
    for root in (original, original, fresh):
        result = command(root, commits[0], commits[index], PIN)
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        reports.append(report)
    assert reports[0] == reports[1] == reports[2]
    policy = compile_layer_policy(parse_layer_declaration(DECLARATION, PIN))
    for side, revision, position in (("base", BASE, 0), ("head", state, index)):
        inventory = inventories[position]
        data = files(revision)
        entries = {path: (blob, len(data[path])) for path, blob in inventory.items()}
        blobs = {inventory[path]: body for path, body in data.items() if path.endswith(".ts")}
        assert reports[0][side]["scanner_snapshot"] == scan(
            commits[position], trees[position], entries, iter(blobs.items()), policy["policy"]
        )
    check_report(reports[0], state, {"base": inventories[0], "head": inventories[index]})


def test_unsupported_review_preserves_new_scanner_findings():
    """A new scanner identity must remain a candidate even if coverage also regresses."""
    policy = compile_layer_policy(parse_layer_declaration(DECLARATION, PIN))
    state = ("js", 1, 1)
    report, _ = synthetic_report(state, policy, False)
    check_review(report, state)


def test_wrong_pin_refuses_without_report(tmp_path):
    """A mismatched declaration must never yield a success or a partial JSON report."""
    commits, _, _ = history(tmp_path)
    result = command(tmp_path, commits[0], commits[2], "0" * 64)
    assert result.returncode == 2
    assert result.stdout == ""
    assert any(word in result.stderr.lower() for word in ("pin", "sha256", "digest"))
