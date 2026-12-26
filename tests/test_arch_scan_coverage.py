"""Lost parsing, unresolved relatives, and the coverage map."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.arch_scan_support import (
    COVERAGE_SIGNALS,
    assert_coverage_map,
    assert_summary_counts,
    commit_all,
    default_policy_obj,
    differential_by_identity,
    identity,
    identity_key,
    init_repo,
    parse_report,
    run_scan,
    write_files,
    write_policy,
)

UI_FILE = "src/ui/app.ts"
DB_FILE = "src/db/client.ts"
VIOLATION_SRC = 'import { client } from "../db/client";\nexport const ui = client;\n'


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def _policy(tmp_path: Path) -> tuple[Path, str]:
    return write_policy(tmp_path / "policy.json", default_policy_obj())


def _base_with_violation(tmp_path: Path, home: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "base violation", home=home)
    return repo, base


def _scan(repo: Path, home: Path, base: str, head: str, policy: Path, pin: str) -> dict[str, Any]:
    report = parse_report(
        run_scan(
            repo=repo,
            base=base,
            head=head,
            policy=policy,
            policy_sha256=pin,
            home=home,
        )
    )
    assert_summary_counts(report)
    assert_coverage_map(report)
    return report


def _partial_reasons(snapshot: dict[str, Any]) -> set[str]:
    return {entry["reason"] for entry in snapshot["scope"]["partial"]}


def test_undecodable_head_is_coverage_lost_never_resolved(tmp_path: Path) -> None:
    """A base violation whose head blob is not valid UTF-8 is coverage_lost
    with head scope partial, never resolved.

    Falsifier: treating an undecodable file as clean and resolving the finding.
    """
    home = _home(tmp_path)
    repo, base = _base_with_violation(tmp_path, home)
    write_files(repo, {UI_FILE: b"\xff\xfe not utf-8\n"})
    head = commit_all(repo, "undecodable head", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    entry = differential_by_identity(report)[identity_key(ident)]
    assert entry["status"] == "coverage_lost"
    assert entry["status"] != "resolved"
    assert report["snapshots"]["head"]["scope"]["status"] == "partial"
    assert "undecodable" in _partial_reasons(report["snapshots"]["head"])
    assert any(
        item["path"] == UI_FILE and item["reason"] == "undecodable"
        for item in report["snapshots"]["head"]["scope"]["partial"]
    )
    assert isinstance(entry["reason"], str) and UI_FILE in entry["reason"]


def test_unterminated_head_is_coverage_lost_never_resolved(tmp_path: Path) -> None:
    """A base violation whose head file cannot finish lexing is coverage_lost
    with head scope partial, never resolved.

    Falsifier: resolving a finding because the broken file produced no edge.
    """
    home = _home(tmp_path)
    repo, base = _base_with_violation(tmp_path, home)
    write_files(repo, {UI_FILE: 'import { client } from "../db/client;\n'})
    head = commit_all(repo, "unterminated string", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    entry = differential_by_identity(report)[identity_key(ident)]
    assert entry["status"] == "coverage_lost"
    assert report["snapshots"]["head"]["scope"]["status"] == "partial"
    assert "unparseable" in _partial_reasons(report["snapshots"]["head"])
    assert isinstance(entry["reason"], str) and UI_FILE in entry["reason"]


@pytest.mark.parametrize(
    ("case_name", "src"),
    [
        ("dynamic-import", 'const spec = "../db/client";\nimport(spec);\n'),
        ("dynamic-require", 'const spec = "../db/client";\nrequire(spec);\n'),
    ],
    ids=["dynamic-import", "dynamic-require"],
)
def test_non_literal_import_or_require_is_coverage_lost(
    tmp_path: Path, case_name: str, src: str
) -> None:
    """Replacing a literal forbidden import with import(expr) or require(expr)
    is coverage_lost, never resolved.

    Falsifier: treating a dynamic specifier as absence of the edge.
    """
    home = _home(tmp_path)
    policy, pin = _policy(tmp_path)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "base violation", home=home)
    write_files(repo, {UI_FILE: src})
    head = commit_all(repo, case_name, home=home)
    report = _scan(repo, home, base, head, policy, pin)
    entry = differential_by_identity(report)[identity_key(ident)]
    assert entry["status"] == "coverage_lost"
    assert report["snapshots"]["head"]["scope"]["status"] == "partial"
    assert "dynamic-specifier" in _partial_reasons(report["snapshots"]["head"])
    assert isinstance(entry["reason"], str) and UI_FILE in entry["reason"]


def test_removed_import_in_parseable_file_is_resolved(tmp_path: Path) -> None:
    """When the forbidden import is truly removed and the head file parses,
    the base identity is resolved. This is the control for coverage_lost.

    Falsifier: reporting coverage_lost after a conclusive scan that no longer
    contains the edge, or reporting inherited.
    """
    home = _home(tmp_path)
    repo, base = _base_with_violation(tmp_path, home)
    write_files(repo, {UI_FILE: "export const ui = 1;\n"})
    head = commit_all(repo, "import removed, file parses", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    entry = differential_by_identity(report)[identity_key(ident)]
    assert entry["status"] == "resolved"
    assert report["snapshots"]["head"]["scope"]["status"] == "conclusive"
    assert report["snapshots"]["head"]["findings"] == []
    assert report["summary"]["resolved"] == 1
    assert report["summary"]["coverage_lost"] == 0


def test_unresolved_relative_specifier_makes_scope_partial(tmp_path: Path) -> None:
    """A relative specifier that names no file in the tree makes scope partial.

    Falsifier: reporting conclusive scope while a relative import resolved to
    nothing, which would treat absence of findings as evidence of absence.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {
            DB_FILE: "export const client = 1;\n",
            UI_FILE: 'import { missing } from "./does-not-exist";\n',
        },
    )
    commit = commit_all(repo, "unresolved relative", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, commit, commit, policy, pin)
    assert report["snapshots"]["head"]["scope"]["status"] == "partial"
    assert "unresolved-relative" in _partial_reasons(report["snapshots"]["head"])
    assert any(
        item["path"] == UI_FILE and item["reason"] == "unresolved-relative"
        for item in report["snapshots"]["head"]["scope"]["partial"]
    )


def test_coverage_map_signals_and_no_live_readback_claim(tmp_path: Path) -> None:
    """The coverage map lists the eight promised signals. forbidden_dependency
    is implemented; the others are not_implemented. No entry claims
    verified_live_readback.

    Falsifier: omitting a signal, marking a later increment implemented, or
    reporting live readback as available.
    """
    home = _home(tmp_path)
    repo, base = _base_with_violation(tmp_path, home)
    policy, pin = _policy(tmp_path)
    report = _scan(repo, home, base, base, policy, pin)
    entries = report["coverage_map"]
    assert {entry["signal"] for entry in entries} == set(COVERAGE_SIGNALS)
    assert len(entries) == 8
    by_signal = {entry["signal"]: entry for entry in entries}
    assert by_signal["forbidden_dependency"]["status"] == "implemented"
    for signal in COVERAGE_SIGNALS[1:]:
        assert by_signal[signal]["status"] == "not_implemented"
        evidence = by_signal[signal]["evidence"]
        assert evidence["static_inspection"] != "available"
        assert evidence["expected_behavior"] != "available"
        assert evidence["verified_live_readback"] != "available"
    for entry in entries:
        assert entry["evidence"]["verified_live_readback"] == "unavailable"
        assert "note" in entry


BROKEN_SRC = 'import { client } from "../db/client;\n'
CLEAN_UI = "export const ui = 1;\n"
LIB_FILE = "src/lib/util.ts"
OTHER_UI = "src/ui/other.ts"


def test_unlexable_from_file_blocks_resolved(tmp_path: Path) -> None:
    """resolved requires that no new or changed head file matched by the
    rule's from has a scope.partial entry. If the original import is gone
    but another src/ui/ file cannot be lexed, the status is coverage_lost
    and reason names that unlexable path.

    Falsifier: resolving the base finding because its own file parses, while
    a sibling under from is unlexable.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {
            DB_FILE: "export const client = 1;\n",
            UI_FILE: VIOLATION_SRC,
            OTHER_UI: "export const other = 1;\n",
        },
    )
    base = commit_all(repo, "base violation", home=home)
    write_files(repo, {UI_FILE: CLEAN_UI, OTHER_UI: BROKEN_SRC})
    head = commit_all(repo, "import gone, sibling unlexable", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    entry = differential_by_identity(report)[identity_key(ident)]
    assert entry["status"] == "coverage_lost"
    assert report["snapshots"]["head"]["scope"]["status"] == "partial"
    assert any(
        item["path"] == OTHER_UI and item["reason"] == "unparseable"
        for item in report["snapshots"]["head"]["scope"]["partial"]
    )
    assert isinstance(entry["reason"], str) and OTHER_UI in entry["reason"]


def test_unlexable_file_outside_from_leaves_resolved(tmp_path: Path) -> None:
    """The same broken file placed outside the rule's from leaves the entry
    resolved, while head scope is still partial.

    Falsifier: treating any partial file in the snapshot as blocking resolved,
    even when that file is outside from.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {
            DB_FILE: "export const client = 1;\n",
            UI_FILE: VIOLATION_SRC,
            LIB_FILE: "export const lib = 1;\n",
        },
    )
    base = commit_all(repo, "base violation", home=home)
    write_files(repo, {UI_FILE: CLEAN_UI, LIB_FILE: BROKEN_SRC})
    head = commit_all(repo, "import gone, lib unlexable", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    entry = differential_by_identity(report)[identity_key(ident)]
    assert entry["status"] == "resolved"
    assert report["snapshots"]["head"]["scope"]["status"] == "partial"
    assert any(
        item["path"] == LIB_FILE and item["reason"] == "unparseable"
        for item in report["snapshots"]["head"]["scope"]["partial"]
    )
    assert report["summary"]["resolved"] == 1
    assert report["summary"]["coverage_lost"] == 0


def test_symlink_with_scanned_extension_is_not_regular(tmp_path: Path) -> None:
    """A committed symlink under src/ui/ whose name has a scanned extension
    gives head scope partial with reason not-regular and that path.

    Falsifier: treating the symlink as a regular TypeScript file, or omitting
    it from partial causes while reporting conclusive scope.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {DB_FILE: "export const client = 1;\n", UI_FILE: CLEAN_UI},
    )
    base = commit_all(repo, "base", home=home)
    link = repo / "src/ui/link.ts"
    link.symlink_to("../db/client.ts")
    head = commit_all(repo, "add scanned symlink", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    assert report["snapshots"]["head"]["scope"]["status"] == "partial"
    assert any(
        item["path"] == "src/ui/link.ts" and item["reason"] == "not-regular"
        for item in report["snapshots"]["head"]["scope"]["partial"]
    )
