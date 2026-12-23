"""Package and path selector matching, with positive and negative edges."""

from __future__ import annotations

from pathlib import Path

from tests.arch_scan_support import (
    commit_all,
    default_policy_obj,
    findings_by_identity,
    identity,
    identity_key,
    init_repo,
    parse_report,
    run_scan,
    write_files,
    write_policy,
)

APP = "src/ui/app.ts"
OTHER = "src/ui/other.ts"


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def test_package_and_path_selectors_match_only_promised_targets(
    tmp_path: Path,
) -> None:
    """to_packages pg matches pg/lib/pool and does not match pgx or @scope/pg.
    @scope/pkg matches itself and its subpaths. Directory selector src/db/
    does not match src/dbx/. An exact-file selector matches only that file.
    Positive and negative edges live in the same repository.

    Falsifier: prefix matching that treats pgx as pg, directory matching that
    treats src/dbx as under src/db/, or an exact selector that matches a
    sibling file.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {
            "src/db/client.ts": "export const client = 1;\n",
            "src/db/other.ts": "export const other = 1;\n",
            "src/dbx/secret.ts": "export const secret = 1;\n",
            APP: "export const ui = 1;\n",
            OTHER: "export const otherUi = 1;\n",
        },
    )
    base = commit_all(repo, "base", home=home)
    write_files(
        repo,
        {
            APP: (
                'import pool from "pg/lib/pool";\n'
                'import pgx from "pgx";\n'
                'import scopedPg from "@scope/pg";\n'
                'import pkg from "@scope/pkg";\n'
                'import sub from "@scope/pkg/sub";\n'
                'import { client } from "../db/client";\n'
                'import { other } from "../db/other";\n'
                'import { secret } from "../dbx/secret";\n'
            ),
            OTHER: 'import { client } from "../db/client";\n',
        },
    )
    head = commit_all(repo, "selector cases", home=home)
    policy, pin = write_policy(
        tmp_path / "policy.json",
        default_policy_obj(
            rules=[
                {
                    "id": "pkg-pg",
                    "kind": "forbidden-dependency",
                    "from": ["src/ui/"],
                    "to_packages": ["pg"],
                },
                {
                    "id": "pkg-scoped",
                    "kind": "forbidden-dependency",
                    "from": ["src/ui/"],
                    "to_packages": ["@scope/pkg"],
                },
                {
                    "id": "dir-db",
                    "kind": "forbidden-dependency",
                    "from": ["src/ui/"],
                    "to": ["src/db/"],
                },
                {
                    "id": "exact-from",
                    "kind": "forbidden-dependency",
                    "from": [APP],
                    "to": ["src/db/"],
                },
                {
                    "id": "exact-to",
                    "kind": "forbidden-dependency",
                    "from": ["src/ui/"],
                    "to": ["src/db/client.ts"],
                },
            ]
        ),
    )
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
    found = findings_by_identity(report["snapshots"]["head"])

    def has(rule_id: str, source: str, target: str) -> bool:
        ident = identity(
            source_path=source, target=target, edge_kind="import", rule_id=rule_id
        )
        return identity_key(ident) in found

    assert has("pkg-pg", APP, "package:pg/lib/pool")
    assert not has("pkg-pg", APP, "package:pgx")
    assert not has("pkg-pg", APP, "package:@scope/pg")
    assert has("pkg-scoped", APP, "package:@scope/pkg")
    assert has("pkg-scoped", APP, "package:@scope/pkg/sub")
    assert has("dir-db", APP, "path:src/db/client.ts")
    assert has("dir-db", APP, "path:src/db/other.ts")
    assert not has("dir-db", APP, "path:src/dbx/secret.ts")
    assert has("exact-from", APP, "path:src/db/client.ts")
    assert not has("exact-from", OTHER, "path:src/db/client.ts")
    assert has("exact-to", APP, "path:src/db/client.ts")
    assert has("exact-to", OTHER, "path:src/db/client.ts")
    assert not has("exact-to", APP, "path:src/db/other.ts")
