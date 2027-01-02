"""U-chiron-2724-1 regression. A disappearing spare competes for a move, never a count."""

import json
import os
import random
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from factory_core.arch_diff import compare
from factory_core.arch_scan import scan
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
    occurrence,
    parse_report,
    run_scan,
    specifier_span,
    tree_id,
    write_files,
    write_policy,
)

RULE = {
    "id": "no-salt",
    "kind": "forbidden-dependency",
    "from": ["shelf/"],
    "to_packages": ["salt"],
}
OLD = "shelf/old/bread.ts"
FIXED = "shelf/fixed/bread.ts"
SPARE = "spare/bread.ts"
EXACT = "shelf/new/bread.ts"
EDITED = "shelf/notes/bread.ts"
IMPORT = 'import "salt";\n'
NOTES = "// let the dough rest\n" + IMPORT
BASE = {OLD: IMPORT, FIXED: IMPORT, SPARE: IMPORT}
HEAD = {FIXED: IMPORT, EXACT: IMPORT, EDITED: NOTES}

Row = tuple[str, int, int, str | None]
# Only OLD contributes to the ambiguous base group. Both arrivals contribute at head.
REMOVED = {
    OLD: ("rename_ambiguous", 1, 0, None),
    EXACT: ("worsened", 0, 1, None),
    EDITED: ("worsened", 0, 1, None),
    FIXED: ("inherited", 1, 1, None),
}
RETAINED = {
    EXACT: ("inherited", 1, 1, OLD),
    EDITED: ("new", 0, 1, None),
    FIXED: ("inherited", 1, 1, None),
}


@pytest.mark.parametrize(
    ("case", "head", "expected"),
    [("removed", HEAD, REMOVED), ("retained", {**HEAD, SPARE: IMPORT}, RETAINED)],
    ids=["removed", "retained"],
)
def test_shelf_move_orders(
    fresh_reads: str, case: str, head: dict[str, str], expected: dict[str, Row]
) -> None:
    """Changing inventory order or rereading a report must not change which move is certain."""
    first, repeated = (json.loads(line)[case] for line in fresh_reads.splitlines())
    assert repeated == first
    assert first == compare(*_inputs(BASE, head), [RULE], policy_only=False)
    _check(first, expected)


def test_independent_exact_move_keeps_both_occurrences() -> None:
    """The ambiguous group grows from one import to three without absorbing the roll move."""
    source, destination = "shelf/old/roll.ts", "shelf/new/roll.ts"
    base = {**BASE, source: IMPORT * 2}
    head = {**HEAD, EDITED: NOTES + IMPORT, destination: IMPORT * 2}
    report = compare(*_inputs(base, head), [RULE], policy_only=False)
    _check(
        report,
        {**REMOVED, EDITED: ("worsened", 0, 2, None), destination: ("inherited", 2, 2, source)},
    )


def test_different_disappearing_spare_does_not_compete() -> None:
    """An out-of-scope deletion with the same import but different bytes cannot supply EXACT."""
    base = {**BASE, SPARE: IMPORT + "// another recipe\n"}
    report = compare(*_inputs(base, HEAD), [RULE], policy_only=False)
    _check(report, RETAINED)


def test_two_exact_arrivals_leave_the_extra_edit_new() -> None:
    """Both departures are needed for two exact arrivals, leaving no source for the edit."""
    other = "shelf/next/bread.ts"
    report = compare(*_inputs(BASE, {**HEAD, other: IMPORT}), [RULE], policy_only=False)
    # As in test_arch_diff_duplicate_moves, an extra edit cannot reuse either source.
    _check(report, {**REMOVED, other: ("worsened", 0, 1, None), EDITED: ("new", 0, 1, None)})


def _inputs(base: dict[str, str], head: dict[str, str]) -> tuple[dict, dict]:
    policy = default_policy_obj(rules=[RULE])
    policy["sha256"] = sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
    snapshots, inventories = {}, {}
    for side, files in (("base", base), ("head", head)):
        data = {path: text.encode() for path, text in files.items()}
        inventory = {path: sha256(blob).hexdigest() for path, blob in data.items()}
        inventories[side] = inventory
        entries = {path: (oid, len(data[path])) for path, oid in inventory.items()}
        blobs = {oid: data[path] for path, oid in inventory.items()}
        snapshots[side] = scan(side, side, entries, blobs.items(), policy)
    return snapshots, inventories


@pytest.fixture(scope="module", params=range(10))
def fresh_reads(request: pytest.FixtureRequest) -> str:
    # Python fixes its hash seed at startup. Load the checkout explicitly even under -P.
    proc = subprocess.run(
        [sys.executable, "-B", "-s", "-P", __file__],
        env={
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(REPO_ROOT),
            "PYTHONHASHSEED": str(request.param),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _staged_inputs(rng: random.Random, *, keep_spare: bool) -> tuple[dict, dict]:
    base = dict(rng.sample(list(BASE.items()), len(BASE)))
    head = base.copy()
    head[EXACT] = head.pop(OLD)
    if not keep_spare:
        del head[SPARE]
    head[EDITED] = NOTES
    return _inputs(base, dict(rng.sample(list(head.items()), len(head))))


def _salt_import(path: str) -> dict[str, str]:
    return identity(source_path=path, rule_id="no-salt", target="package:salt", edge_kind="import")


def _check(report: dict, expected: dict[str, Row]) -> None:
    rows = report["differential"]
    assert len(rows) == len(expected)
    actual = {}
    for row in rows:
        path = row["identity"]["source_path"]
        assert row["identity"] == _salt_import(path)
        assert row["renamed_to"] is None
        assert "reason" in row
        actual[path] = (
            row["status"],
            row["base_occurrences"],
            row["head_occurrences"],
            row["renamed_from"],
        )
    assert actual == expected
    # The ticket specifies a reason for the worsened arrivals. OLD has no head finding.
    for row in rows:
        status, _, head_count, _ = expected[row["identity"]["source_path"]]
        if head_count:
            assert row["reason"] == ("rename_ambiguous" if status == "worsened" else None)
    assert_summary_counts(report)


@pytest.fixture
def shelf_history(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "bakery"
    init_repo(repo, home=tmp_path)
    policy, pin = write_policy(tmp_path / "rules.json", default_policy_obj(rules=[RULE]))
    write_files(repo, BASE)
    base = commit_all(repo, "three identical copies", home=tmp_path)
    delete_paths(repo, [OLD, SPARE])
    write_files(repo, {EXACT: IMPORT, EDITED: NOTES})
    head = commit_all(repo, "one exact and one edited arrival", home=tmp_path)
    return dict(repo=repo, home=tmp_path, base=base, head=head, policy=policy, policy_sha256=pin)


def _files(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_arch_scan_reports_only_shelf_occurrences(shelf_history: dict) -> None:
    """A successful scan must retain the exact evidence without charging the spare."""
    repo, home = shelf_history["repo"], shelf_history["home"]
    before = _files(home)
    report = parse_report(run_scan(**shelf_history))
    assert _files(home) == before
    assert report["schema"] == "factory-arch-scan/1"
    assert report["mode"] == "code-differential"
    assert report["requested"] == {side: shelf_history[side] for side in ("base", "head")}
    for side, paths in (("base", [FIXED, OLD]), ("head", [FIXED, EXACT, EDITED])):
        snapshot = report["snapshots"][side]
        commit = shelf_history[side]
        tree = tree_id(repo, commit, home=home)
        assert snapshot["commit"] == commit
        assert snapshot["tree"] == tree
        assert snapshot["policy"]["sha256"] == shelf_history["policy_sha256"]
        findings = snapshot["findings"]
        assert sorted(f["identity"]["source_path"] for f in findings) == sorted(paths)
        for finding in findings:
            path = finding["identity"]["source_path"]
            assert finding["identity"] == _salt_import(path)
            data = NOTES if path == EDITED else IMPORT
            assert finding["occurrences"] == [
                occurrence(
                    commit=commit,
                    tree=tree,
                    blob=blob_id(repo, commit, path, home=home),
                    span=specifier_span(data.encode(), "salt"),
                    specifier="salt",
                )
            ]
    _check(report, REMOVED)


def test_arch_scan_refuses_wrong_pin(shelf_history: dict) -> None:
    """A bad policy pin must exit 2 with a refusal on stderr and no usable report."""
    before = _files(shelf_history["home"])
    proc = run_scan(**{**shelf_history, "policy_sha256": "0" * 64})
    assert_refusal(proc, "policy-digest-mismatch")
    assert _files(shelf_history["home"]) == before


if __name__ == "__main__":
    rng = random.Random(int(os.environ["PYTHONHASHSEED"]))
    removed = _staged_inputs(rng, keep_spare=False)
    retained = _staged_inputs(rng, keep_spare=True)
    for _ in range(2):
        results = {
            "removed": compare(*removed, [RULE], policy_only=False),
            "retained": compare(*retained, [RULE], policy_only=False),
        }
        print(json.dumps(results))
