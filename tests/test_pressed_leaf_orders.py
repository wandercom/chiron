"""U-chiron-3540-1 regression. A caller trimming a report must not edit other evidence.

REFACTOR-CANDIDATE defines the certified closure and witnesses. REVIEW-SCAN
requires reproducible evidence for the same inputs, including native digests.
Under A5, a receipt must preserve the full report's evidence as issued even
when a caller later edits another copy of its metadata.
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
from factory_runtime.arch_scan import comparison
from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.refactor_graph import Graph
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


def native_comparison(base, head, policy):
    """REVIEW-SCAN binds the unredacted detector output, including omitted findings."""
    arch = projection(policy)
    sides = {"base": base, "head": head}
    return comparison(
        base.commit, head.commit,
        {side: Graph.read(item, arch).scan for side, item in sides.items()},
        {side: item.objects for side, item in sides.items()},
        arch["rules"],
    )


def expected_architecture_receipt(full):
    return {
        "schema": "factory-arch-scan/1",
        "digest": digest_obj(full),
        "scanner": full["scanner"],
        "snapshots": {
            side: {key: view[key] for key in ("commit", "tree", "policy", "scope")}
            for side, view in full["snapshots"].items()
        },
        "summary": full["summary"],
    }


def tray_advisory(repo):
    base = snapshot({ROOT: EMPTY})
    return advisory(repo, base.commit, [ROOT], base, snapshot({ROOT: EMPTY}))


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
    policy = owner_policy(subject)["architecture"]
    assert set(report) == {"architecture", "owner_drift", "reachability"}
    native = report["architecture"]
    scanner = native["scanner"]
    assert native["schema"] == "factory-arch-scan/1"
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
        assert scanned["policy"] == {
            "revision": policy["revision"],
            "sha256": digest_obj(policy).removeprefix("sha256:"),
        }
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
    # Keep the two calls above consecutive so no other detector can reset their state.
    base = snapshot({ROOT: EMPTY})
    full = native_comparison(base, snapshot({ROOT: EMPTY}), owner_policy(base))
    assert clean["architecture"] == expected_architecture_receipt(full)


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
    def review():
        return review_lenses.advisory(tmp_path, *review_inputs(), include_matched=False)

    prior = tray_advisory(tmp_path)
    clean = deepcopy(prior)
    prior_review = review()
    clean_review = deepcopy(prior_review)
    full = tray_advisory(tmp_path)
    retained = receipt(full)
    issued = receipt(full)
    assert full == clean
    assert issued["digest"] == clean_review["native"]["digest"] == digest_obj(full)
    assert issued["scanner"] == clean_review["native"]["scanner"] == clean["scanner"]
    edited, sibling = (issued, full) if edit_receipt else (full, issued)
    saved = deepcopy(sibling)
    limits = edited["scanner"]["limits"]
    version = edited["scanner"]["python"]
    assert version
    # REVIEW-SCAN gives advisory its own per-side, per-file and result limits.
    assert limits["files"] == 200
    assert limits["total_bytes"] == 4 * 1024 * 1024
    assert limits["file_bytes"] == 128 * 1024
    assert limits["results"] == 50
    try:
        limits["file_bytes"] = 1
        version.clear()
        assert edited["scanner"]["limits"]["file_bytes"] == 1
        assert edited["scanner"]["python"] == []
        assert sibling == saved
        assert retained["scanner"] == clean["scanner"]
        assert prior == clean
        assert tray_advisory(tmp_path) == clean
        assert review() == prior_review == clean_review
    finally:
        limits["file_bytes"] = clean["scanner"]["limits"]["file_bytes"]
        version[:] = clean["scanner"]["python"]


@pytest.mark.parametrize("detached", [False, True], ids=["returned", "json-copy"])
def test_trimming_second_receipt_preserves_saved_advisory_scope(tmp_path, detached):
    """Dropping the second count must leave both saved counts and the full digest valid."""
    full = tray_advisory(tmp_path)
    original_digest = digest_obj(full)
    first = receipt(full)
    second = receipt(full)
    assert first == second
    assert first["digest"] == original_digest
    assert first["patch_count"] == 0
    assert first["snapshots"] == full["snapshots"]

    edited = json.loads(json.dumps(second)) if detached else second
    removed = edited["snapshots"]["head"]["scope"].pop("files_scanned")
    assert removed == 1
    assert "files_scanned" not in edited["snapshots"]["head"]["scope"]
    counts = [item["snapshots"]["head"]["scope"].get("files_scanned") for item in (full, first)]
    assert counts == [1, 1]
    assert digest_obj(full) == first["digest"] == original_digest
    assert receipt(full) == first
    if detached:
        assert second == first


def test_advisory_receipt_keeps_nested_scope_and_only_counts_suggestions(tmp_path):
    """Editing an absence record must not rewrite a receipt or expose its omitted patch."""
    base = snapshot({"seed.py": b"seed = 1\n", "sprout.py": b"def grows(wet): return False\n"})
    head = snapshot({
        "sprout.py": (
            b"def grows(wet):\n"
            b"    if wet:\n"
            b"        return True\n"
            b"    else:\n"
            b"        return False\n"
        ),
    })
    full = advisory(tmp_path, base.commit, ["seed.py", "sprout.py"], base, head)
    original = deepcopy(full)
    patch, = original["patch_candidates"]
    assert patch["kind"] == "simplify-boolean-return" and patch["path"] == "sprout.py"
    issued = receipt(full)
    assert full == original
    absent, = full["snapshots"]["head"]["scope"]["proven_absent"]
    assert absent["path"] == "seed.py"
    del full["snapshots"]["base"]["scope"]["files_scanned"]
    del absent["path"]
    assert issued == {
        "schema": "factory-advisory-scan/1",
        "digest": digest_obj(original),
        "scanner": original["scanner"],
        "snapshots": original["snapshots"],
        "patch_count": 1,
    }


def test_architecture_receipts_preserve_policy_scope_and_summary():
    """A second receipt must not change the original finding's policy, coverage or count."""
    base = snapshot({ROOT: EMPTY, "leaf.ts": EMPTY})
    head = snapshot({ROOT: b'import "./leaf";\n', "leaf.ts": EMPTY})
    policy = owner_policy(base)
    policy["architecture"]["rules"] = [{
        "id": "no-leaf", "kind": "forbidden-dependency",
        "from": [ROOT], "to": ["leaf.ts"], "to_packages": [],
    }]
    original = native_comparison(base, head, policy)
    assert original["snapshots"]["head"]["findings"]
    assert original["summary"]["new"] == 1
    expected = expected_architecture_receipt(original)
    # Isolate the input from scanner defaults even if a broken receipt leaks our edit.
    full = deepcopy(original)
    retained = receipt(full)
    edited = receipt(full)
    assert retained == edited == expected
    assert architecture(base.commit, base, head, policy)["architecture"] == expected
    del edited["scanner"]["config"]["max_file_bytes"]
    del edited["snapshots"]["base"]["policy"]["revision"]
    del edited["snapshots"]["head"]["policy"]["sha256"]
    del edited["snapshots"]["base"]["scope"]["files_scanned"]
    edited["snapshots"]["head"]["scope"]["partial"].append(ROOT)
    edited["summary"]["new"] = 0
    assert retained == expected
    assert full == original
    assert digest_obj(full) == retained["digest"]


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


def check_snapshot(evidence, imports, subject):
    reachable = members(imports)
    # An edge can change the source blob without changing which modules are reachable.
    assert evidence["commit"] == subject.commit
    assert evidence["tree"] == subject.tree
    assert evidence["reasons"] == []
    assert sorted(node["path"] for node in evidence["nodes"]) == sorted(MODULES)
    assert evidence["edges_digest"] == digest_obj(evidence["edges"])
    edges = {e["id"]: (e["source"]["path"], e["target"]["path"]) for e in evidence["edges"]}
    assert all(edges) and len(edges) == len(evidence["edges"])
    assert sorted(edges.values()) == sorted(imports)
    root, = evidence["entrypoints"]
    assert root["id"]
    assert root["path"] == ROOT
    assert root["blob"] == subject.objects[ROOT]
    for node in evidence["nodes"]:
        path = node["path"]
        assert node["blob"] == subject.objects[path]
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


def check_membership(report, before, after):
    graph = report["reachability"]
    assert graph["status"] == "complete"
    assert graph["disposition"] == "report-only"
    assert sorted(graph["paths"]) == sorted(MODULES)
    assert sorted(graph["gained"]) == sorted(members(after) - members(before))
    assert sorted(graph["lost"]) == sorted(members(before) - members(after))
    base = snapshot(modules(before))
    head = snapshot(modules(after))
    check_snapshot(graph["snapshots"]["base"], before, base)
    check_snapshot(graph["snapshots"]["head"], after, head)
    full = native_comparison(base, head, owner_policy(base))
    assert report["architecture"] == expected_architecture_receipt(full)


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
        retained = scan(modules(initial), modules(current))
        clean = deepcopy(retained)
        report = scan(modules(before), modules(current))
        delta = report["reachability"]
        check_membership(report, before, current)
        staged.difference_update(delta["lost"])
        staged.update(delta["gained"])
        assert report["architecture"]["scanner"] == scanner
        staged_digest = report["architecture"]["digest"]
        with trimmed(report):
            # Check the saved batch before a later scan could restore shared defaults.
            assert retained["architecture"]["scanner"] == scanner, (seed, step)
            direct = scan(modules(initial), modules(current))
            assert direct == retained == clean, (seed, step)
            assert direct["architecture"]["scanner"] == scanner
            # Both scans have the same head. The native digest also binds the base tree.
            same_digest = staged_digest == direct["architecture"]["digest"]
            assert same_digest == (before == initial), (seed, step)
            batch = direct["reachability"]
            check_membership(direct, initial, current)
            head = batch["snapshots"]["head"]["nodes"]
            assert staged == {n["path"] for n in head if n["status"] == "reachable"}, (seed, step)
