"""U-chiron-1411-1 regression tests for point-in-time functional-core evidence.

docs/ARCH-SCAN.md defines coverage. Each supplied import contributes one
occurrence, and only a missing target in these fixtures lacks coverage.
"""

from copy import deepcopy
from random import Random

import pytest

from factory_core.arch_functional_core import CoreEvidence

SPINE = "src/core/spine.ts"
FOLD = "src/core/fold.ts"
THREAD = "src/core/thread.ts"
PATHS = (SPINE, FOLD, THREAD)
SPELLINGS = ("./spine", "./spine.js")


def collector(paths=PATHS):
    entries = {path: (str(PATHS.index(path) + 1) * 40, 2048) for path in paths}
    policy = {
        "schema": "factory-arch-policy/2",
        "sha256": "a" * 64,
        "revision": "r1",
        "rules": [{
            "id": "boundary", "kind": "forbidden-dependency",
            "from": ["src/core/"], "to": ["src/effects/"], "to_packages": [],
        }],
        "functional_core": {"rule_id": "boundary", "shell": ["src/shell/"]},
    }
    return CoreEvidence(entries, policy, (".ts",))


def span(line, specifier):
    start = (line - 1) * 32 + 7
    return {"start_byte": start, "end_byte": start + len(specifier) + 2,
            "line": line, "column": 8}


def observe(evidence, line, path, specifier):
    target = None if specifier == "./missing" else "path:" + SPINE
    evidence.observe(path, "import", specifier, span(line, specifier), target)


def batch(actions):
    evidence = collector()
    for action in actions:
        observe(evidence, *action)
    return evidence.report([])


def check_report(report, actions, paths=PATHS):
    missing = sum(spec == "./missing" for _, _, spec in actions)
    assert report["status"] == ("partial" if missing else "static-only")
    assert report["edge_counts"] == {
        "declared_core": len(actions) - missing, "unresolved": missing,
        "effect_dependency": 0, "undeclared_target": 0, "ambiguous_source": 0,
    }
    assert [row["path"] for row in report["files"]] == sorted(paths)
    for row in report["files"]:
        expected = [
            {"kind": "import", "specifier": spec, "span": span(line, spec),
             "target": "path:" + SPINE if spec in SPELLINGS else None,
             "status": "declared_core" if spec in SPELLINGS else "unresolved"}
            for line, source, spec in actions if source == row["path"]
        ]
        assert row["classification"] == "core"
        assert row["edges"] == expected
        partial = any(edge["target"] is None for edge in expected)
        assert row["status"] == ("partial" if partial else "static-only")


def test_missing_import_cannot_rewrite_retained_report():
    evidence = collector()
    retained = evidence.report([])
    check_report(retained, [])
    original = deepcopy(retained)
    observe(evidence, 1, FOLD, "./missing")
    assert retained == original
    check_report(retained, [])


def test_fresh_partial_report_is_stable_across_reads():
    evidence = collector()
    action = (1, FOLD, "./missing")
    observe(evidence, *action)
    first = evidence.report([])
    check_report(first, [action])
    second = evidence.report([])
    check_report(second, [action])
    assert first == second


def test_empty_group_has_no_files_or_occurrences():
    check_report(collector(()).report([]), [], paths=())


@pytest.mark.parametrize("order", [SPELLINGS, SPELLINGS[::-1]])
def test_both_spellings_count_in_either_insertion_order(order):
    actions = [(SPELLINGS.index(spec) + 1, FOLD, spec) for spec in order]
    staged = collector(PATHS[::-1])
    observe(staged, *actions[0])
    first = staged.report([])
    observe(staged, *actions[1])
    current = staged.report([])
    check_report(current, actions)
    assert current == batch(actions)
    check_report(first, actions[:1])


@pytest.mark.parametrize("seed", range(10))
def test_each_prefix_matches_batch_and_preserves_history(seed):
    rng = Random(seed)
    staged = collector()
    actions = []
    history = []
    changed = []
    for step in range(1, 51):
        action = (step, rng.choice((FOLD, THREAD)), rng.choice((*SPELLINGS, "./missing")))
        actions.append(action)
        observe(staged, *action)
        current = staged.report([])
        expected = batch(actions)
        check_report(current, actions)
        assert current == expected, (seed, step)
        # Finish all 50 comparisons even when the base rewrites older reports.
        for previous, (saved, original) in enumerate(history, 1):
            if saved != original:
                changed.append((previous, step))
                break
        history.append((current, expected))
    assert not changed, (seed, "retained step and first later change", changed[:1])
