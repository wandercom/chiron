"""U-chiron-3540-1 regression. A caller trimming a report must not edit other evidence.

REFACTOR-CANDIDATE defines the certified closure and witnesses. REVIEW-SCAN
requires reproducible evidence for the same inputs, including native digests.
"""

import json
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha1
from random import Random

import pytest

from factory_core.manifest import digest_obj
from factory_core.refactor_policy import projection
from factory_runtime import review_lenses
from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.refactor_scan import advisory, architecture, receipt
from factory_runtime.review_objects import Catalog
from factory_runtime.review_policy import Authority
from factory_runtime.review_scope import ReviewScope

ROOT = "tray.ts"
EMPTY = b"export {};\n"
ARCH_FILE_LIMIT = 1024 * 1024  # REVIEW-SCAN, Rechecking the evidence.
MODULES = (ROOT, "stem.ts", "bud.ts", "leaf.ts")
IMPORTS = (
    (ROOT, "stem.ts"), (ROOT, "bud.ts"),
    ("stem.ts", "leaf.ts"), ("bud.ts", "leaf.ts"),
)


def git_id(kind, data):
    return sha1(f"{kind} {len(data)}\0".encode() + data).hexdigest()


def snapshot(files):
    blobs = {path: git_id("blob", data) for path, data in files.items()}
    tree = git_id("tree", b"".join(
        b"100644 " + path.encode() + b"\0" + bytes.fromhex(oid)
        for path, oid in sorted(blobs.items())
    ))
    return ObjectSnapshot(
        commit=git_id("commit", f"tree {tree}\n\nfixture\n".encode()),
        tree=tree, modes=dict.fromkeys(files, "100644"), objects=blobs,
        contents={blobs[path]: data for path, data in files.items()},
    )


def owner_policy(base):
    paths = sorted(base.objects)
    return {
        "schema": "factory-owner-refactor/1", "revision": "r1", "repo": "garden",
        "effective_merge_base": base.commit,
        "owners": [{"prefix": path, "owner": "herbs"} for path in paths],
        "refactors": [],
        "architecture": {"schema": "factory-arch-policy/1", "revision": "r1", "rules": []},
        "reachability": {
            "disposition": "report-only", "paths": paths, "entrypoints": [ROOT],
            "resolver": "literal-relative-accepted-arch-lexer",
            "public_external_entrypoints": "none",
        },
    }


def scan(before, after):
    base = snapshot(before)
    return architecture(base.commit, base, snapshot(after), owner_policy(base))


def tray_report():
    return scan({ROOT: EMPTY}, {ROOT: EMPTY})


def review_inputs():
    def catalog():
        item = snapshot({ROOT: EMPTY})
        return Catalog(
            item.commit, item.tree, trees={"": item.tree},
            modes=item.modes, objects=item.objects, contents=item.contents,
        )

    base = catalog()
    policy = owner_policy(base)
    scope = ReviewScope.read((ROOT,), base, catalog())
    return base.commit, scope, Authority(policy, projection(policy), {})


@contextmanager
def trimmed(report):
    """Restore the caller's edit even on a failing build that shares this dictionary."""
    config = report["architecture"]["scanner"]["config"]
    limit = config.pop("max_file_bytes")
    try:
        assert limit == ARCH_FILE_LIMIT
        assert "max_file_bytes" not in report["architecture"]["scanner"]["config"]
        yield
        assert "max_file_bytes" not in report["architecture"]["scanner"]["config"]
    finally:
        config["max_file_bytes"] = limit


def check_tray(report):
    subject = snapshot({ROOT: EMPTY})
    native = report["architecture"]
    scanner = native["scanner"]
    assert scanner["config_sha256"] == digest_obj(scanner["config"]).removeprefix("sha256:")
    assert scanner["config"]["max_file_bytes"] == ARCH_FILE_LIMIT
    assert native["summary"] and not any(native["summary"].values())
    assert report["owner_drift"]["status"] == "no-new-findings"
    graph = report["reachability"]
    assert graph["status"] == "complete"
    assert graph["disposition"] == "report-only"
    assert graph["paths"] == [ROOT]
    assert graph["resolver"] == "literal-relative-accepted-arch-lexer"
    assert graph["gained"] == graph["lost"] == []
    for side in ("base", "head"):
        scanned = native["snapshots"][side]
        evidence = graph["snapshots"][side]
        assert scanned["commit"] == evidence["commit"] == subject.commit
        assert scanned["tree"] == evidence["tree"] == subject.tree
        assert scanned["scope"]["files_scanned"] == 1
        assert scanned["scope"]["partial"] == evidence["reasons"] == []
        root, = evidence["entrypoints"]
        node, = evidence["nodes"]
        assert root["id"]
        assert root["path"] == node["path"] == ROOT
        assert root["blob"] == node["blob"] == subject.objects[ROOT]
        assert node["status"] == "reachable"
        assert node["witness"] == {"entrypoint_id": root["id"], "edge_id": None}
        assert evidence["edges"] == []
        assert evidence["edges_digest"] == digest_obj([])


@pytest.mark.parametrize("detached", [False, True], ids=["returned", "json-copy"])
def test_trim_then_rescan(detached):
    """A live edit must be as harmless to a fresh scan as the detached JSON control."""
    report = tray_report()
    check_tray(report)
    clean = deepcopy(report)
    edited = json.loads(json.dumps(report)) if detached else report
    with trimmed(edited):
        repeated = tray_report()
        check_tray(repeated)
        assert repeated == clean
        if detached:
            assert report == clean


def test_retained_report_keeps_its_configuration_and_digest():
    """Restoring defaults on the next call cannot repair an already damaged sibling."""
    retained = tray_report()
    saved = deepcopy(retained)
    with trimmed(tray_report()):
        check_tray(retained)
        assert retained == saved


def test_replacing_a_limit_cannot_reduce_graph_or_review_coverage():
    """An intact key with a smaller value can silently turn a complete scan into a gap."""
    first = tray_report()
    clean = deepcopy(first)
    sibling = tray_report()
    clean_review = deepcopy(review_lenses.architecture(*review_inputs()))
    scanner = first["architecture"]["scanner"]
    config = scanner["config"]
    try:
        # Even a self-consistent edit is only a change to the caller's older report.
        config["max_file_bytes"] = 1
        scanner["config_sha256"] = digest_obj(config).removeprefix("sha256:")
        repeated = tray_report()
        review = review_lenses.architecture(*review_inputs())
        assert repeated["reachability"]["status"] == "complete"
        assert repeated == sibling == clean
        assert review == clean_review
        assert first["architecture"]["scanner"]["config"]["max_file_bytes"] == 1
    finally:
        original = clean["architecture"]["scanner"]
        config["max_file_bytes"] = original["config"]["max_file_bytes"]
        scanner["config_sha256"] = original["config_sha256"]


def test_trim_then_review():
    """A graph edit must not break review coverage or change either native receipt."""
    prior = review_lenses.architecture(*review_inputs())
    clean = deepcopy(prior)
    report = tray_report()
    native = report["architecture"]
    assert clean["native"] == {key: native[key] for key in ("schema", "scanner", "digest")}
    with trimmed(report):
        repeated = review_lenses.architecture(*review_inputs())
        assert repeated["coverage"]["selected_paths"] == 1
        assert repeated["coverage"]["gaps"]["count"] == 0
        for side in ("base", "head"):
            assert repeated["coverage"][side]["observed"] == 1
        assert repeated == clean
        assert prior == clean


@pytest.mark.parametrize("edit_receipt", [False, True], ids=["advisory", "receipt"])
def test_advisory_scanner_belongs_to_each_report(tmp_path, edit_receipt):
    """Neither a shortened advisory nor its receipt may rewrite the other's evidence."""
    def read():
        base = snapshot({ROOT: EMPTY})
        return advisory(tmp_path, base.commit, [ROOT], base, snapshot({ROOT: EMPTY}))

    def review():
        return review_lenses.advisory(tmp_path, *review_inputs(), include_matched=False)

    prior = read()
    clean = deepcopy(prior)
    prior_review = review()
    clean_review = deepcopy(prior_review)
    full = read()
    issued = receipt(full)
    assert full == clean
    assert issued["digest"] == clean_review["native"]["digest"] == digest_obj(full)
    assert issued["scanner"] == clean_review["native"]["scanner"] == clean["scanner"]
    edited, sibling = (issued, full) if edit_receipt else (full, issued)
    saved = deepcopy(sibling)
    limits = edited["scanner"]["limits"]
    version = edited["scanner"]["python"]
    assert limits["file_bytes"] == 128 * 1024  # REVIEW-SCAN's separate advisory limit.
    try:
        limits["file_bytes"] = 1
        version.clear()
        assert edited["scanner"]["limits"]["file_bytes"] == 1
        assert edited["scanner"]["python"] == []
        assert sibling == saved
        assert prior == clean
        assert read() == clean
        assert review() == prior_review == clean_review
    finally:
        limits["file_bytes"] = clean["scanner"]["limits"]["file_bytes"]
        version[:] = clean["scanner"]["python"]


def modules(edges):
    return {
        path: b"".join(
            f'import "./{target.removesuffix(".ts")}";\n'.encode()
            for source, target in sorted(edges) if source == path
        ) or EMPTY
        for path in MODULES
    }


def members(edges):
    # In this diamond the only indirect member is the leaf, via either live branch.
    direct = {target for source, target in edges if source == ROOT}
    return {ROOT} | direct | {target for source, target in edges if source in direct}


def check_snapshot(evidence, imports):
    reachable = members(imports)
    assert sorted(node["path"] for node in evidence["nodes"]) == sorted(MODULES)
    assert evidence["edges_digest"] == digest_obj(evidence["edges"])
    edges = {e["id"]: (e["source"]["path"], e["target"]["path"]) for e in evidence["edges"]}
    assert all(edges) and len(edges) == len(evidence["edges"])
    assert sorted(edges.values()) == sorted(imports)
    root, = evidence["entrypoints"]
    assert root["id"]
    assert root["path"] == ROOT
    for node in evidence["nodes"]:
        path = node["path"]
        if path not in reachable:
            assert node["status"] == "unreachable-within-certified-scope"
            continue
        assert node["status"] == "reachable"
        witness = node["witness"]
        assert witness["entrypoint_id"] == root["id"]
        if path == ROOT:
            assert witness["edge_id"] is None
        else:
            source, target = edges[witness["edge_id"]]
            assert source in reachable and target == path


def check_membership(graph, before, after):
    assert graph["status"] == "complete"
    assert graph["disposition"] == "report-only"
    assert sorted(graph["paths"]) == sorted(MODULES)
    assert sorted(graph["gained"]) == sorted(members(after) - members(before))
    assert sorted(graph["lost"]) == sorted(members(before) - members(after))
    check_snapshot(graph["snapshots"]["base"], before)
    check_snapshot(graph["snapshots"]["head"], after)


@pytest.mark.parametrize("seed", range(10))
def test_staged_membership_matches_batch_after_trimming(seed):
    """Replaying gains and losses must agree with a direct scan, even on repeated edits."""
    rng = Random(seed)
    initial = {(ROOT, "stem.ts"), ("stem.ts", "leaf.ts")}
    current = initial.copy()
    staged = members(initial)
    scanner = deepcopy(review_lenses.architecture(*review_inputs())["native"]["scanner"])
    for step in range(50):
        before = current.copy()
        edge = rng.choice(IMPORTS)
        if rng.choice((True, False)):
            current.add(edge)
        else:
            current.discard(edge)
        report = scan(modules(before), modules(current))
        delta = report["reachability"]
        check_membership(delta, before, current)
        staged.difference_update(delta["lost"])
        staged.update(delta["gained"])
        assert report["architecture"]["scanner"] == scanner
        staged_digest = report["architecture"]["digest"]
        with trimmed(report):
            direct = scan(modules(initial), modules(current))
            assert direct["architecture"]["scanner"] == scanner
            # Both scans have the same head. The native digest also binds the base tree.
            same_digest = staged_digest == direct["architecture"]["digest"]
            assert same_digest == (before == initial), (seed, step)
            batch = direct["reachability"]
            check_membership(batch, initial, current)
            head = batch["snapshots"]["head"]["nodes"]
            assert staged == {n["path"] for n in head if n["status"] == "reachable"}, (seed, step)
