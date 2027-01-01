"""Regression U-chiron-3686-1, docs/ARCH-LAYER-SCAN.md lines 23–42.

Moving the importer cannot establish the role of a JavaScript target.
An exact TypeScript edge in the same file still changes scope. Neither
edge may take the unchanged hat's occurrences.
"""

from collections import Counter
from random import Random

import pytest

from tests.arch_scan_support import assert_summary_counts, identity_key, occurrence, specifier_span
from tests.test_independent_arch_layers import comparison, compiled, oid

DECLARATION = {
    "schema": "factory-layer-direction/1",
    "revision": "r1",
    "layers": [{"id": name, "paths": [name + "/"]} for name in ("scenery", "music", "costumes")],
}
ORIGIN = "scenery/cape.ts"
CAPE = "music/cape.ts"
HAT = "costumes/hat.ts"
TS = b'import "../scenery/trim.ts";\n'
JS = b'import "../scenery/trim.js";\n'
TS_TARGET = "path:scenery/trim.ts"
JS_TARGET = "path:scenery/trim.js"
CAPE_TS = ("layer-direction:music:scenery", CAPE, TS_TARGET, "import")
CAPE_JS = ("layer-direction:music:scenery", CAPE, JS_TARGET, "import")
HAT_TS = ("layer-direction:costumes:scenery", HAT, TS_TARGET, "import")


@pytest.mark.parametrize("seed", range(10))
def test_costume_move_orders(seed):
    """A removed original must not promote an unknown edge or demote an exact move."""
    rng = Random(seed)
    policy = compiled(DECLARATION)
    classifications = Counter()
    for action, base, head, count in move_orders(rng):
        expected = expected_changes(action, count)
        report = comparison(base, head, policy)
        check_relationships(report, expected)
        check_snapshot(report, "base", base, expected)
        check_snapshot(report, "head", head, expected)
        for row in report["layer_review"]:
            if row["status"] == "new":
                classifications[action, row["identity"]["target"], row["classification"]] += 1
            else:
                assert row["classification"] == "not_new"

    # Check all 50 actions even when a move is misclassified. A partial
    # importer can also have an exact edge, so check each target separately.
    assert classifications == {
        ("move", JS_TARGET, "candidate_only"): 10,
        ("copy", JS_TARGET, "candidate_only"): 10,
        ("remove", JS_TARGET, "candidate_only"): 10,
        ("retain", JS_TARGET, "candidate_only"): 10,
        ("move_ts", TS_TARGET, "scope_transition"): 5,
        ("move_both", TS_TARGET, "scope_transition"): 5,
        ("move_both", JS_TARGET, "candidate_only"): 5,
    }


def move_orders(rng):
    """Each round has five actions, including both stages of the copy."""
    for turn in range(10):
        control = "move_both" if turn % 2 else "move_ts"
        histories = [("move",), ("copy", "remove"), ("retain",), (control,)]
        rng.shuffle(histories)
        for history in histories:
            count = 1 if turn == 0 else rng.randint(1, 3)
            base = base_files(history[0], count, turn, rng)
            head = base.copy()
            for action in history:
                if action == "remove":
                    del head[ORIGIN]
                elif action in ("copy", "retain"):
                    head[CAPE] = head[ORIGIN]
                else:
                    head[CAPE] = head.pop(ORIGIN)
                # Keep the original base for both stages of a copy followed by removal.
                yield action, base, head.copy(), count


def base_files(action, count, turn, rng):
    base = {
        "scenery/trim.ts": b"",
        "scenery/trim.js": b"",
        ORIGIN: JS * count,
        CAPE: TS,
        HAT: TS,
    }
    if action == "move_ts":
        # Keep the moving blob unique even when the hat also imports trim.ts.
        base[ORIGIN] = b"// cape\n" + TS * count
        base[CAPE] = b""
    elif action == "move_both":
        base[ORIGIN] = TS + JS * count
        del base[CAPE]
    if turn == 0:
        return base
    # After the literal case, make swapped source locations distinguishable.
    base[ORIGIN] = b"\n" * turn + b" " * rng.randrange(5) + base[ORIGIN]
    base[HAT] = b"\n  " + TS
    return dict(rng.sample(list(base.items()), len(base)))


def expected_changes(action, count):
    expected = {HAT_TS: ("inherited", 1, 1)}
    if action == "move_ts":
        expected[CAPE_TS] = ("new", 0, count)
    elif action == "move_both":
        expected[CAPE_TS] = ("new", 0, 1)
        expected[CAPE_JS] = ("new", 0, count)
    else:
        expected[CAPE_TS] = ("coverage_lost", 1, 0)
        expected[CAPE_JS] = ("new", 0, count)
    return expected


def check_relationships(report, expected):
    changes = report["differential"]
    assert len(changes) == len(expected)
    assert {
        identity_key(row["identity"]): (
            row["status"],
            row["base_occurrences"],
            row["head_occurrences"],
        )
        for row in changes
    } == expected
    # The original cape in scenery had no outward finding to rename.
    for row in changes:
        assert row["renamed_from"] is None
        assert row["renamed_to"] is None
        if row["status"] == "coverage_lost":
            assert CAPE in row["reason"]
    assert_summary_counts(report)

    reviews = report["layer_review"]
    assert len(reviews) == len(expected)
    assert {identity_key(row["identity"]): row["status"] for row in reviews} == {
        key: status for key, (status, _, _) in expected.items()
    }


def check_snapshot(report, side, files, changes):
    snapshot = report[side]
    findings = snapshot["scanner_snapshot"]["findings"]
    expected = {}
    for key, (_, before, after) in changes.items():
        count = before if side == "base" else after
        if not count:
            continue
        _, path, target, _ = key
        source = files[path]
        spec = "../scenery/trim.js" if target == JS_TARGET else "../scenery/trim.ts"
        expected[key] = [
            occurrence(
                commit=oid("commit-" + side),
                tree=oid("tree-" + side),
                blob=oid(source),
                specifier=spec,
                span=span,
            )
            for span in quoted_spans(source, spec, count)
        ]
    assert len(findings) == len(expected)
    assert {identity_key(f["identity"]): f["occurrences"] for f in findings} == expected
    check_coverage(snapshot["layer_coverage"], files)


def quoted_spans(source, spec, count):
    # Both literal imports have seven bytes before the opening quote and
    # twenty bytes from that quote through the closing one.
    if count == 1 and source in (TS, JS):
        return [{"start_byte": 7, "end_byte": 27, "line": 1, "column": 8}]
    return [specifier_span(source, spec, occurrence=i) for i in range(count)]


def check_coverage(coverage, files):
    partial = {path for path, data in files.items() if JS in data}
    assert coverage["status"] == ("partial" if partial else "static-only")
    assert coverage["outside_typescript_files"] == 1
    assert coverage["file_counts"]["partial"] == len(partial)
    gaps = coverage["partial"]
    assert len(gaps) == sum(files[path].count(JS) for path in partial)
    for gap in gaps:
        assert gap["blob"] == oid(files[gap["path"]])
    for path in partial:
        # Gap order is immaterial. Each quoted import needs its own location.
        spans = [gap["span"] for gap in gaps if gap["path"] == path]
        assert sorted(spans, key=lambda span: span["start_byte"]) == quoted_spans(
            files[path], "../scenery/trim.js", files[path].count(JS)
        )
    rows = coverage["files"]
    assert sorted(row["path"] for row in rows) == sorted(files.keys() - {"scenery/trim.js"})
    counts = Counter()
    for row in rows:
        path = row["path"]
        layer = path.split("/")[0]
        assert row["layer"] == layer
        assert row["blob"] == oid(files[path])
        assert row["status"] == ("partial" if path in partial else "static-only")
        expected = list(expected_edges(path, files[path]))
        edges = sorted(row["edges"], key=lambda e: e["span"]["start_byte"])
        assert all(edge["source_layer"] == layer for edge in edges)
        assert [
            (e["kind"], e["target"], e["target_layer"], e["status"], e["span"]) for e in edges
        ] == expected
        counts.update(edge["status"] for edge in edges)
    assert Counter(coverage["edge_counts"]) == counts


def expected_edges(path, source):
    status = "inward_or_same_observed" if path == ORIGIN else "outward_exact_rule_match"
    for span in quoted_spans(source, "../scenery/trim.ts", source.count(TS)):
        yield "import", TS_TARGET, "scenery", status, span
    for span in quoted_spans(source, "../scenery/trim.js", source.count(JS)):
        yield "import", JS_TARGET, None, "unknown_target_role", span
