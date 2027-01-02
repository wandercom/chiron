"""U-chiron-3488-1 regression, docs/REFACTOR-CANDIDATE.md, Inputs and evidence.

Project resolution precludes a certified closure. Literal imports still count
even when a resolver might redirect them. All source bytes are inert fixtures.
"""

import json
import os
import subprocess
import sys
from copy import deepcopy
from hashlib import sha1, sha256
from pathlib import Path
from random import Random

import pytest

from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.refactor_scan import architecture
from tests.arch_scan_support import commit_all, git_text, init_repo, specifier_span, write_files

INK = "box/ink.ts"
SHEET, LINE, SORT, GLYPH = "box/sheet.ts", "box/line.ts", "box/sort.ts", "set/glyph.ts"
TS, JS = "box/vite.config.ts", "box/vite.config.js"
SET_CONFIG = "set/vite.config.ts"
EXTENSIONS = b'export default { resolve: { extensions: [".ts"] } };'
ALIAS = b'export default { resolve: { alias: { "./line": "../set/glyph.ts" } } };'
GAP = "unvalidated-consumer-or-config"
CONFIGS = {
    TS: EXTENSIONS,
    "box/vite.config.mts": EXTENSIONS,
    "box/vite.config.cts": EXTENSIONS,
    JS: EXTENSIONS,
    # Presence matters even when the file shares the entrypoint's blob and has no resolve key.
    "box/sub/vite.config.ts": b"export {};",
}
RESOLVER_PATHS = CONFIGS.keys() | {SET_CONFIG}


def _policy(entrypoint):
    paths = ["box/"]
    rules = []
    if entrypoint == SHEET:
        paths.append("set/")
        rules.append({
            "id": "set-to-box", "kind": "forbidden-dependency",
            "from": ["set/"], "to": ["box/"], "to_packages": [],
        })
    return {
        "owners": [{"prefix": path, "owner": path.rstrip("/")} for path in paths],
        "architecture": {"schema": "factory-arch-policy/1", "revision": "r1", "rules": rules},
        "reachability": {
            "disposition": "report-only", "paths": paths, "entrypoints": [entrypoint],
            "resolver": "literal-relative-accepted-arch-lexer",
            "public_external_entrypoints": "none",
        },
    }


def _snapshot(files):
    # Synthetic identities depend on content, independently of insertion order.
    objects = {path: sha1(data).hexdigest() for path, data in files.items()}
    tree = sha1(json.dumps(objects, sort_keys=True).encode()).hexdigest()
    return ObjectSnapshot(
        commit=sha1(tree.encode()).hexdigest(), tree=tree, modes=dict.fromkeys(files, "100644"),
        objects=objects, contents={objects[path]: data for path, data in files.items()},
    )


def _scan(base, head, entrypoint=SHEET, *, with_reachability=True):
    before = _snapshot(base)
    policy = {**_policy(entrypoint), "effective_merge_base": before.commit}
    if not with_reachability:
        del policy["reachability"]
    return architecture(before.commit, before, _snapshot(head), policy)


def _assert_lexical_unchanged(report, base, head, entrypoint):
    # Requesting the optional closure cannot change the lexical evidence on the same objects.
    lexical = _scan(base, head, entrypoint, with_reachability=False)
    assert report["architecture"] == lexical["architecture"]
    assert report["owner_drift"] == lexical["owner_drift"]


def _assert_unknown(reach, base, head, entrypoint=SHEET):
    assert reach["disposition"] == "report-only"
    assert reach["status"] == "unknown"
    assert "gained" not in reach
    assert "lost" not in reach
    for label, files in (("base", base), ("head", head)):
        side = reach["snapshots"][label]
        assert side["reasons"] == ([GAP] if files.keys() & RESOLVER_PATHS else []), label
        assert [root["path"] for root in side["entrypoints"]] == [entrypoint]
        # JavaScript contributes a coverage gap but is outside the TypeScript inventory.
        assert sorted(n["path"] for n in side["nodes"]) == sorted(files.keys() - {JS})
        for node in side["nodes"]:
            assert node["status"] == "unknown", (label, node["path"])
            assert "witness" not in node, (label, node["path"])


def _assert_certified_side(side, files, entrypoint, reachable):
    assert side["reasons"] == []
    assert sorted(n["path"] for n in side["nodes"]) == sorted(files)
    root, = side["entrypoints"]
    assert root["path"] == entrypoint
    edges = {edge["id"]: edge for edge in side["edges"]}
    assert len(edges) == len(side["edges"])
    for node in side["nodes"]:
        path = node["path"]
        if path not in reachable:
            assert node["status"] == "unreachable-within-certified-scope"
            assert "witness" not in node
            continue
        assert node["status"] == "reachable"
        witness = node["witness"]
        assert witness["entrypoint_id"] == root["id"]
        if path == entrypoint:
            assert witness["edge_id"] is None
        else:
            edge = edges[witness["edge_id"]]
            assert edge["target"]["path"] == path
            assert edge["source"]["path"] in reachable


@pytest.mark.parametrize("config", CONFIGS)
@pytest.mark.parametrize("sides", ["head", "base", "both"])
def test_resolver_gap_is_local_but_withholds_both_classifications(config, sides):
    """A head-only check misses removals. Checking only changed files misses a retained config."""
    clean = {INK: b"export {};"}
    base = clean if sides == "head" else {**clean, config: CONFIGS[config]}
    head = clean if sides == "base" else {**clean, config: CONFIGS[config]}
    report = _scan(base, head, INK)
    _assert_lexical_unchanged(report, base, head, INK)
    assert report["owner_drift"]["status"] == "no-new-findings"
    assert report["owner_drift"]["findings"] == []
    assert report["owner_drift"]["reasons"] == []
    summary = report["architecture"]["summary"]
    assert summary["new"] == summary["inherited"] == sum(summary.values()) == 0
    reach = report["reachability"]
    assert reach["snapshots"]["base"]["edges"] == reach["snapshots"]["head"]["edges"] == []
    _assert_unknown(reach, base, head, INK)


@pytest.mark.parametrize(("before", "after"), [(JS, TS), (TS, JS)], ids=["js-to-ts", "ts-to-js"])
def test_resolver_rename_preserves_the_gap_on_each_side(before, after):
    """JavaScript alone forces unknown, which can conceal the missing TypeScript reason."""
    base = {INK: b"export {};", before: EXTENSIONS}
    head = {INK: b"export {};", after: EXTENSIONS}
    report = _scan(base, head, INK)
    _assert_lexical_unchanged(report, base, head, INK)
    _assert_unknown(report["reachability"], base, head, INK)


@pytest.mark.parametrize(
    "extra",
    [{}, {"box/options.ts": EXTENSIONS}, {"box/options.ts": ALIAS}],
    ids=["entrypoint-only", "extensions", "alias"],
)
def test_clean_box_is_certified_even_with_the_same_bytes_in_an_ordinary_module(extra):
    """A blanket ban on TypeScript files or a search for 'resolve' would lose this proof."""
    base = {INK: b"export {};"}
    head = base | extra
    reach = _scan(base, head, INK)["reachability"]
    assert reach["status"] == "complete" and reach["disposition"] == "report-only"
    assert reach["gained"] == reach["lost"] == []
    assert reach["snapshots"]["base"]["edges"] == reach["snapshots"]["head"]["edges"] == []
    _assert_certified_side(reach["snapshots"]["base"], base, INK, {INK})
    _assert_certified_side(reach["snapshots"]["head"], head, INK, {INK})


# The two paths to sort run through line and glyph. Only set -> box is forbidden.
DIAMOND = {
    SHEET: b'import "../set/glyph";\nimport "./line";\n',
    LINE: b'import "./sort";\n',
    GLYPH: b'import "../box/sort";\n',
    SORT: b"export {};\n",
}
REVERSE = {
    SHEET: b'import "./line";\n',
    GLYPH: b'import "../box/sort";\nimport "../box/sheet";\n',
}


def _assert_new_import(drift, source, data, specifier, target):
    assert drift["status"] == "owner-drift"
    assert drift["reasons"] == []
    finding, = drift["findings"]
    assert finding["status"] == "new"
    assert finding["rule_id"] == "set-to-box" and finding["edge_kind"] == "import"
    assert (finding["source_owner"], finding["target_owner"]) == ("set", "box")
    assert finding["base"]["occurrences"] == []
    assert finding["base"]["scanner_count"] == 0
    head = finding["head"]
    assert head["source"]["path"] == source
    assert head["target"]["path"] == target
    assert head["scanner_count"] == 1
    occurrence, = head["occurrences"]
    assert occurrence["path"] == source
    span = specifier_span(data, specifier)
    assert occurrence["span"] == span
    literal = data[span["start_byte"]:span["end_byte"]]
    assert occurrence["span_sha256"] == "sha256:" + sha256(literal).hexdigest()


def _assert_lexical(report, base_reversed, head_reversed):
    # glyph -> sort is always inherited. Only glyph -> sheet can enter or leave the rule.
    summary = report["architecture"]["summary"]
    new = head_reversed and not base_reversed
    assert summary["inherited"] == 1 + int(base_reversed and head_reversed)
    assert summary["new"] == int(new)
    assert summary["resolved"] == int(base_reversed and not head_reversed)
    assert sum(summary.values()) == 1 + int(base_reversed or head_reversed)
    drift = report["owner_drift"]
    if new:
        _assert_new_import(drift, GLYPH, REVERSE[GLYPH], "../box/sheet", SHEET)
    else:
        assert drift["status"] == "no-new-findings"
        assert drift["reasons"] == []
        assert drift["findings"] == []


def _assert_diamond(report, base, head):
    before, after = (files[SHEET] == REVERSE[SHEET] for files in (base, head))
    _assert_lexical(report, before, after)
    reach = report["reachability"]
    for label, flipped in (("base", before), ("head", after)):
        edges = reach["snapshots"][label]["edges"]
        expected = [(SHEET, LINE), (LINE, SORT), (GLYPH, SORT)]
        expected.append((GLYPH, SHEET) if flipped else (SHEET, GLYPH))
        assert all(edge["kind"] == "import" for edge in edges)
        assert sorted((e["source"]["path"], e["target"]["path"]) for e in edges) == sorted(expected)

    if RESOLVER_PATHS & (base.keys() | head.keys()):
        _assert_unknown(reach, base, head)
        return

    assert reach["status"] == "complete" and reach["disposition"] == "report-only"
    assert reach["lost"] == ([GLYPH] if after and not before else [])
    assert reach["gained"] == ([GLYPH] if before and not after else [])
    for label, flipped in (("base", before), ("head", after)):
        reachable = {SHEET, LINE, SORT} if flipped else set(DIAMOND)
        _assert_certified_side(reach["snapshots"][label], DIAMOND, SHEET, reachable)


@pytest.mark.parametrize(
    ("before", "after"),
    [pytest.param({}, REVERSE, id="reverse"), pytest.param(REVERSE, {}, id="restore")],
)
@pytest.mark.parametrize("sides", ["clean", "base", "head", "both"])
def test_reverse_sheet_to_glyph_preserves_sort_and_literal_violations(sides, before, after):
    """An alias makes both glyph loss and gain unsound. The literal violation still changes."""
    alias = {TS: ALIAS}
    base = DIAMOND | before | (alias if sides in ("base", "both") else {})
    head = DIAMOND | after | (alias if sides in ("head", "both") else {})
    report = _scan(base, head)
    _assert_lexical_unchanged(report, base, head, SHEET)
    _assert_diamond(report, base, head)


def test_resolver_module_retains_its_own_forbidden_import():
    """Dropping the config from the scan would hide its new set-to-box dependency."""
    data = b'import "../box/sort";\n' + EXTENSIONS
    head = DIAMOND | {SET_CONFIG: data}
    report = _scan(DIAMOND, head)
    _assert_lexical_unchanged(report, DIAMOND, head, SHEET)
    summary = report["architecture"]["summary"]
    assert summary["inherited"] == summary["new"] == 1
    assert sum(summary.values()) == 2
    _assert_new_import(report["owner_drift"], SET_CONFIG, data, "../box/sort", SORT)
    reach = report["reachability"]
    edges = reach["snapshots"]["head"]["edges"]
    config_edge, = [edge for edge in edges if edge["source"]["path"] == SET_CONFIG]
    assert (config_edge["kind"], config_edge["target"]["path"]) == ("import", SORT)
    _assert_unknown(reach, DIAMOND, head)


@pytest.mark.parametrize("config", [TS, JS])
@pytest.mark.parametrize("alias_first", [True, False], ids=["alias-first", "reversal-first"])
def test_staged_alias_and_reversal_match_batch_insertion(config, alias_first):
    """Neither insertion order may hide the config or change a previously returned report."""
    alias = {config: ALIAS}
    first, second = (alias, REVERSE) if alias_first else (REVERSE, alias)
    staged = DIAMOND | first
    previous = _scan(DIAMOND, staged)
    _assert_diamond(previous, DIAMOND, staged)
    saved = deepcopy(previous)
    final = staged | second
    # The second edit has a different merge base. Reversal first makes the violation inherited.
    _assert_diamond(_scan(staged, final), staged, final)
    current = _scan(DIAMOND, final)
    batch = {**alias, **DIAMOND, **REVERSE}
    _assert_diamond(current, DIAMOND, batch)
    assert current == _scan(DIAMOND, batch)
    assert previous == saved


def _edits(seed):
    rng = Random(seed)
    base = DIAMOND.copy()
    for _ in range(50):
        head = base.copy()
        action = rng.choice(("install", "remove", "reverse", "reorder", "replace"))
        if action == "reverse":
            head.update(DIAMOND if head[SHEET] == REVERSE[SHEET] else REVERSE)
        elif action == "reorder":
            head = dict(rng.sample(list(head.items()), len(head)))
        else:
            if action in ("remove", "replace"):
                for config in CONFIGS:
                    head.pop(config, None)
            if action in ("install", "replace"):
                config = rng.choice(tuple(CONFIGS))
                head[config] = rng.choice((CONFIGS[config], ALIAS))
        yield action, base, head
        base = head


@pytest.mark.parametrize("seed", range(10))
def test_each_resolver_edit_matches_a_fresh_batch(seed):
    """A stale gap after removal or a stale witness after insertion fails at its first prefix."""
    for step, (action, base, head) in enumerate(_edits(seed), 1):
        try:
            current = _scan(base, head)
            _assert_diamond(current, base, head)
            batch = _scan(dict(sorted(base.items())), dict(sorted(head.items())))
            assert current == batch
        except AssertionError as failure:
            failure.add_note(f"seed={seed} step={step} action={action}")
            raise


def _cli(home, *args):
    return subprocess.run(
        [sys.executable, "-B", "-P", "-m", "factory_runtime.cli", *args],
        cwd=home, capture_output=True, text=True, timeout=10,
        env={
            "PATH": os.environ["PATH"], "HOME": str(home),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
    )


def _digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + sha256(canonical).hexdigest()


def _plan_request(tmp_path, config, reverse):
    repo = tmp_path / "target"
    init_repo(repo, home=tmp_path)
    marker = json.dumps(str(tmp_path / "executed"))
    probe = f'open({marker}, "w").close()\n'
    tool = "tools/check.py"
    write_files(repo, {**DIAMOND, tool: probe + "def check(value):\n    return True\n"})
    base = commit_all(repo, "diamond", home=tmp_path)
    branch = (
        "def check(value):\n    if value:\n        return True\n    else:\n        return False\n"
    )
    # Importing a filesystem API would introduce a second, unrelated coverage gap.
    config_probe = b'process.stdout.write("config ran");\nthrow new Error("config ran");\n'
    files = DIAMOND | (REVERSE if reverse else {}) | {config: config_probe + ALIAS}
    write_files(repo, {**files, tool: probe + branch})
    head = commit_all(repo, "resolver", home=tmp_path)

    pins = ["--repo", str(repo), "--base", base, "--head", head, "--path", tool]
    scan = _cli(tmp_path, "advisory-scan", *pins)
    assert scan.returncode == 0, scan.stderr
    patch, = json.loads(scan.stdout)["patch_candidates"]
    policy = _policy(SHEET)
    policy["owners"].append({"prefix": "tools/", "owner": "tools"})
    policy.update(
        schema="factory-owner-refactor/1", revision="r1", repo="press", effective_merge_base=base,
        refactors=[{"owner": "tools", "kind": "simplify-boolean-return",
                    "paths": [tool], "max_changed_lines": 5}],
    )
    path = tmp_path / "policy.json"
    data = json.dumps(policy).encode()
    path.write_bytes(data)
    request = [
        "refactor-candidate", *pins, "--repo-id", "press",
        "--ref", git_text(repo, ["symbolic-ref", "HEAD"], home=tmp_path),
        "--expect-merge-base", base, "--expect-patch", patch["digest"],
        "--owner-policy", str(path), "--owner-policy-sha256", sha256(data).hexdigest(),
    ]
    return repo, files, request


def _worktree(repo):
    # A clean Git status alone would miss rewriting a file with the same contents.
    return {
        path.relative_to(repo): (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns)
        for path in repo.rglob("*")
        if ".git" not in path.relative_to(repo).parts and path.is_file()
    }


@pytest.mark.parametrize("config", [JS, TS])
@pytest.mark.parametrize("reverse", [False, True], ids=["plan", "refusal"])
def test_unknown_is_report_only_and_does_not_override_owner_drift(tmp_path, config, reverse):
    """Unknown alone must allow a plan. A new forbidden import must still refuse with a reason."""
    repo, files, request = _plan_request(tmp_path, config, reverse)
    before = _worktree(repo)
    result = _cli(tmp_path, *request)
    assert result.returncode == (2 if reverse else 0), result.stderr
    assert "config ran" not in result.stderr
    assert not (tmp_path / "executed").exists()
    assert _worktree(repo) == before
    packet = json.loads(result.stdout)
    assert "patch" not in packet and "verification" not in packet
    if reverse:
        assert result.stderr.strip()
        assert packet["status"] == "refused" and packet["reason"] == "owner-drift"
        assert "plan" not in packet
    else:
        assert packet["status"] == "plan"
        assert packet["plan_digest"] == _digest(packet["plan"])
        assert packet["plan"]["evidence_digest"] == _digest(packet["evidence"])
    _assert_diamond(packet["evidence"], DIAMOND, files)
