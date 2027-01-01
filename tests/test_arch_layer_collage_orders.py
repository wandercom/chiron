"""U-chiron-3427-1 regression for caller-owned architecture reports.

Our declaration puts paper outside cut (ARCH-LAYER-SCAN, lines 23–43).
Each literal import is an occurrence (ARCH-SCAN, lines 47–56). An empty
base makes each distinct source/target pair a new relationship.
The same pinned inputs must repeat exactly (test_independent_arch_layer_cli,
lines 148–150). Save evidence before the next call can change it.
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
from typing import NamedTuple

import pytest

from factory_runtime import arch_layers, arch_scan
from tests.arch_scan_support import (
    REPO_ROOT,
    assert_summary_counts,
    blob_id,
    checkout,
    commit_all,
    default_policy_obj,
    identity,
    init_repo,
    parse_report,
    specifier_span,
    tree_id,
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


class RetainedScan(NamedTuple):
    args: Namespace
    report: dict
    saved: dict


def retain_scan(command, args, files, targets):
    report = REPORTS[command](args)
    assert_scan(report, command, args, files, targets)
    return RetainedScan(args, report, deepcopy(report))


def assert_unchanged(report, saved):
    # Show lost relationships separately from stale digests. Recomputing the
    # digest over changed settings must not make the evidence look intact.
    assert report["summary"] == saved["summary"]
    assert_config(report["scanner"])
    assert report == saved


def assert_rescan(command, original, retained=()):
    assert_unchanged(REPORTS[command](original.args), original.saved)
    for scan in retained:
        assert_unchanged(scan.report, scan.saved)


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
    assert_relationships(report, command, args, files, targets)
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
        assert row["status"] == rows[path]["status"]
        assert row["classification"] == "new_exact_rule_match"


def assert_relationships(report, command, args, files, targets):
    head = snapshot(report, command, "head")
    assert head["tree"] == tree_id(args.repo, args.head, home=args.repo.parent)
    assert report["summary"]["new"] == len(targets)
    assert_summary_counts(report)
    rows = by_source(report["differential"])
    findings = by_source(head["findings"])
    assert rows.keys() == findings.keys() == targets.keys()
    for source, (target, count) in targets.items():
        row, finding = rows[source], findings[source]
        expected = identity(
            source_path=source, target="path:" + target, edge_kind="import", rule_id=RULES[command],
        )
        assert row["identity"] == finding["identity"] == expected
        assert row["status"] == "new"
        assert row["base_occurrences"] == 0
        assert row["head_occurrences"] == len(finding["occurrences"]) == count
        spec = "../" + target
        blob = blob_id(args.repo, args.head, source, home=args.repo.parent)
        for index, occurrence in enumerate(finding["occurrences"]):
            assert occurrence["commit"] == args.head
            assert occurrence["tree"] == head["tree"]
            assert occurrence["blob"] == blob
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
    original = retain_scan(command, args, PAIR, PAIR_TARGETS)
    with display_in_mib(original.report):
        assert_rescan(command, original)


@pytest.mark.parametrize("detached", [False, True], ids=["returned", "detached-copy"])
def test_retained_evidence_survives_display_edits(minimum, command, detached):
    """Catch stale digests immediately, even if the next call resets the limit."""
    retained = {
        name: retain_scan(name, pinned_args(name, *minimum), PAIR, PAIR_TARGETS)
        for name in REPORTS
    }
    original = retained[command]
    local = REPORTS[command](original.args)
    assert_unchanged(local, original.saved)
    with display_in_mib(deepcopy(local) if detached else local):
        for scan in retained.values():
            assert_unchanged(scan.report, scan.saved)
        if detached:
            assert_unchanged(local, original.saved)
        other = STANDALONE if command == LAYER else LAYER
        for name in (other, command):
            assert_rescan(name, retained[name], retained.values())


def collage(rng):
    first, second = rng.sample([LEFT, RIGHT], 2)
    targets = {first: (FOIL, 1), second: (CARD, 2)}
    files = {FOIL: b"export const foil = 1;", CARD: b"export const card = 2;"}
    for source, (target, count) in targets.items():
        indent = b" " * rng.randrange(8)
        files[source] = (indent + f'import "../{target}";\n'.encode()) * count
    return files, targets


def stage_collage(command, batch, files, targets, rng):
    """Retain each smaller scan so a later display edit cannot rewrite its history."""
    repo = batch.repo
    checkout(repo, batch.base, home=repo.parent)
    present, earlier = {}, []
    # Interleave the pairs, adding each target before its importer. This
    # keeps even the intermediate trees fully resolvable under both policies.
    for source in rng.sample(list(targets) * 2, len(files)):
        target, _ = targets[source]
        path = source if target in present else target
        present[path] = files[path]
        staged = copy(batch)
        staged.head = commit(repo, {path: files[path]})
        if len(present) < len(files):
            expected = {src: pair for src, pair in targets.items() if src in present}
            earlier.append(retain_scan(command, staged, present, expected))
    return staged, earlier


def assert_same_collage(command, initial, alternate):
    # The commits differ, so occurrence provenance can differ between
    # histories. Both histories end in the same tree and relationships.
    tree = snapshot(initial, command, "head")["tree"]
    assert snapshot(alternate, command, "head")["tree"] == tree
    assert initial["scanner"] == alternate["scanner"]
    assert by_source(initial["differential"]) == by_source(alternate["differential"])


@pytest.mark.parametrize("seed", range(10))
def test_staged_and_batch_collage_orders(empty_repo, command, seed):
    """Losing a file, swapping the two counts or merging repeated imports must fail."""
    rng = random.Random(seed)
    files, targets = collage(rng)
    repo, base = empty_repo
    batch = pinned_args(command, repo, base, commit(repo, files))
    staged, earlier = stage_collage(command, batch, files, targets, rng)

    first, second = [
        retain_scan(command, args, files, targets) for args in rng.sample([staged, batch], 2)
    ]
    assert_same_collage(command, first.saved, second.saved)
    for scan in (first, second):
        with display_in_mib(deepcopy(scan.report)):
            assert_rescan(command, scan, [first, second, *earlier])

    for local, other in ((first, second), (second, first)):
        with display_in_mib(local.report):
            assert_rescan(command, local, [other, *earlier])


def test_display_edit_preserves_the_file_limit(empty_repo, command):
    """Shrinking or disabling the 1 MiB limit (REVIEW-SCAN, 461–465) changes the split."""
    repo, base = empty_repo
    at_limit = (PAIR[LEFT] + b"//").ljust(MIB, b".")
    files = {FOIL: b"", LEFT: at_limit, RIGHT: at_limit + b"."}
    args = pinned_args(command, repo, base, commit(repo, files))
    produce = REPORTS[command]
    original = produce(args)
    assert_file_limit(original, command, args, files)
    saved = deepcopy(original)
    with display_in_mib(original):
        again = produce(args)
        assert_file_limit(again, command, args, files)
        assert_unchanged(again, saved)


def assert_file_limit(report, command, args, files):
    head = snapshot(report, command, "head")
    scope = head["scope"]
    assert scope["status"] == "partial"
    assert scope["files_scanned"] == 2
    assert [(p["path"], p["reason"]) for p in scope["partial"]] == [(RIGHT, "too-large")]
    assert_relationships(report, command, args, files, PAIR_TARGETS)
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
