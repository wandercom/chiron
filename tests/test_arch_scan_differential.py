"""Inherited, worsened, resolved, rename and rename-ambiguity histories."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.arch_scan_support import (
    assert_coverage_map,
    assert_summary_counts,
    blob_id,
    checkout,
    commit_all,
    create_branch,
    default_policy_obj,
    delete_paths,
    differential_by_identity,
    identity,
    identity_key,
    init_repo,
    merge_base,
    parse_report,
    run_scan,
    tree_id,
    write_files,
    write_policy,
)

UI_FILE = "src/ui/app.ts"
UI_MOVED = "src/ui/moved.ts"
UI_COPY = "src/ui/copy.ts"
UI_NESTED = "src/ui/nested/app.ts"
DB_FILE = "src/db/client.ts"
LIB_DB = "lib/db/client.ts"
FILE_SPEC = "../db/client"
VIOLATION_SRC = 'import { client } from "../db/client";\nexport const ui = client;\n'
CLEAN_SRC = "export const ui = 1;\n"


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def _policy(tmp_path: Path, rules: list[dict[str, Any]] | None = None) -> tuple[Path, str]:
    obj = default_policy_obj() if rules is None else default_policy_obj(rules=rules)
    return write_policy(tmp_path / "policy.json", obj)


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
    assert report["schema"] == "factory-arch-scan/1"
    assert report["mode"] == "code-differential"
    assert report["requested"] == {"base": base, "head": head}
    mb = merge_base(repo, base, head, home=home)
    assert report["snapshots"]["base"]["commit"] == mb
    assert report["snapshots"]["head"]["commit"] == head
    assert report["snapshots"]["base"]["tree"] == tree_id(repo, mb, home=home)
    assert report["snapshots"]["head"]["tree"] == tree_id(repo, head, home=home)
    assert_summary_counts(report)
    assert_coverage_map(report)
    return report


def _file_ident(path: str = UI_FILE, target: str = "path:src/db/client.ts") -> dict[str, str]:
    return identity(source_path=path, target=target, edge_kind="import")


def test_violation_present_at_merge_base_and_head_is_inherited(tmp_path: Path) -> None:
    """A forbidden edge present at the merge base and at head is inherited,
    not new. Moving the import to another line keeps the same identity.

    Falsifier: treating every head finding as new, or treating a line move as
    a new identity plus a resolved identity.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "violation at base", home=home)
    moved = '\n\nimport { client } from "../db/client";\nexport const ui = client;\n'
    write_files(repo, {UI_FILE: moved})
    head = commit_all(repo, "move import down two lines", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    ident = _file_ident()
    diff = differential_by_identity(report)
    entry = diff[identity_key(ident)]
    assert entry["status"] == "inherited"
    assert entry["base_occurrences"] == 1
    assert entry["head_occurrences"] == 1
    assert entry["renamed_from"] is None
    assert report["summary"]["inherited"] == 1
    assert report["summary"]["new"] == 0
    head_occ = report["snapshots"]["head"]["findings"][0]["occurrences"][0]
    base_occ = report["snapshots"]["base"]["findings"][0]["occurrences"][0]
    assert head_occ["span"]["line"] != base_occ["span"]["line"]
    assert head_occ["blob"] != base_occ["blob"]
    assert report["snapshots"]["head"]["findings"][0]["identity"] == ident


def test_second_occurrence_of_same_identity_is_worsened(tmp_path: Path) -> None:
    """Worsening is a higher occurrence count of the same identity at head.

    Falsifier: reporting inherited when head has two identical forbidden
    imports and base had one, or inventing a second identity for the second
    occurrence.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "one occurrence", home=home)
    write_files(
        repo,
        {
            UI_FILE: (
                'import { client } from "../db/client";\n'
                'import { client as again } from "../db/client";\n'
            )
        },
    )
    head = commit_all(repo, "two occurrences", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    ident = _file_ident()
    entry = differential_by_identity(report)[identity_key(ident)]
    assert entry["status"] == "worsened"
    assert entry["base_occurrences"] == 1
    assert entry["head_occurrences"] == 2
    assert len(report["snapshots"]["head"]["findings"][0]["occurrences"]) == 2
    assert report["summary"]["worsened"] == 1


def test_diverged_history_scans_merge_base_not_base_argument(tmp_path: Path) -> None:
    """When --base is not an ancestor of --head, the base snapshot is the
    merge base, and a violation already present there is inherited.

    Falsifier: scanning --base itself as the base snapshot, which would call
    a pre-existing merge-base violation new or hide it.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    ancestor = commit_all(repo, "shared ancestor with violation", home=home)
    create_branch(repo, "head-branch", ancestor, home=home)
    write_files(repo, {"src/ui/extra.ts": "export const extra = 1;\n"})
    head = commit_all(repo, "head diverges, keeps violation", home=home)
    checkout(repo, ancestor, home=home)
    create_branch(repo, "base-branch", ancestor, home=home)
    write_files(repo, {"README": "base side\n"})
    base = commit_all(repo, "base diverges", home=home)
    assert merge_base(repo, base, head, home=home) == ancestor
    assert base != ancestor
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    assert report["snapshots"]["base"]["commit"] == ancestor
    assert report["requested"]["base"] == base
    ident = _file_ident()
    entry = differential_by_identity(report)[identity_key(ident)]
    assert entry["status"] == "inherited"
    assert report["summary"]["new"] == 0


def test_exact_rename_keeping_target_is_inherited_with_renamed_from(
    tmp_path: Path,
) -> None:
    """An exact content rename that keeps the same resolved target is one
    inherited entry with renamed_from, not resolved plus new.

    Falsifier: reporting the old path as resolved and the new path as new.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "before rename", home=home)
    delete_paths(repo, [UI_FILE])
    write_files(repo, {UI_MOVED: VIOLATION_SRC})
    head = commit_all(repo, "exact rename", home=home)
    assert blob_id(repo, base, UI_FILE, home=home) == blob_id(
        repo, head, UI_MOVED, home=home
    )
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    new_ident = _file_ident(UI_MOVED)
    old_ident = _file_ident(UI_FILE)
    diff = differential_by_identity(report)
    assert identity_key(new_ident) in diff
    assert identity_key(old_ident) not in diff
    entry = diff[identity_key(new_ident)]
    assert entry["status"] == "inherited"
    assert entry["renamed_from"] == UI_FILE
    assert entry["base_occurrences"] == 1
    assert entry["head_occurrences"] == 1
    statuses = {item["status"] for item in report["differential"]}
    assert "resolved" not in statuses
    assert "new" not in statuses


def test_rename_to_different_depth_resolves_against_new_path(tmp_path: Path) -> None:
    """Resolution starts from the importing file's path. Unchanged bytes moved
    to a different directory depth can resolve to a different target.

    Falsifier: reusing the base target after a move, which would keep a
    src/db finding at a path whose relative specifier now names lib/db.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {
            DB_FILE: "export const client = 1;\n",
            LIB_DB: "export const client = 2;\n",
            UI_FILE: VIOLATION_SRC,
        },
    )
    base = commit_all(repo, "ui import resolves to src/db", home=home)
    delete_paths(repo, [UI_FILE])
    write_files(repo, {"lib/ui/app.ts": VIOLATION_SRC})
    head = commit_all(repo, "move to lib/ui, same bytes", home=home)
    policy, pin = _policy(
        tmp_path,
        rules=[
            {
                "id": "ui-must-not-reach-db",
                "kind": "forbidden-dependency",
                "from": ["src/ui/", "lib/ui/"],
                "to": ["src/db/", "lib/db/"],
                "to_packages": ["pg"],
            }
        ],
    )

    report = _scan(repo, home, base, head, policy, pin)
    old_ident = _file_ident(UI_FILE, "path:src/db/client.ts")
    new_ident = _file_ident("lib/ui/app.ts", "path:lib/db/client.ts")
    diff = differential_by_identity(report)
    assert diff[identity_key(old_ident)]["status"] == "resolved"
    assert diff[identity_key(old_ident)]["renamed_to"] == "lib/ui/app.ts"
    assert diff[identity_key(new_ident)]["status"] == "new"
    head_targets = {
        finding["identity"]["target"]
        for finding in report["snapshots"]["head"]["findings"]
    }
    assert "path:lib/db/client.ts" in head_targets
    assert "path:src/db/client.ts" not in head_targets


def test_identical_blob_copies_are_rename_ambiguous_never_resolved(
    tmp_path: Path,
) -> None:
    """Two identical-blob copies of a disappeared source make rename
    identity undecidable: rename_ambiguous, never resolved.

    Falsifier: picking one copy as the rename and resolving the base path.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "one source", home=home)
    delete_paths(repo, [UI_FILE])
    write_files(repo, {UI_MOVED: VIOLATION_SRC, UI_COPY: VIOLATION_SRC})
    head = commit_all(repo, "two identical copies", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    diff = differential_by_identity(report)
    old_ident = _file_ident(UI_FILE)
    moved_ident = _file_ident(UI_MOVED)
    copy_ident = _file_ident(UI_COPY)
    assert diff[identity_key(old_ident)]["status"] == "rename_ambiguous"
    # Two head copies with one occurrence each exceed the single base occurrence.
    assert diff[identity_key(moved_ident)]["status"] == "worsened"
    assert diff[identity_key(copy_ident)]["status"] == "worsened"
    assert diff[identity_key(moved_ident)]["reason"] == "rename_ambiguous"
    assert diff[identity_key(copy_ident)]["reason"] == "rename_ambiguous"
    statuses = {item["status"] for item in report["differential"]}
    assert "resolved" not in statuses


def test_ambiguous_group_with_more_head_occurrences_is_worsened(
    tmp_path: Path,
) -> None:
    """A disappeared base source with exactly one byte-identical head path is
    a clean rename, even when a second new head path has edited content and
    the same edge. The identical copy is inherited with renamed_from; the
    edited file is an ordinary new entry; the old base identity is absent
    and nothing is resolved.

    Falsifier: treating the identical copy as rename_ambiguous, reporting
    the old path as resolved plus new, or folding the edited file into the
    rename.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "one occurrence", home=home)
    delete_paths(repo, [UI_FILE])
    two = (
        'import { client } from "../db/client";\n'
        'import { client as again } from "../db/client";\n'
    )
    write_files(repo, {UI_MOVED: two, UI_COPY: VIOLATION_SRC})
    head = commit_all(repo, "identical rename beside an edited new file", home=home)
    assert blob_id(repo, base, UI_FILE, home=home) == blob_id(
        repo, head, UI_COPY, home=home
    )
    assert blob_id(repo, base, UI_FILE, home=home) != blob_id(
        repo, head, UI_MOVED, home=home
    )
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    diff = differential_by_identity(report)
    old_ident = _file_ident(UI_FILE)
    copy_ident = _file_ident(UI_COPY)
    moved_ident = _file_ident(UI_MOVED)
    assert identity_key(old_ident) not in diff
    copy_entry = diff[identity_key(copy_ident)]
    assert copy_entry["status"] == "inherited"
    assert copy_entry["renamed_from"] == UI_FILE
    assert copy_entry["base_occurrences"] == 1
    assert copy_entry["head_occurrences"] == 1
    moved_entry = diff[identity_key(moved_ident)]
    assert moved_entry["status"] == "new"
    assert moved_entry["renamed_from"] is None
    assert moved_entry["head_occurrences"] == 2
    statuses = {item["status"] for item in report["differential"]}
    assert "resolved" not in statuses
    assert "rename_ambiguous" not in statuses
    assert "worsened" not in statuses


def test_edited_move_with_more_head_occurrences_is_worsened(
    tmp_path: Path,
) -> None:
    """When the base source disappears, no head path has identical content,
    and one new head path has the same edge twice, the base identity is
    rename_ambiguous and the head identity is worsened with reason
    rename_ambiguous. Nothing is resolved.

    Falsifier: reporting the extra occurrence as ordinary new, hiding it as
    inherited, or resolving the disappeared base identity.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "one occurrence", home=home)
    delete_paths(repo, [UI_FILE])
    write_files(
        repo,
        {
            UI_MOVED: (
                'import { client } from "../db/client";\n'
                'import { client as again } from "../db/client";\n'
            )
        },
    )
    head = commit_all(repo, "edited move with two occurrences", home=home)
    assert blob_id(repo, base, UI_FILE, home=home) != blob_id(
        repo, head, UI_MOVED, home=home
    )
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    diff = differential_by_identity(report)
    base_entry = diff[identity_key(_file_ident(UI_FILE))]
    head_entry = diff[identity_key(_file_ident(UI_MOVED))]
    assert base_entry["status"] == "rename_ambiguous"
    assert head_entry["status"] == "worsened"
    assert head_entry["reason"] == "rename_ambiguous"
    assert head_entry["head_occurrences"] == 2
    assert "resolved" not in {item["status"] for item in report["differential"]}


def test_edited_move_is_rename_ambiguous_never_resolved(tmp_path: Path) -> None:
    """An edited move cannot be told from delete-plus-add: both the base
    identity and the same-edge head finding are rename_ambiguous, never
    resolved.

    Falsifier: treating the disappearance as resolved because the old path
    is gone, while the edited file still has the forbidden edge.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {DB_FILE: "export const client = 1;\n", UI_FILE: VIOLATION_SRC})
    base = commit_all(repo, "before edited move", home=home)
    delete_paths(repo, [UI_FILE])
    write_files(
        repo,
        {UI_MOVED: VIOLATION_SRC + "export const edited = true;\n"},
    )
    head = commit_all(repo, "edited move", home=home)
    assert blob_id(repo, base, UI_FILE, home=home) != blob_id(
        repo, head, UI_MOVED, home=home
    )
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    diff = differential_by_identity(report)
    assert diff[identity_key(_file_ident(UI_FILE))]["status"] == "rename_ambiguous"
    assert diff[identity_key(_file_ident(UI_MOVED))]["status"] == "rename_ambiguous"
    assert "resolved" not in {item["status"] for item in report["differential"]}
    assert "new" not in {item["status"] for item in report["differential"]}
