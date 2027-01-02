"""One exact destination cannot explain two disappearing copies of an edge."""

from __future__ import annotations

import random
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.arch_scan_support import (
    REPO_ROOT,
    assert_refusal,
    assert_summary_counts,
    blob_id,
    commit_all,
    default_policy_obj,
    delete_paths,
    identity,
    init_repo,
    parse_report,
    run_scan,
    scanner_env,
    write_files,
    write_policy,
)

IMPORT = 'import "pollen";\n'
EDIT = IMPORT + "// dry\n"
ANCHOR = ".rule-review/rules/plots.json"
RULE = {
    "id": "no-pollen",
    "kind": "forbidden-dependency",
    "from": ["plots/"],
    "to_packages": ["pollen"],
}
A = "plots/wet/a.ts"
B = "plots/wet/b.ts"
C = "plots/wet/c.ts"
X = "plots/dry/a.ts"
Y = "plots/dry/b.ts"
Z = "plots/dry/c.ts"
Row = tuple[str, int, int, str | None]


def _history(
    home: Path, old: list[str] | dict[str, str], new: dict[str, str]
) -> dict[str, Any]:
    repo = home / "garden"
    init_repo(repo, home=home)
    policy, pin = write_policy(home / "policy.json", default_policy_obj(rules=[RULE]))
    sources = dict.fromkeys(old, IMPORT) if isinstance(old, list) else old
    write_files(repo, {ANCHOR: policy.read_bytes(), **sources})
    base = commit_all(repo, "wet", home=home)
    delete_paths(repo, list(sources))
    write_files(repo, new)
    head = commit_all(repo, "dry", home=home)
    return dict(repo=repo, home=home, base=base, head=head, policy=policy, policy_sha256=pin)


@pytest.fixture
def minimized(tmp_path: Path) -> dict[str, Any]:
    return _history(tmp_path, [A, B], {X: EDIT, Y: IMPORT})


def _check(history: dict[str, Any], expected: dict[str, Row]) -> None:
    report = parse_report(run_scan(**history))
    assert report["schema"] == "factory-arch-scan/1"
    assert report["requested"] == {"base": history["base"], "head": history["head"]}
    assert_summary_counts(report)
    rows = report["differential"]
    assert len(rows) == len(expected)
    actual = {}
    for row in rows:
        path = row["identity"]["source_path"]
        assert row["identity"] == identity(
            source_path=path, rule_id="no-pollen", target="package:pollen", edge_kind="import"
        )
        assert row["renamed_to"] is None
        actual[path] = (
            row["status"], row["base_occurrences"], row["head_occurrences"], row["renamed_from"]
        )
    for side, index in (("base", 1), ("head", 2)):
        snapshot = report["snapshots"][side]
        assert snapshot["commit"] == history[side]
        paths = [
            finding["identity"]["source_path"]
            for finding in snapshot["findings"]
            for _ in finding["occurrences"]
        ]
        expected_paths = [
            (row[3] or path) if side == "base" else path
            for path, row in expected.items()
            for _ in range(row[index])
        ]
        assert sorted(paths) == sorted(expected_paths)
    assert actual == expected


def _ambiguous(old: list[str], new: list[str]) -> dict[str, Row]:
    return {
        **dict.fromkeys(old, ("rename_ambiguous", 1, 0, None)),
        **dict.fromkeys(new, ("rename_ambiguous", 0, 1, None)),
    }


def test_two_sources_one_exact(minimized: dict[str, Any]) -> None:
    """Calling dry/a.ts new would lose the second possible continuation."""
    _check(minimized, _ambiguous([A, B], [X, Y]))


def test_three_sources_two_exact(tmp_path: Path) -> None:
    """Even two exact destinations leave a third copy unaccounted for."""
    old = [A, B, C]
    history = _history(tmp_path, old, {X: IMPORT, Y: EDIT, Z: IMPORT})
    _check(history, _ambiguous(old, [X, Y, Z]))


def test_independent_exact_move_keeps_its_origin(tmp_path: Path) -> None:
    """Ambiguity between a and b must not swallow the unique exact c rename."""
    distinct = IMPORT + "// perennial\n"
    history = _history(
        tmp_path, {A: IMPORT, B: IMPORT, C: distinct}, {X: EDIT, Y: IMPORT, Z: distinct}
    )
    _check(history, {**_ambiguous([A, B], [X, Y]), Z: ("inherited", 1, 1, C)})


def test_surplus_destination_can_be_the_edited_copy(tmp_path: Path) -> None:
    """Neither identical arrival can be assigned exclusively to c."""
    history = _history(
        tmp_path, {A: IMPORT, B: IMPORT, C: EDIT}, {X: EDIT, Y: IMPORT, Z: EDIT}
    )
    _check(history, _ambiguous([A, B, C], [X, Y, Z]))


@pytest.mark.parametrize("seed", range(10))
def test_balanced_moves_keep_every_identity(tmp_path: Path, seed: int) -> None:
    """Changing path order or editing several copies must neither drop nor reuse a match."""
    rng = random.Random(seed)
    count = rng.randint(3, 7)
    old = [f"plots/wet/{i}.ts" for i in rng.sample(range(100), count)]
    new = [f"plots/dry/{i}.ts" for i in rng.sample(range(100), count)]
    edited = rng.sample(new, rng.randint(1, count - 1))
    files = dict.fromkeys(new, IMPORT)
    files.update({path: IMPORT + f"// dry {i}\n" for i, path in enumerate(edited)})
    _check(_history(tmp_path, old, files), _ambiguous(old, new))


def test_zero_sources(tmp_path: Path) -> None:
    """An edit-shaped addition with no ancestor cannot be ambiguous."""
    _check(_history(tmp_path, [], {X: EDIT}), {X: ("new", 0, 1, None)})


def test_one_edited_source(tmp_path: Path) -> None:
    """An edit alone must not split into resolved and new."""
    _check(_history(tmp_path, [A], {X: EDIT}), _ambiguous([A], [X]))


def test_unique_exact_move(tmp_path: Path) -> None:
    """A unique exact move must keep its original path and both counts."""
    _check(_history(tmp_path, [A], {Y: IMPORT}), {Y: ("inherited", 1, 1, A)})


def test_exact_move_and_extra_edit(tmp_path: Path) -> None:
    """Reusing the only source would hide a real addition."""
    _check(
        _history(tmp_path, [A], {X: EDIT, Y: IMPORT}),
        {Y: ("inherited", 1, 1, A), X: ("new", 0, 1, None)},
    )


def test_two_exact_destinations_and_extra_edit(tmp_path: Path) -> None:
    """Duplicate origins alone do not make an extra edited file ambiguous."""
    history = _history(tmp_path, [A, B], {X: IMPORT, Y: IMPORT, Z: EDIT})
    _check(history, {**_ambiguous([A, B], [X, Y]), Z: ("new", 0, 1, None)})


def test_bad_pin_refuses_without_report(minimized: dict[str, Any]) -> None:
    """A mismatched policy must not deliver a usable differential."""
    assert_refusal(run_scan(**{**minimized, "policy_sha256": "0" * 64}), "policy-digest-mismatch")


def test_review_keeps_all_four_observations_uncertain(minimized: dict[str, Any]) -> None:
    """Promotion to a finding or silent omission both misrepresent the edited path."""
    repo, base, home = minimized["repo"], minimized["base"], minimized["home"]
    pin = minimized["policy_sha256"]
    command = [
        sys.executable, "-m", "factory_runtime.cli", "review-scan", "--mode", "pr",
        "--repo", str(repo), "--repo-id", "garden", "--path", "plots",
        "--base", base, "--expect-merge-base", base, "--head", minimized["head"],
        "--policy", str(minimized["policy"]), "--policy-sha256", pin,
        "--anchor-path", ANCHOR, "--anchor-blob", blob_id(repo, base, ANCHOR, home=home),
        "--anchor-sha256", pin,
    ]
    proc = subprocess.run(
        command, cwd=REPO_ROOT, env=scanner_env(home), capture_output=True, text=True, timeout=15
    )
    packet = parse_report(proc)
    assert packet["schema"] == "factory-review-scan/1"
    lens = packet["lenses"]["architecture"]
    assert lens["findings"] == []
    assert lens["omitted_findings"] == 0
    assert len(lens["uncertain"]) == 4
    evidence = []
    for row in lens["uncertain"]:
        assert row["reason"] == "rename-ambiguous"
        assert row["rule_id"] == "no-pollen"
        assert row["edge_kind"] == "import"
        assert row["base"]["count"] + row["head"]["count"] == 1
        for side in ("base", "head"):
            assert row[side]["commit"] == minimized[side]
            assert row[side]["count"] == len(row[side]["occurrences"])
            evidence.extend((side, occ["path"]) for occ in row[side]["occurrences"])
    assert sorted(evidence) == [("base", A), ("base", B), ("head", X), ("head", Y)]
