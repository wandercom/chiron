"""U-chiron-2775-1 regression, ARCH-LAYER-SCAN lines 26–42 and REVIEW-SCAN lines 428–462.

Each quoted Ink import contributes one edge and one occurrence per matching
rule. A missing or dynamic import costs an edge only. Open comments and
invalid escapes cost neither, but must retain their original diagnostics.
"""

import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
from collections import Counter

import pytest

from factory_runtime.refactor_graph import Graph
from tests.arch_scan_support import (
    REPO_ROOT,
    blob_id,
    commit_all,
    default_policy_obj,
    init_repo,
    occurrence,
    parse_report,
    specifier_span,
    tree_id,
    write_files,
    write_policy,
)
from tests.test_architecture_gap_orders import INVALID, catalog
from tests.test_independent_arch_layers import comparison, compiled

INK = "print/ink.ts"
ASIDE = "print/aside.ts"
FRONT = "labels/front.ts"
BACK = "labels/back.ts"
SPEC = "../print/ink.ts"
LAST = b'import type { Ink as Last } from "../print/ink.ts";\n'
MISSING = b'import type { Foil } from "../print/foil.ts";\n'
DYNAMIC = b"import(labelPath);\n"
EXACT = "outward_exact_rule_match"
LAYER_RULE = "layer-direction:labels:print"
DECLARATION = {
    "schema": "factory-layer-direction/1",
    "revision": "r1",
    "layers": [{"id": name, "paths": [name + "/"]} for name in ("print", "labels")],
}
ANCHOR = ".rule-review/rules/labels.json"
RULE = {"id": "no-ink", "kind": "forbidden-dependency", "from": ["labels/"], "to": ["print/"]}
PARSE = "parse-uncertain"
UNRESOLVED = "unresolved-dependency"


def imports(prefix, count):
    if count == 1:
        return b'import type { Ink } from "../print/ink.ts";\n'
    return b"".join(
        f'import type {{ Ink as {prefix}{i} }} from "{SPEC}";\n'.encode() for i in range(count)
    )


def sources(front=1, back=1):
    return {
        INK: b"export type Ink = string;\n",
        ASIDE: b"/**/",
        FRONT: imports("Front", front),
        BACK: imports("Back", back),
    }


def commit(repo, files):
    write_files(repo, files)
    return commit_all(repo, "label edit", home=repo.parent)


def working_files(root):
    # Include the store's refs and configuration as well as the external pins.
    return {
        path.relative_to(root): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


def cli(repo, base, head, options):
    before = working_files(repo.parent)
    result = subprocess.run(
        [
            sys.executable, "-B", "-s", "-P", "-m", "factory_runtime.cli", *options,
            "--repo", str(repo), "--base", base, "--head", head,
        ],
        cwd=repo.parent,
        env={"PATH": os.environ["PATH"], "HOME": str(repo.parent), "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert working_files(repo.parent) == before
    return result


def replay(repo, base, head, options):
    fresh = shutil.copytree(repo, repo.parent / "fresh")
    first = cli(repo, base, head, options)
    report = parse_report(first)
    for store in (repo, fresh):
        again = cli(store, base, head, options)
        assert again.returncode == 0, again.stderr
        assert again.stdout == first.stdout
    return report


def standalone_scan(repo, base, head):
    policy = repo.parent / "policy.json"
    pin = hashlib.sha256(policy.read_bytes()).hexdigest()
    options = ["arch-scan", "--policy", str(policy), "--policy-sha256", pin]
    return parse_report(cli(repo, base, head, options))


def report_digest(report):
    # REVIEW-SCAN binds sorted, compact JSON, including the native diagnostic spans.
    encoded = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def ink_spans(data):
    return [specifier_span(data, SPEC, occurrence=i) for i in range(data.count(SPEC.encode()))]


def dependencies(data):
    """Fixtures contain Ink lines followed by at most one unresolved import."""
    for span in ink_spans(data):
        yield "import", SPEC, span
    if MISSING in data:
        yield "import", "../print/foil.ts", specifier_span(data, "../print/foil.ts")
    if DYNAMIC in data:
        start = data.index(b"labelPath")
        yield "dynamic-specifier", None, {
            "start_byte": start, "end_byte": start + len(b"labelPath"),
            "line": data[:start].count(b"\n") + 1, "column": DYNAMIC.index(b"labelPath") + 1,
        }


def native_gaps(files):
    for path, data in files.items():
        if data.endswith(b"/*") or INVALID in data:
            yield path, "unparseable"
        if MISSING in data:
            yield path, "unresolved-relative"
        if DYNAMIC in data:
            yield path, "dynamic-specifier"


def assert_native_gaps(scope, files):
    gaps = Counter(native_gaps(files))
    assert scope["status"] == ("partial" if gaps else "conclusive")
    assert scope["files_scanned"] == len(files)
    assert Counter((g["path"], g["reason"]) for g in scope["partial"]) == gaps
    for gap in scope["partial"]:
        data = files[gap["path"]]
        if gap["reason"] != "unparseable":
            (span,) = [span for _, spec, span in dependencies(data) if spec != SPEC]
            assert gap["span"] == span
        elif INVALID in data:
            # A numeric escape leaves the entire quoted specifier as evidence.
            assert gap["span"] == specifier_span(data, r"a\1b")
        else:
            assert gap["span"]["start_byte"] == data.index(b"/*")
    return {path for path, _ in gaps}


def assert_layer_edges(coverage, rows, files):
    counts = Counter()
    for path, data in files.items():
        row = rows[path]
        assert row["layer"] == path.split("/")[0]
        expected = []
        for kind, spec, span in dependencies(data):
            exact = spec == SPEC
            status = EXACT if exact else "unresolved"
            counts[status] += 1
            expected.append({
                "kind": kind, "span": span, "source_layer": "labels", "status": status,
                "target": "path:" + INK if exact else None,
                "target_blob": rows[INK]["blob"] if exact else None,
                "target_layer": "print" if exact else None,
                "resolution": "exact-relative-tree-path" if exact else "unresolved",
                "rule_id": LAYER_RULE if exact else None,
            })
        assert row["edges"] == expected, path
    assert Counter(coverage["edge_counts"]) == counts
    assert coverage["edge_counts"]["unresolved"] == counts["unresolved"]


def assert_layer_gaps(coverage, scope, rows, files):
    partial = assert_native_gaps(scope, files)
    assert coverage["status"] == ("partial" if partial else "static-only")
    assert coverage["file_counts"] == {
        "declared": 4, "undeclared": 0, "partial": len(partial), "static_only": 4 - len(partial),
    }
    for path, row in rows.items():
        assert row["status"] == ("partial" if path in partial else "static-only")
    native = scope["partial"]
    expected = list(native)
    for gap in native:
        assert gap["blob"] == rows[gap["path"]]["blob"]
        if gap["reason"] != "unparseable":
            expected.append({**gap, "reason": "layer-unresolved"})
    assert len(coverage["partial"]) == len(expected)
    for gap in expected:
        assert gap in coverage["partial"]


def ink_identity(path):
    return {
        "source_path": path, "target": "path:" + INK, "rule_id": LAYER_RULE, "edge_kind": "import",
    }


def assert_layer_snapshot(snapshot, files):
    coverage = snapshot["layer_coverage"]
    scanner = snapshot["scanner_snapshot"]
    rows = {row["path"]: row for row in coverage["files"]}
    assert len(coverage["files"]) == len(rows) == 4
    assert rows.keys() == files.keys()
    assert scanner["commit"] == coverage["commit"]
    assert scanner["tree"] == coverage["tree"]
    assert_layer_edges(coverage, rows, files)
    assert_layer_gaps(coverage, scanner["scope"], rows, files)
    findings = scanner["findings"]
    assert sorted(f["identity"]["source_path"] for f in findings) == [BACK, FRONT]
    for finding in findings:
        path = finding["identity"]["source_path"]
        assert finding["identity"] == ink_identity(path)
        assert finding["occurrences"] == [
            occurrence(
                commit=scanner["commit"], tree=scanner["tree"], blob=rows[path]["blob"],
                span=span, specifier=SPEC,
            )
            for span in ink_spans(files[path])
        ]


def assert_inherited(report, files):
    for key in ("differential", "layer_review"):
        assert sorted(r["identity"]["source_path"] for r in report[key]) == [BACK, FRONT]
        for row in report[key]:
            path = row["identity"]["source_path"]
            assert row["identity"] == ink_identity(path)
            assert row["status"] == "inherited"
            if key == "differential":
                count = files[path].count(SPEC.encode())
                assert row["base_occurrences"] == row["head_occurrences"] == count
            else:
                assert row["classification"] == "not_new"
    assert Counter(report["summary"]) == Counter(inherited=2)


@pytest.mark.parametrize(("malformed", "per_parent"), [
    pytest.param(b"/*", 1, id="open-comment"),
    pytest.param(INVALID, 128, id="invalid-escape-256"),
])
def test_isolated_parse_gap_changes_only_coverage(tmp_path, malformed, per_parent):
    """An extra dependency, duplicate gap or shifted diagnostic breaks the four-file case."""
    repo = tmp_path / "store"
    init_repo(repo, home=tmp_path)
    declaration, pin = write_policy(tmp_path / "layers.json", DECLARATION)
    options = ["arch-layer-scan", "--declaration", str(declaration), "--declaration-sha256", pin]
    clean = sources(per_parent, per_parent)
    broken = {**clean, ASIDE: malformed}
    base = commit(repo, clean)
    head = commit(repo, {ASIDE: broken[ASIDE]})
    fixed = commit(repo, {ASIDE: clean[ASIDE]})
    opening = replay(repo, base, head, options)
    closing = parse_report(cli(repo, head, fixed, options))
    assert opening["head"] == closing["base"]
    (gap,) = opening["head"]["scanner_snapshot"]["scope"]["partial"]
    assert gap["blob"] == blob_id(repo, head, ASIDE, home=tmp_path)
    # ARCH-LAYER-SCAN retains the standalone scanner's original diagnostic, including
    # its exact byte range. The layer and native copies must not both shift together.
    write_policy(tmp_path / "policy.json", default_policy_obj(revision="r1", rules=[RULE]))
    native = standalone_scan(repo, base, head)
    assert native["snapshots"]["head"]["scope"]["partial"] == [gap]
    for report, left, right in ((opening, base, head), (closing, head, fixed)):
        assert report["schema"] == "factory-arch-layer-scan/1"
        assert report["requested"] == {"base": left, "head": right}
        assert_inherited(report, clean)
        for side, revision in (("base", left), ("head", right)):
            coverage = report[side]["layer_coverage"]
            assert coverage["commit"] == revision
            assert coverage["tree"] == tree_id(repo, revision, home=tmp_path)
            assert coverage["declaration_sha256"] == pin
            for row in coverage["files"]:
                assert row["blob"] == blob_id(repo, revision, row["path"], home=tmp_path)
            assert_layer_snapshot(report[side], broken if revision == head else clean)


def assert_graph(files, policy):
    # The packet only lists rule matches. Check the public graph for non-matches too.
    inputs = catalog(files)
    graph = Graph.read(inputs.project(set()), policy)
    assert_native_gaps(graph.scan["scope"], files)
    for gap in graph.scan["scope"]["partial"]:
        assert gap["blob"] == inputs.objects[gap["path"]]
    assert Counter(
        (edge.source, edge.kind, edge.specifier, frozenset(edge.span.items()))
        for edge in graph.edges
    ) == Counter(
        (path, kind, spec, frozenset(span.items()))
        for path, data in files.items() for kind, spec, span in dependencies(data)
    )


@pytest.mark.parametrize("seed", range(10))
def test_label_edit_orders(seed):
    """Dropping unresolved imports or counting parse gaps must fail in either edit order."""
    rng = random.Random(seed)
    policy = compiled(DECLARATION)
    clean = sources(rng.randint(1, 5), rng.randint(1, 5))
    first, second = rng.sample([FRONT, BACK], 2)
    edits = {ASIDE: b"/*", first: clean[first] + MISSING, second: clean[second] + DYNAMIC}
    # A partial parent can have genuine imports before or after a parse gap.
    if seed % 2:
        edits[first] += b"/*"
    elif seed % 4 == 2:
        edits[second] = INVALID + b"\n" + edits[second]
    for order in (tuple(reversed(edits)), tuple(edits)):
        before = clean.copy()
        for changes in (edits, clean):
            for path in order:
                after = {**before, path: changes[path]}
                assert_graph(after, policy["policy"])
                report = comparison(before, after, policy)
                assert_layer_snapshot(report["base"], before)
                assert_layer_snapshot(report["head"], after)
                assert_inherited(report, clean)
                before = after


def review_store(root, files, *, overlap=False):
    repo = root / "store"
    init_repo(repo, home=root)
    rules = [RULE]
    if overlap:
        rules.append({**RULE, "id": "front-ink", "from": [FRONT]})
    policy, pin = write_policy(root / "policy.json", default_policy_obj(revision="r1", rules=rules))
    base = commit(repo, {ANCHOR: policy.read_bytes(), **files})
    options = [
        "review-scan", "--mode", "pr", "--repo-id", "swatches", "--path", "print",
        "--path", "labels", "--policy", str(policy), "--policy-sha256", pin,
        "--anchor-path", ANCHOR, "--anchor-blob", blob_id(repo, base, ANCHOR, home=root),
        "--anchor-sha256", pin,
    ]
    return repo, base, options


def assert_review(packet, repo, base, head, files, *, gap_side="head", overlap=False):
    assert packet["schema"] == "factory-review-scan/1"
    assert packet["mode"] == "pr"
    subject = packet["subject"]
    assert subject["base"] == subject["merge_base"] == base
    assert subject["head"] == head
    assert sorted(subject["paths"]) == ["labels", "print"]
    base_tree = tree_id(repo, base, home=repo.parent)
    assert subject["base_tree"] == subject["merge_base_tree"] == base_tree
    assert subject["head_tree"] == tree_id(repo, head, home=repo.parent)
    anchor = packet["policy"]["anchor"]
    assert anchor["commit"] == base and anchor["path"] == ANCHOR
    assert anchor["blob"] == blob_id(repo, base, ANCHOR, home=repo.parent)
    pin = hashlib.sha256((repo.parent / "policy.json").read_bytes()).hexdigest()
    assert anchor["sha256"] == packet["policy"]["sha256"] == "sha256:" + pin
    payload = {key: value for key, value in packet.items() if key != "packet_digest"}
    assert packet["packet_digest"] == report_digest(payload)
    lens = packet["lenses"]["architecture"]
    assert lens["status"] == "partial"
    assert lens["findings"] == lens["uncertain"] == []
    assert lens["omitted_findings"] == 0
    assert_review_gaps(lens, gap_side, MISSING in files[FRONT] or DYNAMIC in files[FRONT])
    assert_history(lens["history"], repo, subject, files, overlap)


def assert_review_gaps(lens, gap_side, unresolved):
    coverage = lens["coverage"]
    assert coverage["selected_paths"] == 4
    assert coverage["changed_paths"] == 1
    assert Counter(coverage["changed"]) == Counter({PARSE: 1})
    gaps = [(gap_side, ASIDE, PARSE)]
    for side in ("base", "head"):
        if unresolved:
            gaps.append((side, FRONT, UNRESOLVED))
        uncertain = int(side == gap_side)
        assert Counter(coverage[side]) == Counter({
            "observed": 4 - uncertain - unresolved, PARSE: uncertain, UNRESOLVED: int(unresolved),
        })
    assert lens["reasons"] == sorted({status for _, _, status in gaps})
    assert coverage["gaps"]["count"] == len(gaps)
    assert sorted(
        (g["side"], g["path"], g["status"]) for g in coverage["gaps"]["items"]
    ) == sorted(gaps)


def assert_history(history, repo, subject, files, overlap):
    # Only aside changes, so the parent and target blobs bind both sides.
    blobs = {
        path: blob_id(repo, subject["base"], path, home=repo.parent) for path in (FRONT, BACK, INK)
    }
    expected = [("no-ink", BACK), ("no-ink", FRONT)]
    if overlap:
        expected.append(("front-ink", FRONT))
    observed = [(r["rule_id"], r["head"]["source"]["path"]) for r in history]
    assert sorted(observed) == sorted(expected)
    for row in history:
        assert row["status"] == "inherited"
        assert row["edge_kind"] == "import"
        path = row["head"]["source"]["path"]
        spans = ink_spans(files[path])
        quoted = f'"{SPEC}"'.encode()
        digest = "sha256:" + hashlib.sha256(quoted).hexdigest()
        for side in ("base", "head"):
            evidence = row[side]
            assert evidence["commit"] == subject[side]
            assert evidence["tree"] == subject[side + "_tree"]
            assert evidence["source"]["path"] == path
            assert evidence["source"]["blob"] == blobs[path]
            assert evidence["target"]["path"] == INK
            assert evidence["target"]["blob"] == blobs[INK]
            assert evidence["count"] == len(spans)
            assert [
                (o["path"], o["blob"], o["span"], o["span_sha256"])
                for o in evidence["occurrences"]
            ] == [(path, blobs[path], span, digest) for span in spans]


@pytest.mark.parametrize(("total", "malformed"), [
    pytest.param(255, b"/*", id="open-comment-255"),
    pytest.param(256, b"/*", id="open-comment-256"),
    pytest.param(256, INVALID, id="invalid-escape-256"),
])
def test_review_keeps_each_import_across_parse_edits(tmp_path, total, malformed):
    """A parse-only observation must not spend the last slot or displace an occurrence."""
    files = sources(128, total - 128)
    repo, base, options = review_store(tmp_path, files)
    head = commit(repo, {ASIDE: malformed})
    fixed = commit(repo, {ASIDE: files[ASIDE]})
    packet = replay(repo, base, head, [*options, "--expect-merge-base", base])
    assert_review(packet, repo, base, head, files)
    # The path summary alone cannot show whether the scanner's full evidence survived.
    native = standalone_scan(repo, base, head)
    assert_native_gaps(native["snapshots"]["head"]["scope"], {**files, ASIDE: malformed})
    assert packet["lenses"]["architecture"]["native"]["digest"] == report_digest(native)
    repaired = cli(repo, head, fixed, [*options, "--expect-merge-base", head])
    assert_review(parse_report(repaired), repo, head, fixed, files, gap_side="base")


@pytest.mark.parametrize("extra", [MISSING, DYNAMIC], ids=["missing", "dynamic"])
def test_review_distinguishes_unresolved_from_parse_uncertainty(tmp_path, extra):
    """255 matches and one unresolved import fit, with two distinct kinds of gap."""
    files = sources(128, 127)
    files[FRONT] += extra
    repo, base, options = review_store(tmp_path, files)
    head = commit(repo, {ASIDE: b"/*"})
    result = cli(repo, base, head, [*options, "--expect-merge-base", base])
    assert_review(parse_report(result), repo, base, head, files)


def assert_refused(repo, base, head, options):
    result = cli(repo, base, head, [*options, "--expect-merge-base", base])
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert result.stderr == "factory review-scan refused (incomplete-scope)\n"


@pytest.mark.parametrize("extra", [LAST, MISSING, DYNAMIC], ids=["exact", "missing", "dynamic"])
def test_review_refuses_real_edge_257(tmp_path, extra):
    """Missing and dynamic imports spend a slot on either side without another rule match."""
    files = sources(128, 128)
    repo, base, options = review_store(tmp_path, files)
    head = commit(repo, {FRONT: files[FRONT] + extra})
    assert_refused(repo, base, head, options)
    broken = commit(repo, {ASIDE: b"/*"})
    assert_refused(repo, base, broken, options)
    restored = commit(repo, files)
    assert_refused(repo, broken, restored, options)


def test_review_retains_independent_occurrence_limit(tmp_path):
    """An edge-only cap would accept 257 occurrences on 193 edges."""
    # The front imports match twice, giving 64 * 2 + 128 = 256 occurrences per side.
    files = sources(64, 128)
    repo, base, options = review_store(tmp_path, files, overlap=True)
    head = commit(repo, {ASIDE: b"/*"})
    packet = parse_report(cli(repo, base, head, [*options, "--expect-merge-base", base]))
    assert_review(packet, repo, base, head, files, overlap=True)
    over = commit(repo, {BACK: imports("Back", 129)})
    assert_refused(repo, base, over, options)
    restored = commit(repo, files)
    assert_refused(repo, over, restored, options)
