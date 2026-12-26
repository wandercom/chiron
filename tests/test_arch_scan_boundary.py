"""Read-only Git observation, determinism, refs and repository kinds."""

from __future__ import annotations

from pathlib import Path
from shlex import quote
from typing import Any

import pytest

from factory_runtime.git_snapshot import inventory, probe_paths
from tests.arch_scan_support import (
    assert_refusal,
    blob_id,
    clone_bare,
    commit_all,
    commit_id,
    default_policy_obj,
    differential_by_identity,
    identity,
    identity_key,
    init_repo,
    parse_report,
    run_git,
    run_scan,
    tree_id,
    write_files,
    write_policy,
)

UI_FILE = "src/ui/app.ts"
DB_FILE = "src/db/client.ts"
VIOLATION_SRC = 'import { client } from "../db/client";\nexport const ui = client;\n'
CLEAN_SRC = "export const ui = 1;\n"


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def _policy(tmp_path: Path) -> tuple[Path, str]:
    return write_policy(tmp_path / "policy.json", default_policy_obj())


def _repo(tmp_path: Path, home: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: CLEAN_SRC})
    base = commit_all(repo, "base", home=home)
    write_files(repo, {UI_FILE: VIOLATION_SRC})
    head = commit_all(repo, "head violation", home=home)
    return repo, base, head


def _scan_report(
    repo: Path, home: Path, base: str, head: str, policy: Path, pin: str
) -> dict[str, Any]:
    return parse_report(
        run_scan(
            repo=repo,
            base=base,
            head=head,
            policy=policy,
            policy_sha256=pin,
            home=home,
        )
    )


def _head_ui_blob(report: dict[str, Any]) -> str:
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    for finding in report["snapshots"]["head"]["findings"]:
        if identity_key(finding["identity"]) == identity_key(ident):
            return str(finding["occurrences"][0]["blob"])
    raise AssertionError("expected head file-edge finding")


def test_repeat_scan_is_byte_identical(tmp_path: Path) -> None:
    """The same inputs give byte-identical stdout.

    Falsifier: a clock, host name, absolute path or random value in the report.
    """
    home = _home(tmp_path)
    repo, base, head = _repo(tmp_path, home)
    policy, pin = _policy(tmp_path)
    first = run_scan(
        repo=repo, base=base, head=head, policy=policy, policy_sha256=pin, home=home
    )
    second = run_scan(
        repo=repo, base=base, head=head, policy=policy, policy_sha256=pin, home=home
    )
    assert first.returncode == 0
    assert second.returncode == 0
    assert first.stdout == second.stdout
    parse_report(first)


def test_findings_do_not_change_exit_code(tmp_path: Path) -> None:
    """Findings of any status never change the exit code: the command is
    report-only and still exits 0.

    Falsifier: exiting non-zero because a forbidden edge was found.
    """
    home = _home(tmp_path)
    repo, base, head = _repo(tmp_path, home)
    policy, pin = _policy(tmp_path)
    proc = run_scan(
        repo=repo, base=base, head=head, policy=policy, policy_sha256=pin, home=home
    )
    report = parse_report(proc)
    assert proc.returncode == 0
    assert report["summary"]["new"] >= 1


def test_bare_repository_is_scanned(tmp_path: Path) -> None:
    """A bare repository is a valid --repo; committed objects are enough.

    Falsifier: requiring a work tree and refusing or mis-reading a bare repo.
    """
    home = _home(tmp_path)
    repo, base, head = _repo(tmp_path, home)
    bare = tmp_path / "bare.git"
    clone_bare(repo, bare, home=home)
    policy, pin = _policy(tmp_path)
    report = _scan_report(bare, home, base, head, policy, pin)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    assert differential_by_identity(report)[identity_key(ident)]["status"] == "new"
    assert report["snapshots"]["head"]["commit"] == head
    assert report["snapshots"]["head"]["tree"] == tree_id(repo, head, home=home)


def test_ref_abbreviation_and_non_commit_are_commit_invalid(tmp_path: Path) -> None:
    """--base and --head must be full lowercase commit object ids. A ref name,
    abbreviation or non-commit is refused.

    Falsifier: accepting HEAD, a branch name, or a short hash.
    """
    home = _home(tmp_path)
    repo, base, head = _repo(tmp_path, home)
    policy, pin = _policy(tmp_path)
    tree = tree_id(repo, head, home=home)
    for bad in ("HEAD", "main", head[:12], tree, head.upper()):
        proc = run_scan(
            repo=repo,
            base=base,
            head=bad,
            policy=policy,
            policy_sha256=pin,
            home=home,
        )
        assert_refusal(proc, "commit-invalid")
        proc_base = run_scan(
            repo=repo,
            base=bad,
            head=head,
            policy=policy,
            policy_sha256=pin,
            home=home,
        )
        assert_refusal(proc_base, "commit-invalid")


def test_non_repository_is_repository_invalid(tmp_path: Path) -> None:
    """--repo that is not a Git repository refuses with repository-invalid.

    Falsifier: scanning a plain directory as if it were a repository.
    """
    home = _home(tmp_path)
    not_repo = tmp_path / "not-a-repo"
    not_repo.mkdir()
    policy, pin = _policy(tmp_path)
    proc = run_scan(
        repo=not_repo,
        base="a" * 40,
        head="b" * 40,
        policy=policy,
        policy_sha256=pin,
        home=home,
    )
    assert_refusal(proc, "repository-invalid")


def test_unrelated_histories_are_merge_base_unavailable(tmp_path: Path) -> None:
    """Base and head with no merge base refuse with merge-base-unavailable.

    Falsifier: inventing a differential across unrelated histories.
    """
    home = _home(tmp_path)
    policy, pin = _policy(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: CLEAN_SRC})
    first = commit_all(repo, "first root", home=home)
    run_git(repo, ["checkout", "--orphan", "other"], home=home)
    run_git(repo, ["rm", "-rf", "."], home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    second = commit_all(repo, "second root", home=home)
    proc = run_scan(
        repo=repo,
        base=first,
        head=second,
        policy=policy,
        policy_sha256=pin,
        home=home,
    )
    assert_refusal(proc, "merge-base-unavailable")


def test_work_tree_and_index_edits_are_ignored(tmp_path: Path) -> None:
    """Only committed objects are read. Uncommitted work-tree and index edits
    do not change the report.

    Falsifier: scanning the dirty work tree and dropping a committed finding.
    """
    home = _home(tmp_path)
    repo, base, head = _repo(tmp_path, home)
    policy, pin = _policy(tmp_path)
    before = _scan_report(repo, home, base, head, policy, pin)
    write_files(repo, {UI_FILE: CLEAN_SRC})
    dirty = _scan_report(repo, home, base, head, policy, pin)
    run_git(repo, ["add", UI_FILE], home=home)
    staged = _scan_report(repo, home, base, head, policy, pin)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    assert differential_by_identity(before)[identity_key(ident)]["status"] == "new"
    assert differential_by_identity(dirty)[identity_key(ident)]["status"] == "new"
    assert differential_by_identity(staged)[identity_key(ident)]["status"] == "new"
    assert _head_ui_blob(before) == blob_id(repo, head, UI_FILE, home=home)
    assert _head_ui_blob(dirty) == _head_ui_blob(before)
    assert _head_ui_blob(staged) == _head_ui_blob(before)
    assert commit_id(repo, "HEAD", home=home) == head


def test_hooks_filters_and_replace_refs_do_not_change_reported_blobs(
    tmp_path: Path,
) -> None:
    """Hooks, filter drivers and replacement refs are not executed or applied.
    Reported blobs are the committed objects named by the commit ids.

    Falsifier: checking out through a smudge filter, running a hook, or
    following refs/replace so the attested blob is not the committed object.
    """
    home = _home(tmp_path)
    repo, base, _ = _repo(tmp_path, home)
    policy, pin = _policy(tmp_path)
    attributes = b"*.ts filter=fixture\n"
    write_files(repo, {".gitattributes": attributes})
    head = commit_all(repo, "pin attributes and original source", home=home)
    committed_blob = blob_id(repo, head, UI_FILE, home=home)
    assert run_git(repo, ["show", f"{head}:.gitattributes"], home=home).stdout == attributes
    assert run_git(repo, ["show", f"{head}:{UI_FILE}"], home=home).stdout == VIOLATION_SRC.encode()

    write_files(repo, {UI_FILE: CLEAN_SRC})
    decoy = commit_all(repo, "clean decoy commit", home=home)
    run_git(repo, ["replace", head, decoy], home=home)

    for name in ("post-checkout", "pre-commit"):
        hook = repo / ".git" / "hooks" / name
        hook.write_text("#!/bin/sh\necho hooked > hook-ran\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
    driver = tmp_path / "inert-filter.sh"
    driver.write_text("#!/bin/sh\necho filter > filter-ran\nsed s/db/xx/g\n", encoding="utf-8")
    driver.chmod(0o755)
    for phase in ("clean", "smudge"):
        run_git(repo, ["config", f"filter.fixture.{phase}", quote(str(driver))], home=home)
    run_git(repo, ["config", "filter.fixture.required", "true"], home=home)

    report = _scan_report(repo, home, base, head, policy, pin)
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    assert differential_by_identity(report)[identity_key(ident)]["status"] == "new"
    assert _head_ui_blob(report) == committed_blob
    assert report["snapshots"]["head"]["commit"] == head
    assert not (repo / "hook-ran").exists()
    assert not (repo / "filter-ran").exists()


def test_git_tree_inventory_and_proofs_obey_literal_output_budgets(tmp_path: Path) -> None:
    home = _home(tmp_path)
    repo, _, _ = _repo(tmp_path, home)
    name = "literal[1].txt"
    write_files(repo, {name: b"pin", "literal1.txt": b"decoy"})
    head = commit_all(repo, "literal tree paths", home=home)
    tree = tree_id(repo, head, home=home)

    def size(flags: str, path: str) -> int:
        return len(run_git(
            repo, ["--literal-pathspecs", "ls-tree", flags, "--full-tree", tree, "--", path],
            home=home,
        ).stdout)

    cap = size("-rlz", name)
    oid = blob_id(repo, head, name, home=home)
    assert inventory(repo, tree, paths=(name,), max_bytes=cap) == {name: (oid, 3)}
    with pytest.raises(ValueError, match="tree-too-large: narrow --path"):
        inventory(repo, tree, paths=(name,), max_bytes=cap - 1)
    with pytest.raises(ValueError, match="tree-too-large: narrow --path"):
        inventory(repo, tree, max_bytes=cap)

    proof_cap = size("-tz", name)
    assert probe_paths(repo, tree, {name}, max_bytes=proof_cap)[name]["object"] == oid
    with pytest.raises(ValueError, match="tree-too-large: narrow --path"):
        probe_paths(repo, tree, {name}, max_bytes=proof_cap - 1)
    assert probe_paths(repo, tree, {"absent.txt"}, max_bytes=0)["absent.txt"]["status"] == "absent"
