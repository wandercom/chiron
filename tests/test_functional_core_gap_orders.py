"""U-chiron-1527-1 regression tests for snapshot-local coverage gaps.

Per docs/ARCH-SCAN.md, only current gaps and unresolved imports lack
coverage here. Each import contributes one occurrence, even for aliases.
"""

from copy import deepcopy
from random import Random

import pytest

from factory_core.arch_functional_core import CoreEvidence

BOARDS, FOLDS, LINEN = PATHS = ("bind/boards.ts", "bind/folds.ts", "bind/linen.ts")
SPELLINGS = ("./linen", "./linen.js")
MISSING = "./missing"


def collector(paths=PATHS):
    entries = {path: (str(i) * 40, 2048) for i, path in enumerate(paths, 1)}
    policy = {
        "schema": "factory-arch-policy/2",
        "sha256": "a" * 64,
        "revision": "r1",
        "rules": [{
            "id": "boundary", "kind": "forbidden-dependency",
            "from": ["bind/"], "to": ["effects/"], "to_packages": [],
        }],
        "functional_core": {"rule_id": "boundary", "shell": ["shell/"]},
    }
    return CoreEvidence(entries, policy, (".ts",))


def gaps(*paths):
    return [
        {"path": path, "blob": str(PATHS.index(path) + 1) * 40,
         "reason": "undecodable", "span": None}
        for path in paths
    ]


def span(line, spec):
    start = 32 * (line - 1) + 7
    return {"line": line, "column": 8, "start_byte": start, "end_byte": start + len(spec) + 2}


def observe(evidence, line, source, spec):
    target = None if spec == MISSING else "path:" + LINEN
    evidence.observe(source, "import", spec, span(line, spec), target)


def check_snapshot(report, imports=(), temporary=(), paths=PATHS):
    partial = set(temporary)
    edges = {path: [] for path in paths}
    unresolved = 0
    for line, source, spec in imports:
        if spec == MISSING:
            partial.add(source)
            unresolved += 1
        edges[source].append({
            "kind": "import", "specifier": spec, "span": span(line, spec),
            "target": "path:" + LINEN if spec in SPELLINGS else None,
            "status": "declared_core" if spec in SPELLINGS else "unresolved",
        })

    assert report["status"] == ("partial" if partial else "static-only")
    assert report["edge_counts"] == {
        "declared_core": len(imports) - unresolved, "unresolved": unresolved,
        "ambiguous_source": 0, "effect_dependency": 0, "undeclared_target": 0,
    }
    assert [row["path"] for row in report["files"]] == sorted(paths)
    for row in report["files"]:
        assert row["classification"] == "core"
        assert row["status"] == ("partial" if row["path"] in partial else "static-only")
        assert row["edges"] == edges[row["path"]]


def fresh_report(imports, temporary=()):
    fresh = collector()
    for item in imports:
        observe(fresh, *item)
    report = fresh.report(gaps(*temporary))
    check_snapshot(report, imports, temporary)
    return report


def test_linen_gap_expires_without_observations():
    evidence = collector()
    first = evidence.report(gaps(LINEN))
    check_snapshot(first, temporary=(LINEN,))
    saved = deepcopy(first)
    current = evidence.report([])
    assert first == saved
    assert current == fresh_report([])


def test_ordinary_reads_preserve_declared_import():
    evidence = collector()
    item = (1, BOARDS, "./linen")
    observe(evidence, *item)
    first = evidence.report([])
    check_snapshot(first, [item])
    assert evidence.report([]) == first == fresh_report([item])


def test_unresolved_import_stays_partial_after_overlapping_gap():
    evidence = collector()
    item = (1, FOLDS, MISSING)
    observe(evidence, *item)
    check_snapshot(evidence.report(gaps(FOLDS)), [item], (FOLDS,))
    assert evidence.report([]) == fresh_report([item])


def test_empty_group_has_no_partial_files_or_occurrences():
    evidence = collector(())
    check_snapshot(evidence.report([]), paths=())
    check_snapshot(evidence.report([]), paths=())


@pytest.mark.parametrize("order", [SPELLINGS, SPELLINGS[::-1]])
def test_gap_between_spellings_expires_and_both_occurrences_survive(order):
    evidence = collector()
    imports = [(line, BOARDS, spec) for line, spec in enumerate(order, 1)]
    observe(evidence, *imports[0])
    retained = evidence.report(gaps(LINEN))
    expected = fresh_report(imports[:1], (LINEN,))
    assert retained == expected
    observe(evidence, *imports[1])
    current = evidence.report([])
    assert retained == expected
    assert current == fresh_report(imports)


@pytest.mark.parametrize("seed", range(10))
def test_no_gap_leaks_or_rewrites_history_at_any_step(seed):
    rng = Random(seed)
    staged = collector()
    imports = []
    history = []
    mismatches = []
    for step in range(1, 51):
        temporary = ()
        action = rng.choice(("observe", "observe", "gap", "read"))
        if action == "observe":
            item = (step, rng.choice((BOARDS, FOLDS)), rng.choice((*SPELLINGS, MISSING)))
            imports.append(item)
            observe(staged, *item)
        elif action == "gap":
            temporary = rng.sample(PATHS, rng.randint(1, len(PATHS)))

        current = staged.report(gaps(*temporary))
        expected = fresh_report(imports, temporary)
        # Keep exercising later reads even if an earlier gap already leaked.
        if current != expected:
            mismatches.append(("fresh mismatch", step, temporary))
        for previous, (report, saved) in enumerate(history, 1):
            if report != saved:
                mismatches.append(("rewritten snapshot", previous, step))
                break
        history.append((current, deepcopy(current)))
    assert not mismatches, (seed, mismatches[:3])
