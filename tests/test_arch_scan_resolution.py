"""Target resolution candidates, scan extensions, and listed edge forms."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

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

UI_TS = "src/ui/app.ts"


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def _scan_head(
    tmp_path: Path, files: dict[str, str], importer: str, specifier: str
) -> dict[str, Any]:
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(repo, {importer: "export const ui = 1;\n", **files})
    base = commit_all(repo, "base", home=home)
    write_files(repo, {importer: f'import {{ target }} from "{specifier}";\n'})
    head = commit_all(repo, "add import", home=home)
    policy, pin = write_policy(
        tmp_path / "policy.json",
        default_policy_obj(
            rules=[
                {
                    "id": "ui-must-not-reach-db",
                    "kind": "forbidden-dependency",
                    "from": ["src/ui/"],
                    "to": ["src/db/"],
                }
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
    assert report["snapshots"]["head"]["scope"]["status"] == "conclusive"
    return report


RESOLUTION_CASES: list[tuple[str, dict[str, str], str, str, str]] = [
    (
        "tsx-candidate",
        {"src/db/view.tsx": "export const target = 1;\n"},
        UI_TS,
        "../db/view",
        "path:src/db/view.tsx",
    ),
    (
        "directory-index",
        {"src/db/dir/index.ts": "export const target = 1;\n"},
        UI_TS,
        "../db/dir",
        "path:src/db/dir/index.ts",
    ),
    (
        "dts-candidate",
        {"src/db/types.d.ts": "export const target = 1;\n"},
        UI_TS,
        "../db/types",
        "path:src/db/types.d.ts",
    ),
    (
        "js-specifier-to-ts",
        {"src/db/client.ts": "export const target = 1;\n"},
        UI_TS,
        "../db/client.js",
        "path:src/db/client.ts",
    ),
    (
        "mjs-specifier-to-mts",
        {"src/db/mod.mts": "export const target = 1;\n"},
        UI_TS,
        "../db/mod.mjs",
        "path:src/db/mod.mts",
    ),
    (
        "tsx-importer-scanned",
        {"src/db/client.ts": "export const target = 1;\n"},
        "src/ui/app.tsx",
        "../db/client",
        "path:src/db/client.ts",
    ),
    (
        "mts-importer-scanned",
        {"src/db/client.ts": "export const target = 1;\n"},
        "src/ui/app.mts",
        "../db/client",
        "path:src/db/client.ts",
    ),
    (
        "ts-beats-directory-index",
        {
            "src/db/both.ts": "export const target = 1;\n",
            "src/db/both/index.ts": "export const target = 2;\n",
        },
        UI_TS,
        "../db/both",
        "path:src/db/both.ts",
    ),
]


@pytest.mark.parametrize(
    ("case_name", "files", "importer", "specifier", "expected_target"),
    RESOLUTION_CASES,
    ids=[row[0] for row in RESOLUTION_CASES],
)
def test_relative_specifier_resolves_to_promised_target(
    tmp_path: Path,
    case_name: str,
    files: dict[str, str],
    importer: str,
    specifier: str,
    expected_target: str,
) -> None:
    """A relative specifier resolves by the contract candidate list, including
    .tsx, directory index, .d.ts, .js→.ts, .mjs→.mts, scanned .tsx/.mts
    importers, and .ts winning over a directory index.

    Falsifier: skipping a listed candidate, scanning only .ts importers, or
    preferring index.ts when the .ts file also exists.
    """
    report = _scan_head(tmp_path, files, importer, specifier)
    ident = identity(
        source_path=importer, target=expected_target, edge_kind="import"
    )
    head_findings = findings_by_identity(report["snapshots"]["head"])
    assert identity_key(ident) in head_findings, case_name
    assert head_findings[identity_key(ident)]["occurrences"][0]["specifier"] == specifier
    if case_name == "ts-beats-directory-index":
        losing = identity(
            source_path=importer,
            target="path:src/db/both/index.ts",
            edge_kind="import",
        )
        assert identity_key(losing) not in head_findings


EDGE_FORMS: list[tuple[str, str, str, str]] = [
    (
        "import-type",
        'import type { client } from "../db/client";\n',
        "import",
        "../db/client",
    ),
    (
        "side-effect-import",
        'import "../db/client";\n',
        "import",
        "../db/client",
    ),
    (
        "import-equals-require",
        'import client = require("../db/client");\n',
        "import",
        "../db/client",
    ),
    (
        "export-star-from",
        'export * from "../db/client";\n',
        "export-from",
        "../db/client",
    ),
]


@pytest.mark.parametrize(
    ("case_name", "source", "edge_kind", "specifier"),
    EDGE_FORMS,
    ids=[row[0] for row in EDGE_FORMS],
)
def test_listed_edge_forms_produce_findings(
    tmp_path: Path,
    case_name: str,
    source: str,
    edge_kind: str,
    specifier: str,
) -> None:
    """import type, side-effect import, import-equals-require and export *
    from are scanned edge forms with the contract edge_kind.

    Falsifier: recognizing only `import ... from` and missing a listed form.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {
            "src/db/client.ts": "export const client = 1;\n",
            UI_TS: "export const ui = 1;\n",
        },
    )
    base = commit_all(repo, "base", home=home)
    write_files(repo, {UI_TS: source})
    head = commit_all(repo, case_name, home=home)
    policy, pin = write_policy(tmp_path / "policy.json", default_policy_obj())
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
    ident = identity(
        source_path=UI_TS, target="path:src/db/client.ts", edge_kind=edge_kind
    )
    head_findings = findings_by_identity(report["snapshots"]["head"])
    assert identity_key(ident) in head_findings
    assert head_findings[identity_key(ident)]["occurrences"][0]["specifier"] == specifier
