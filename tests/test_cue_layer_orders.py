"""Regression U-chiron-1392-1, docs/ARCH-LAYER-SCAN.md lines 23–36.

Each sheet importer contributes one lexical occurrence. Only the presence
of the stage file decides whether that occurrence resolves exactly.
"""

import cProfile
import json
import random
import shutil
from collections import Counter

import pytest

from factory_core.arch_layers import compare_layers
from factory_core.arch_lexer import edges, literal_edges_complete
from tests.arch_scan_support import commit_all, init_repo, specifier_span, write_files
from tests.test_independent_arch_layer_cli import cli, declaration_file, refusal
from tests.test_independent_arch_layers import blobs, comparison, compiled, oid, snapshot

LIGHT = "stage/light.ts"
RISE = "sheet/rise.ts"
FALL = "sheet/fall.ts"
PAUSE = "sheet/pause.ts"
SPEC = "../stage/light.ts"
LEAF = b"export default 1; export const glow = 2;\n"
EXACT = "outward_exact_rule_match"


@pytest.fixture
def policy():
    return compiled({
        "schema": "factory-layer-direction/1",
        "revision": "r1",
        "layers": [
            {"id": "stage", "paths": ["stage/"]},
            {"id": "sheet", "paths": ["sheet/"]},
        ],
    })


def source(clause):
    return f'import {clause} from "{SPEC}";\n'.encode()


def inventory(binding):
    return {
        LIGHT: LEAF,
        RISE: source(binding + ", { glow }"),
        FALL: source("{ glow }"),
        PAUSE: b"export const rest = 0;\n",
    }


def check_report(files, policy):
    coverage = snapshot("fixture", files, policy)["layer_coverage"]
    rows = coverage["files"]
    assert sorted(row["path"] for row in rows) == sorted(files)
    assert coverage["file_counts"]["declared"] == len(files)
    parents = files.keys() & {RISE, FALL}
    present = LIGHT in files
    counts = coverage["edge_counts"]
    assert counts[EXACT] == (len(parents) if present else 0)
    assert counts["unresolved"] == (0 if present else len(parents))
    for row in rows:
        path = row["path"]
        assert row["blob"] == oid(files[path])
        if path not in parents:
            assert row["edges"] == []
            continue
        assert row["edges"] == [{
            "kind": "import",
            "span": specifier_span(files[path], SPEC),
            "source_layer": "sheet",
            "target": "path:" + LIGHT if present else None,
            "target_blob": oid(LEAF) if present else None,
            "target_layer": "stage" if present else None,
            "resolution": "exact-relative-tree-path" if present else "unresolved",
            "status": EXACT if present else "unresolved",
            "rule_id": "layer-direction:sheet:stage" if present else None,
        }]
    return {row["path"]: row["edges"] for row in rows}


@pytest.mark.parametrize("binding", ["cue", "type"])
@pytest.mark.parametrize("present", [True, False], ids=["exact", "missing"])
def test_combined_import_never_loses_its_observation(policy, binding, present):
    files = {RISE: source(binding + ", { glow }")}
    if present:
        files[LIGHT] = LEAF
    check_report(files, policy)


@pytest.mark.parametrize(
    "clause",
    [
        "cue, * as lamps",
        "type, { glow }",
        "type, * as lamps",
        "type { glow }",
        "type Lamp",
        "type * as lamps",
        "type",
    ],
)
def test_combined_and_type_only_imports_keep_the_quoted_span(policy, clause):
    data = source(clause)
    check_report({RISE: data, LIGHT: LEAF}, policy)
    span = specifier_span(data, SPEC)
    assert list(edges(data, tsx=False)) == [("import", SPEC, span)]
    assert literal_edges_complete(data, tsx=False, specifiers={span["start_byte"]: SPEC})


@pytest.mark.parametrize("binding", ["cue", "type"])
def test_missing_clause_after_comma_cannot_claim_lexical_coverage(binding):
    data = source(binding + ",")
    assert list(edges(data, tsx=False)) == []
    assert not literal_edges_complete(data, tsx=False, specifiers={})


def check_inherited(before, after, policy):
    result = comparison(before, after, policy)
    assert sorted(
        (row["identity"]["source_path"], row["identity"]["target"],
         row["identity"]["edge_kind"], row["status"],
         row["base_occurrences"], row["head_occurrences"])
        for row in result["differential"]
    ) == [
        (path, "path:" + LIGHT, "import", "inherited", 1, 1)
        for path in (FALL, RISE)
    ]


def test_binding_rename_cannot_resolve_either_parent(policy):
    check_inherited(inventory("cue"), inventory("type"), policy)


@pytest.mark.parametrize("binding", ["cue", "type"])
def test_four_files_count_both_importing_parents(policy, binding):
    check_report(inventory(binding), policy)


@pytest.mark.parametrize("binding", ["cue", "type"])
def test_same_target_in_one_parent_keeps_both_occurrences(policy, binding):
    # A surviving ordinary import could hide the dropped combined import.
    ordinary = source("{ glow as spark }")
    before = {LIGHT: LEAF, RISE: ordinary + source("cue, { glow }")}
    data = ordinary + source(binding + ", { glow }")
    after = {LIGHT: LEAF, RISE: data}
    spans = [specifier_span(data, SPEC, occurrence=i) for i in range(2)]
    assert list(edges(data, tsx=False)) == [("import", SPEC, span) for span in spans]
    (relationship,) = comparison(before, after, policy)["differential"]
    assert relationship["identity"]["source_path"] == RISE
    assert relationship["identity"]["target"] == "path:" + LIGHT
    assert relationship["identity"]["edge_kind"] == "import"
    assert relationship["status"] == "inherited"
    assert relationship["base_occurrences"] == relationship["head_occurrences"] == 2


@pytest.mark.parametrize("seed", range(10))
def test_staging_order_cannot_drop_or_duplicate_a_parent(seed, policy):
    rng = random.Random(seed)
    batch = inventory("type")
    staged = {}
    # Exercise removals, repeated writes and reordering. Finish with one
    # write per path so every history ends at the independent batch fixture.
    actions = [(rng.choice(list(batch)), rng.choice([True, False])) for _ in range(46)]
    actions.extend((path, True) for path in rng.sample(list(batch), 4))
    for path, write in actions:
        if write:
            staged[path] = batch[path]
        else:
            staged.pop(path, None)
        if staged:
            check_report(staged, policy)
    assert staged == batch
    assert check_report(staged, policy) == check_report(batch, policy)
    check_inherited(batch, staged, policy)


DECLARATION = {
    "schema": "factory-layer-direction/1",
    "revision": "r1",
    "layers": [{"id": name, "paths": [name + "/"]} for name in ("stage", "cues")],
}
SOURCES = ("cues/left.ts", "cues/right.ts")
RULE = "layer-direction:cues:stage"


def score(leaf, counts):
    statement = f'import "../{leaf}";\n'.encode()
    return {
        leaf: b"export const bell = 1;\n",
        "cues/rest.ts": b"export {};\n",
        **{path: statement * count for path, count in counts.items()},
    }


def check_evidence(report, leaf, counts):
    findings = report["scanner_snapshot"]["findings"]
    assert len(findings) == sum(n > 0 for n in counts.values())
    observed = Counter()
    for finding in findings:
        source = finding["identity"]["source_path"]
        assert finding["identity"] == {
            "source_path": source, "target": "path:" + leaf,
            "rule_id": RULE, "edge_kind": "import",
        }
        for occurrence in finding["occurrences"]:
            observed[source, occurrence["specifier"], occurrence["span"]["line"]] += 1
    assert observed == Counter(
        (source, "../" + leaf, line)
        for source, n in counts.items() for line in range(1, n + 1)
    )


def check_snapshot(report, leaf, counts):
    check_evidence(report, leaf, counts)
    cov = report["layer_coverage"]
    unsupported = leaf.endswith(".js")
    members = {path: "cues" for path in (*counts, "cues/rest.ts")}
    if not unsupported:
        members[leaf] = "stage"
    rows = cov["files"]
    assert Counter((r["path"], r["layer"]) for r in rows) == Counter(members.items())
    partial = {path for path, n in counts.items() if unsupported and n}
    assert cov["status"] == ("partial" if partial else "static-only")
    assert cov["outside_typescript_files"] == int(unsupported)
    assert cov["file_counts"] == {
        "declared": len(members), "undeclared": 0,
        "partial": len(partial), "static_only": len(members) - len(partial),
    }
    assert {item["path"] for item in cov["partial"]} == partial
    check_edges(cov, leaf, counts, partial)


def check_edges(cov, leaf, counts, partial):
    unsupported = leaf.endswith(".js")
    status = "unknown_target_role" if unsupported else "outward_exact_rule_match"
    assert Counter(cov["edge_counts"]) == Counter({status: sum(counts.values())})
    for row in cov["files"]:
        assert row["status"] == ("partial" if row["path"] in partial else "static-only")
        assert len(row["edges"]) == counts.get(row["path"], 0)
        for edge in row["edges"]:
            assert edge["target"] == "path:" + leaf
            assert edge["status"] == status
            assert edge["target_layer"] == (None if unsupported else "stage")


def check_transition(report, leaf):
    changes = report["differential"]
    assert Counter(report["summary"]) == Counter(row["status"] for row in changes)
    expected = Counter()
    for source in SOURCES:
        if leaf.endswith(".js"):
            expected[source, "path:stage/bell.ts", "coverage_lost", 1, 0] += 1
            expected[source, "path:stage/bell.js", "new", 0, 1] += 1
        else:
            expected[source, "path:stage/bell.ts", "inherited", 1, 1] += 1
    assert Counter(
        (r["identity"]["source_path"], r["identity"]["target"], r["status"],
         r["base_occurrences"], r["head_occurrences"]) for r in changes
    ) == expected
    assert Counter(
        (r["identity"]["source_path"], r["identity"]["target"], r["classification"])
        for r in report["layer_review"]
    ) == Counter(
        (source, target, "candidate_only" if status == "new" else "not_new")
        for source, target, status, _, _ in expected
    )


@pytest.mark.parametrize("leaf", ["stage/bell.ts", "stage/bell.js"])
def test_pinned_history_replays_across_copies(tmp_path, leaf):
    repo = tmp_path / "original"
    init_repo(repo, home=tmp_path)
    counts = dict.fromkeys(SOURCES, 1)
    write_files(repo, score("stage/bell.ts", counts))
    base = commit_all(repo, "first", home=tmp_path)
    (repo / "stage/bell.ts").unlink()
    write_files(repo, score(leaf, counts))
    head = commit_all(repo, "second", home=tmp_path)
    fresh = shutil.copytree(repo, tmp_path / "fresh")
    decl, pin = declaration_file(tmp_path / "layers.json", DECLARATION)
    refusal(cli(repo, tmp_path, base, head, decl, "0" * 64))
    outputs = []
    for path in (repo, repo, fresh):
        result = cli(path, tmp_path, base, head, decl, pin)
        assert result.returncode == 0, result.stderr
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1] == outputs[2]
    report = json.loads(outputs[0])
    assert report["requested"] == {"base": base, "head": head}
    assert report["head"]["layer_coverage"]["declaration_sha256"] == pin
    check_transition(report, leaf)
    check_snapshot(report["base"], "stage/bell.ts", counts)
    check_snapshot(report["head"], leaf, counts)


@pytest.mark.parametrize("seed", range(10))
def test_cue_edits_preserve_membership_and_occurrences(seed):
    rng = random.Random(seed)
    policy = compiled(DECLARATION)
    counts = dict.fromkeys(SOURCES, 1)
    leaf = "stage/bell.ts"
    before = score(leaf, counts)
    for _ in range(50):
        source = rng.choice((*SOURCES, None))
        if source is None:
            leaf = "stage/bell.js" if leaf.endswith(".ts") else "stage/bell.ts"
        else:
            counts[source] = (counts[source] + rng.randint(1, 3)) % 4
        after = score(leaf, counts)
        report = comparison(before, after, policy)
        check_snapshot(report["head"], leaf, counts)
        assert Counter(report["summary"]) == Counter(r["status"] for r in report["differential"])
        before = after


def test_same_layer_javascript_survives_snapshot_validation():
    files = {"cues/bell.js": b"", "cues/left.ts": b'import "./bell.js";\n'}
    head = comparison(files, files, compiled(DECLARATION))["head"]
    assert head["scanner_snapshot"]["findings"] == []
    (row,) = head["layer_coverage"]["files"]
    assert row["status"] == "partial"
    (edge,) = row["edges"]
    assert edge["status"] == "unknown_target_role"
    assert edge["target_layer"] is None


def comparison_calls(extra_layers, occurrences):
    # Extra inner layers cannot change which rules apply to cues.
    layers = DECLARATION["layers"] + [
        {"id": f"band{i}", "paths": [f"band{i}/"]} for i in range(extra_layers)
    ]
    policy = compiled({**DECLARATION, "layers": layers})
    files = {f"stage/n{i}.js": b"" for i in range(64)}
    files[SOURCES[0]] = "".join(
        f'import "../stage/n{i}.js";\n' for i in range(occurrences)
    ).encode()
    base = snapshot("base", files, policy)
    head = snapshot("head", files, policy)
    ids = {path: entry[0] for path, entry in blobs(files)[0].items()}
    with cProfile.Profile() as profile:
        report = compare_layers(base, head, {"base": ids, "head": ids}, policy)
    assert len(report["head"]["scanner_snapshot"]["findings"]) == occurrences
    return sum(stat.callcount for stat in profile.getstats())


def test_policy_traversals_do_not_scale_with_unsupported_imports():
    # Subtract fixed policy work. Allow small bookkeeping differences, but
    # rescanning 120 rules per occurrence would dwarf the two-layer increment.
    small = comparison_calls(0, 64) - comparison_calls(0, 1)
    large = comparison_calls(14, 64) - comparison_calls(14, 1)
    assert 0 < large <= small * 1.1
