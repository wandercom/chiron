"""Policy pin, schema, self-authorization and policy-only mode."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.arch_scan_support import (
    assert_refusal,
    assert_summary_counts,
    commit_all,
    default_policy_obj,
    differential_by_identity,
    identity,
    identity_key,
    init_repo,
    parse_report,
    run_scan,
    sha256_bytes,
    tree_id,
    write_files,
    write_policy,
)

UI_FILE = "src/ui/app.ts"
DB_FILE = "src/db/client.ts"
VIOLATION_SRC = 'import { client } from "../db/client";\nimport pg from "pg";\n'


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def _repo_with_violation(tmp_path: Path, home: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {DB_FILE: "export const client = 1;\n", UI_FILE: "export const ui = 1;\n"},
    )
    base = commit_all(repo, "clean base", home=home)
    write_files(repo, {UI_FILE: VIOLATION_SRC})
    head = commit_all(repo, "violation", home=home)
    return repo, base, head


def test_missing_policy_file_refuses_policy_missing(tmp_path: Path) -> None:
    """A missing policy file refuses with policy-missing, exit 2, empty stdout.

    Falsifier: succeeding with an empty report, or printing a report on refusal.
    """
    home = _home(tmp_path)
    repo, base, head = _repo_with_violation(tmp_path, home)
    missing = tmp_path / "no-such-policy.json"
    proc = run_scan(
        repo=repo,
        base=base,
        head=head,
        policy=missing,
        policy_sha256="0" * 64,
        home=home,
    )
    assert_refusal(proc, "policy-missing")


def test_policy_digest_mismatch_refuses(tmp_path: Path) -> None:
    """The pin must match the policy file's exact bytes.

    Falsifier: scanning under a policy whose digest does not match the pin.
    """
    home = _home(tmp_path)
    repo, base, head = _repo_with_violation(tmp_path, home)
    policy, pin = write_policy(tmp_path / "policy.json", default_policy_obj())
    wrong = "0" * 64 if pin != "0" * 64 else "1" * 64
    proc = run_scan(
        repo=repo,
        base=base,
        head=head,
        policy=policy,
        policy_sha256=wrong,
        home=home,
    )
    assert_refusal(proc, "policy-digest-mismatch")


MALFORMED_POLICIES: list[tuple[str, bytes]] = [
    ("not-json", b"{this is not json"),
    ("not-utf8", b"\xff\xfe not utf-8"),
    (
        "wrong-schema",
        json.dumps(
            {
                "schema": "factory-arch-policy/0",
                "revision": "rev-1",
                "rules": [],
            }
        ).encode(),
    ),
    (
        "unknown-key",
        json.dumps(
            {
                "schema": "factory-arch-policy/1",
                "revision": "rev-1",
                "rules": [],
                "extra": True,
            }
        ).encode(),
    ),
    (
        "empty-rule-id",
        json.dumps(
            {
                "schema": "factory-arch-policy/1",
                "revision": "rev-1",
                "rules": [
                    {
                        "id": "",
                        "kind": "forbidden-dependency",
                        "from": ["src/ui/"],
                        "to": ["src/db/"],
                    }
                ],
            }
        ).encode(),
    ),
    (
        "duplicate-rule-id",
        json.dumps(
            {
                "schema": "factory-arch-policy/1",
                "revision": "rev-1",
                "rules": [
                    {
                        "id": "dup",
                        "kind": "forbidden-dependency",
                        "from": ["src/ui/"],
                        "to": ["src/db/"],
                    },
                    {
                        "id": "dup",
                        "kind": "forbidden-dependency",
                        "from": ["src/ui/"],
                        "to_packages": ["pg"],
                    },
                ],
            }
        ).encode(),
    ),
    (
        "glob-selector",
        json.dumps(
            {
                "schema": "factory-arch-policy/1",
                "revision": "rev-1",
                "rules": [
                    {
                        "id": "glob",
                        "kind": "forbidden-dependency",
                        "from": ["src/ui/*"],
                        "to": ["src/db/"],
                    }
                ],
            }
        ).encode(),
    ),
]


@pytest.mark.parametrize(
    ("case_name", "data"),
    MALFORMED_POLICIES,
    ids=[name for name, _ in MALFORMED_POLICIES],
)
def test_malformed_policy_refuses(
    tmp_path: Path, case_name: str, data: bytes
) -> None:
    """Malformed JSON, wrong schema, unknown key, empty/duplicate rule id and
    a bad selector refuse with policy-malformed.

    Falsifier: treating a broken policy as an empty finding list.
    """
    home = _home(tmp_path)
    repo, base, head = _repo_with_violation(tmp_path, home)
    path = tmp_path / f"{case_name}.json"
    path.write_bytes(data)
    proc = run_scan(
        repo=repo,
        base=base,
        head=head,
        policy=path,
        policy_sha256=sha256_bytes(data),
        home=home,
    )
    assert_refusal(proc, "policy-malformed")


def test_empty_rules_policy_succeeds_with_no_findings(tmp_path: Path) -> None:
    """A valid empty-rules policy succeeds with no findings, so refusal is
    not confused with nothing found.

    Falsifier: refusing a valid policy that forbids nothing, or reporting
    findings when the policy has no rules.
    """
    home = _home(tmp_path)
    repo, base, head = _repo_with_violation(tmp_path, home)
    empty_policy, empty_pin = write_policy(
        tmp_path / "empty-rules.json",
        default_policy_obj(rules=[]),
    )
    report = parse_report(
        run_scan(
            repo=repo,
            base=base,
            head=head,
            policy=empty_policy,
            policy_sha256=empty_pin,
            home=home,
        )
    )
    assert report["snapshots"]["head"]["findings"] == []
    assert report["differential"] == []
    assert_summary_counts(report)
    assert report["summary"]["new"] == 0


def test_in_tree_policy_files_do_not_authorize_and_inside_path_refuses(
    tmp_path: Path,
) -> None:
    """Policy-looking files added in the head tree, including names that look
    like an allowlist, change nothing compared with the same code without
    them. Passing a policy path inside the repository refuses.

    Falsifier: reading an in-tree policy or allowlist as authority, or
    accepting a --policy path that resolves inside --repo.
    """
    home = _home(tmp_path)
    policy, pin = write_policy(tmp_path / "policy.json", default_policy_obj())

    plain = tmp_path / "plain"
    init_repo(plain, home=home)
    write_files(
        plain,
        {DB_FILE: "export const client = 1;\n", UI_FILE: "export const ui = 1;\n"},
    )
    plain_base = commit_all(plain, "base", home=home)
    write_files(plain, {UI_FILE: VIOLATION_SRC})
    plain_head = commit_all(plain, "violation", home=home)
    plain_report = parse_report(
        run_scan(
            repo=plain,
            base=plain_base,
            head=plain_head,
            policy=policy,
            policy_sha256=pin,
            home=home,
        )
    )

    stuffed = tmp_path / "stuffed"
    init_repo(stuffed, home=home)
    write_files(
        stuffed,
        {DB_FILE: "export const client = 1;\n", UI_FILE: "export const ui = 1;\n"},
    )
    stuffed_base = commit_all(stuffed, "base", home=home)
    write_files(
        stuffed,
        {
            UI_FILE: VIOLATION_SRC,
            "factory-arch-policy.json": json.dumps(default_policy_obj(rules=[])),
            "policy.json": json.dumps(
                {
                    "schema": "factory-arch-policy/1",
                    "revision": "self",
                    "rules": [],
                    "allow": [UI_FILE],
                }
            ),
            ".arch-scan-allowlist": UI_FILE + "\n",
            "arch-scan-policy.json": json.dumps(default_policy_obj(rules=[])),
        },
    )
    stuffed_head = commit_all(stuffed, "violation plus in-tree policy files", home=home)
    stuffed_report = parse_report(
        run_scan(
            repo=stuffed,
            base=stuffed_base,
            head=stuffed_head,
            policy=policy,
            policy_sha256=pin,
            home=home,
        )
    )

    def finding_keys(report: dict[str, Any]) -> set[tuple[str, str, str, str]]:
        return {
            identity_key(finding["identity"])
            for finding in report["snapshots"]["head"]["findings"]
        }

    assert finding_keys(plain_report) == finding_keys(stuffed_report)
    assert finding_keys(plain_report) == {
        identity_key(
            identity(
                source_path=UI_FILE,
                target="path:src/db/client.ts",
                edge_kind="import",
            )
        ),
        identity_key(
            identity(source_path=UI_FILE, target="package:pg", edge_kind="import")
        ),
    }
    plain_status = {
        identity_key(entry["identity"]): entry["status"]
        for entry in plain_report["differential"]
    }
    stuffed_status = {
        identity_key(entry["identity"]): entry["status"]
        for entry in stuffed_report["differential"]
    }
    assert plain_status == stuffed_status

    inside = stuffed / "inside-policy.json"
    inside_path, inside_pin = write_policy(inside, default_policy_obj())
    proc = run_scan(
        repo=stuffed,
        base=stuffed_base,
        head=stuffed_head,
        policy=inside_path,
        policy_sha256=inside_pin,
        home=home,
    )
    assert_refusal(proc, "policy-inside-repository")


def test_policy_only_mode_and_both_vary_refusal(tmp_path: Path) -> None:
    """Same commit under two policies is policy-only: commit and tree match,
    statuses are only inherited, policy_introduced or policy_retired.
    --base-policy with different commits refuses.

    Falsifier: attributing a policy change to new/resolved code, or accepting
    policy-only flags while base and head commits differ.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {DB_FILE: "export const client = 1;\n", UI_FILE: "export const ui = 1;\n"},
    )
    commit_all(repo, "clean", home=home)
    write_files(repo, {UI_FILE: VIOLATION_SRC})
    commit = commit_all(repo, "file and package edges", home=home)

    base_policy, base_pin = write_policy(
        tmp_path / "base-policy.json",
        default_policy_obj(
            revision="base-rev",
            rules=[
                {
                    "id": "pkg-only",
                    "kind": "forbidden-dependency",
                    "from": ["src/ui/"],
                    "to_packages": ["pg"],
                }
            ],
        ),
    )
    head_policy, head_pin = write_policy(
        tmp_path / "head-policy.json",
        default_policy_obj(
            revision="head-rev",
            rules=[
                {
                    "id": "pkg-only",
                    "kind": "forbidden-dependency",
                    "from": ["src/ui/"],
                    "to_packages": ["pg"],
                },
                {
                    "id": "file-only",
                    "kind": "forbidden-dependency",
                    "from": ["src/ui/"],
                    "to": ["src/db/"],
                },
            ],
        ),
    )

    report = parse_report(
        run_scan(
            repo=repo,
            base=commit,
            head=commit,
            policy=head_policy,
            policy_sha256=head_pin,
            home=home,
            base_policy=base_policy,
            base_policy_sha256=base_pin,
        )
    )
    assert report["mode"] == "policy-only"
    assert report["snapshots"]["base"]["commit"] == commit
    assert report["snapshots"]["head"]["commit"] == commit
    tree = tree_id(repo, commit, home=home)
    assert report["snapshots"]["base"]["tree"] == tree
    assert report["snapshots"]["head"]["tree"] == tree
    assert report["snapshots"]["base"]["policy"]["sha256"] == base_pin
    assert report["snapshots"]["head"]["policy"]["sha256"] == head_pin
    assert report["snapshots"]["base"]["policy"]["revision"] == "base-rev"
    assert report["snapshots"]["head"]["policy"]["revision"] == "head-rev"
    assert_summary_counts(report)

    allowed = {"inherited", "policy_introduced", "policy_retired"}
    statuses = {entry["status"] for entry in report["differential"]}
    assert statuses <= allowed
    assert "new" not in statuses
    assert "worsened" not in statuses
    assert "resolved" not in statuses
    assert "coverage_lost" not in statuses
    assert "rename_ambiguous" not in statuses

    diff = differential_by_identity(report)
    pkg_ident = identity(
        source_path=UI_FILE,
        target="package:pg",
        edge_kind="import",
        rule_id="pkg-only",
    )
    file_ident = identity(
        source_path=UI_FILE,
        target="path:src/db/client.ts",
        edge_kind="import",
        rule_id="file-only",
    )
    assert diff[identity_key(pkg_ident)]["status"] == "inherited"
    assert diff[identity_key(file_ident)]["status"] == "policy_introduced"
    assert report["summary"]["inherited"] == 1
    assert report["summary"]["policy_introduced"] == 1

    retired_policy, retired_pin = write_policy(
        tmp_path / "retired-policy.json",
        default_policy_obj(revision="retired-rev", rules=[]),
    )
    retired = parse_report(
        run_scan(
            repo=repo,
            base=commit,
            head=commit,
            policy=retired_policy,
            policy_sha256=retired_pin,
            home=home,
            base_policy=head_policy,
            base_policy_sha256=head_pin,
        )
    )
    retired_statuses = {entry["status"] for entry in retired["differential"]}
    assert retired_statuses == {"policy_retired"}
    assert retired["summary"]["policy_retired"] == 2

    write_files(repo, {"src/ui/other.ts": "export const other = 1;\n"})
    other = commit_all(repo, "different head commit", home=home)
    proc = run_scan(
        repo=repo,
        base=commit,
        head=other,
        policy=head_policy,
        policy_sha256=head_pin,
        home=home,
        base_policy=base_policy,
        base_policy_sha256=base_pin,
    )
    assert_refusal(proc, "policy-and-code-both-vary")
