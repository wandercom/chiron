"""U-chiron-3427-1 regression for caller-owned architecture reports.

Our declaration puts paper outside cut (ARCH-LAYER-SCAN, lines 23–43).
Each literal import is an occurrence (ARCH-SCAN, lines 47–56). An empty
base makes each distinct source/target pair a new relationship.
"""

import json
import os
import random
import subprocess
import sys
from argparse import Namespace
from contextlib import contextmanager
from copy import copy, deepcopy
from hashlib import sha256

import pytest

from factory_runtime import arch_layers, arch_scan
from tests.arch_scan_support import (
    REPO_ROOT,
    assert_summary_counts,
    checkout,
    commit_all,
    default_policy_obj,
    identity,
    init_repo,
    parse_report,
    specifier_span,
    write_files,
    write_policy,
)

MIB = 1_048_576
LAYER = "arch-layer-scan"
STANDALONE = "arch-scan"
REPORTS = {LAYER: arch_layers.report, STANDALONE: arch_scan.report}
RULES = {LAYER: "layer-direction:cut:paper", STANDALONE: "cut-paper"}
pytestmark = pytest.mark.parametrize("command", list(REPORTS))

FOIL, CARD = "paper/foil.ts", "paper/card.ts"
LEFT, RIGHT = "cut/left.ts", "cut/right.ts"
PAIR = {FOIL: b"", LEFT: b'import "../paper/foil.ts";'}
PAIR_TARGETS = {LEFT: (FOIL, 1)}


@pytest.fixture
def empty_repo(tmp_path):
    repo = tmp_path / "store"
    init_repo(repo, home=tmp_path)
    return repo, commit_all(repo, "empty", home=tmp_path)


@pytest.fixture
def minimum(empty_repo):
    repo, base = empty_repo
    return repo, base, commit(repo, PAIR)


def commit(repo, files):
    write_files(repo, files)
    return commit_all(repo, "add paper or cuts", home=repo.parent)


def pinned_args(command, repo, base, head):
    if command == LAYER:
        declaration = {
            "schema": "factory-layer-direction/1",
            "revision": "r1",
            "layers": [{"id": name, "paths": [name + "/"]} for name in ("paper", "cut")],
        }
        path, pin = write_policy(repo.parent / "layers.json", declaration)
        return Namespace(
            repo=repo, base=base, head=head, declaration=path, declaration_sha256=pin,
            base_declaration=None, base_declaration_sha256=None,
        )
    rule = {
        "id": RULES[STANDALONE], "kind": "forbidden-dependency", "from": ["cut/"], "to": ["paper/"],
    }
    path, pin = write_policy(repo.parent / "policy.json", default_policy_obj(rules=[rule]))
    return Namespace(
        repo=repo, base=base, head=head, policy=path, policy_sha256=pin,
        base_policy=None, base_policy_sha256=None,
    )


def assert_config(scanner):
    # REVIEW-SCAN uses sorted compact JSON for digests. Recompute from the
    # report we still hold, since the original digest alone can stay unchanged.
    config = scanner["config"]
    encoded = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
    assert scanner["config_sha256"] == sha256(encoded).hexdigest()
    assert config["max_file_bytes"] == MIB


def by_source(rows):
    # Each source imports one target. A duplicate row must not disappear on indexing.
    indexed = {row["identity"]["source_path"]: row for row in rows}
    assert len(indexed) == len(rows)
    return indexed


def snapshot(report, command, side):
    if command == LAYER:
        return report[side]["scanner_snapshot"]
    return report["snapshots"][side]


def assert_scan(report, command, args, files, targets):
    assert report["schema"] == f"factory-{command}/1"
    assert report["mode"] == "code-differential"
    assert report["requested"] == {"base": args.base, "head": args.head}
    assert report["scanner"]["name"] == command
    assert report["scanner"]["version"] == "1"
    base = snapshot(report, command, "base")
    assert base["commit"] == args.base
    assert base["scope"] == {"files_scanned": 0, "partial": [], "status": "conclusive"}
    assert base["findings"] == []
    head = snapshot(report, command, "head")
    assert head["commit"] == args.head
    assert head["scope"] == {"files_scanned": len(files), "partial": [], "status": "conclusive"}
    assert_relationships(report, head, RULES[command], files, targets)
    if command == LAYER:
        assert_layers(report, args.declaration_sha256, files, targets)
    else:
        assert head["policy"]["sha256"] == args.policy_sha256
    assert_config(report["scanner"])


def assert_layers(report, pin, files, targets):
    coverage = report["head"]["layer_coverage"]
    assert coverage["declaration_sha256"] == pin
    assert coverage["status"] == "static-only"
    assert coverage["partial"] == []
    assert coverage["file_counts"] == {
        "declared": len(files), "static_only": len(files), "undeclared": 0, "partial": 0,
    }
    assert sorted(row["path"] for row in coverage["files"]) == sorted(files)
    assert all(row["status"] == "static-only" for row in coverage["files"])
    assert coverage["edge_counts"]["outward_exact_rule_match"] == sum(
        count for _, count in targets.values()
    )
    review = by_source(report["layer_review"])
    rows = by_source(report["differential"])
    assert review.keys() == rows.keys()
    for path, row in review.items():
        assert row["identity"] == rows[path]["identity"]
        assert row["classification"] == "new_exact_rule_match"


def assert_relationships(report, head, rule, files, targets):
    assert report["summary"]["new"] == len(targets)
    assert_summary_counts(report)
    rows = by_source(report["differential"])
    findings = by_source(head["findings"])
    assert rows.keys() == findings.keys() == targets.keys()
    for source, (target, count) in targets.items():
        row, finding = rows[source], findings[source]
        expected = identity(
            source_path=source, target="path:" + target, edge_kind="import", rule_id=rule,
        )
        assert row["identity"] == finding["identity"] == expected
        assert row["status"] == "new"
        assert row["base_occurrences"] == 0
        assert row["head_occurrences"] == len(finding["occurrences"]) == count
        spec = "../" + target
        for index, occurrence in enumerate(finding["occurrences"]):
            assert occurrence["commit"] == head["commit"]
            assert occurrence["specifier"] == spec
            assert occurrence["span"] == specifier_span(files[source], spec, occurrence=index)


@contextmanager
def display_in_mib(report):
    config = report["scanner"]["config"]
    old = config["max_file_bytes"]
    try:
        report["scanner"]["config"]["max_file_bytes"] //= MIB
        assert report["scanner"]["config"]["max_file_bytes"] == 1
        yield
        assert report["scanner"]["config"]["max_file_bytes"] == 1
    finally:
        # A failing scanner may share this value with the next pytest case.
        config["max_file_bytes"] = old


def test_minimum_rescan_keeps_the_import(minimum, command):
    """A one-byte limit would silently drop the only import from this pinned head."""
    args = pinned_args(command, *minimum)
    original = REPORTS[command](args)
    assert_scan(original, command, args, PAIR, PAIR_TARGETS)
    scanner = deepcopy(original["scanner"])
    with display_in_mib(original):
        again = REPORTS[command](args)
        assert_scan(again, command, args, PAIR, PAIR_TARGETS)
        assert again["scanner"] == scanner


@pytest.mark.parametrize("detached", [False, True], ids=["returned", "detached-copy"])
def test_retained_evidence_survives_display_edits(minimum, command, detached):
    """Catch stale digests immediately, even if the next call resets the limit."""
    args = {name: pinned_args(name, *minimum) for name in REPORTS}
    retained = {name: produce(args[name]) for name, produce in REPORTS.items()}
    saved = {name: deepcopy(report["scanner"]) for name, report in retained.items()}
    local = REPORTS[command](args[command])
    assert_scan(local, command, args[command], PAIR, PAIR_TARGETS)
    with display_in_mib(deepcopy(local) if detached else local):
        for name, report in retained.items():
            assert_config(report["scanner"])
            assert report["scanner"] == saved[name]
        if detached:
            assert local["scanner"] == saved[command]
        other = STANDALONE if command == LAYER else LAYER
        for name in (other, command):
            again = REPORTS[name](args[name])
            assert_scan(again, name, args[name], PAIR, PAIR_TARGETS)
            assert again["scanner"] == saved[name]
        for name, report in retained.items():
            assert_scan(report, name, args[name], PAIR, PAIR_TARGETS)
            assert report["scanner"] == saved[name]


def collage(rng):
    first, second = rng.sample([LEFT, RIGHT], 2)
    targets = {first: (FOIL, 1), second: (CARD, 2)}
    files = {FOIL: b"export const foil = 1;", CARD: b"export const card = 2;"}
    for source, (target, count) in targets.items():
        files[source] = f'import "../{target}";\n'.encode() * count
    return files, targets


@pytest.mark.parametrize("seed", range(10))
def test_staged_and_batch_collage_orders(empty_repo, command, seed):
    """Losing a file, swapping the two counts or merging repeated imports must fail."""
    rng = random.Random(seed)
    files, targets = collage(rng)
    repo, base = empty_repo
    batch = pinned_args(command, repo, base, commit(repo, files))
    # Different histories must give the same evidence for the same final tree.
    checkout(repo, base, home=repo.parent)
    staged = copy(batch)
    for path in rng.sample(list(files), len(files)):
        staged.head = commit(repo, {path: files[path]})

    produce = REPORTS[command]
    first, second = rng.sample([staged, batch], 2)
    initial = produce(first)
    assert_scan(initial, command, first, files, targets)
    tree = snapshot(initial, command, "head")["tree"]
    scanner = deepcopy(initial["scanner"])
    with display_in_mib(deepcopy(initial)):
        alternate = produce(second)
        assert_scan(alternate, command, second, files, targets)
        assert alternate["scanner"] == initial["scanner"] == scanner
        assert by_source(alternate["differential"]) == by_source(initial["differential"])
        assert snapshot(alternate, command, "head")["tree"] == tree

    for args, local, other, retained in (
        (first, initial, second, alternate),
        (second, alternate, first, initial),
    ):
        with display_in_mib(local):
            again = produce(args)
            assert_scan(again, command, args, files, targets)
            assert_scan(retained, command, other, files, targets)
            assert snapshot(again, command, "head")["tree"] == tree
            assert again["scanner"] == retained["scanner"] == scanner


def test_display_edit_preserves_the_file_limit(empty_repo, command):
    """Shrinking or disabling the 1 MiB limit (REVIEW-SCAN, 461–465) changes the split."""
    repo, base = empty_repo
    at_limit = (PAIR[LEFT] + b"//").ljust(MIB, b".")
    files = {FOIL: b"", LEFT: at_limit, RIGHT: at_limit + b"."}
    args = pinned_args(command, repo, base, commit(repo, files))
    produce = REPORTS[command]
    original = produce(args)
    assert_file_limit(original, command, files)
    with display_in_mib(original):
        assert_file_limit(produce(args), command, files)


def assert_file_limit(report, command, files):
    head = snapshot(report, command, "head")
    scope = head["scope"]
    assert scope["status"] == "partial"
    assert scope["files_scanned"] == 2
    assert [(p["path"], p["reason"]) for p in scope["partial"]] == [(RIGHT, "too-large")]
    assert_relationships(report, head, RULES[command], files, PAIR_TARGETS)
    assert_config(report["scanner"])


def disk_contents(root):
    return {
        path.relative_to(root): (path.stat().st_mode, path.read_bytes() if path.is_file() else None)
        for path in root.rglob("*")
    }


def test_cli_keeps_pins_and_checkout_read_only(minimum, command):
    """A bad pin must refuse without JSON. Neither call may overwrite local edits."""
    args = pinned_args(command, *minimum)
    repo = args.repo
    write_files(repo, {LEFT: b"// uncommitted cut\n"})
    if command == LAYER:
        option, path, pin = "--declaration", args.declaration, args.declaration_sha256
    else:
        option, path, pin = "--policy", args.policy, args.policy_sha256
    before = disk_contents(repo.parent)

    def run(digest):
        result = subprocess.run(
            [
                sys.executable, "-B", "-s", "-P", "-m", "factory_runtime.cli", command,
                "--repo", str(repo), "--base", args.base, "--head", args.head,
                option, str(path), option + "-sha256", digest,
            ],
            cwd=repo.parent,
            env={
                "PATH": os.environ["PATH"], "HOME": str(repo.parent), "PYTHONPATH": str(REPO_ROOT),
            },
            capture_output=True, text=True, timeout=10, check=False,
        )
        assert disk_contents(repo.parent) == before
        return result

    assert_scan(parse_report(run(pin)), command, args, PAIR, PAIR_TARGETS)
    refused = run("0" * 64)
    assert refused.returncode == 2, refused.stderr
    assert refused.stdout == ""
    assert refused.stderr.strip()
