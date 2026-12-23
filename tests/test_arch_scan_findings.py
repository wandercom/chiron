"""True violations, allowed dependencies, and import-looking mimics.

Each test names the user expectation and the wrong behavior that turns it red.
Attestation ids and spans are computed from fixture bytes and Git plumbing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.arch_scan_support import (
    RULE_ID,
    assert_coverage_map,
    assert_sorted_findings,
    assert_summary_counts,
    blob_id,
    commit_all,
    default_policy_obj,
    differential_by_identity,
    findings_by_identity,
    identity,
    identity_key,
    init_repo,
    merge_base,
    occurrence,
    parse_report,
    run_scan,
    specifier_span,
    tree_id,
    write_files,
    write_policy,
)

UI_FILE = "src/ui/app.ts"
DB_FILE = "src/db/client.ts"
LIB_FILE = "src/lib/util.ts"
FILE_SPEC = "../db/client"
PKG_SPEC = "pg"


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def _policy(tmp_path: Path) -> tuple[Path, str]:
    return write_policy(tmp_path / "policy.json", default_policy_obj())


def _seed_base(repo: Path, home: Path) -> str:
    write_files(
        repo,
        {
            DB_FILE: "export const client = 1;\n",
            UI_FILE: "export const ui = 1;\n",
            LIB_FILE: "export const lib = 1;\n",
        },
    )
    return commit_all(repo, "base", home=home)


def _scan(
    repo: Path,
    home: Path,
    base: str,
    head: str,
    policy: Path,
    pin: str,
) -> dict[str, Any]:
    proc = run_scan(
        repo=repo,
        base=base,
        head=head,
        policy=policy,
        policy_sha256=pin,
        home=home,
    )
    report = parse_report(proc)
    assert report["schema"] == "factory-arch-scan/1"
    assert report["mode"] == "code-differential"
    assert report["requested"] == {"base": base, "head": head}
    mb = merge_base(repo, base, head, home=home)
    assert report["snapshots"]["base"]["commit"] == mb
    assert report["snapshots"]["head"]["commit"] == head
    assert report["snapshots"]["base"]["tree"] == tree_id(repo, mb, home=home)
    assert report["snapshots"]["head"]["tree"] == tree_id(repo, head, home=home)
    assert report["snapshots"]["base"]["policy"]["sha256"] == pin
    assert report["snapshots"]["head"]["policy"]["sha256"] == pin
    assert report["snapshots"]["base"]["policy"]["revision"] == "rev-1"
    assert report["snapshots"]["head"]["policy"]["revision"] == "rev-1"
    assert report["scanner"]["name"] == "arch-scan"
    assert report["scanner"]["version"] == "1"
    assert isinstance(report["scanner"]["config_sha256"], str)
    assert report["scanner"]["config_sha256"] != ""
    assert_summary_counts(report)
    assert_coverage_map(report)
    assert_sorted_findings(report["snapshots"]["base"]["findings"])
    assert_sorted_findings(report["snapshots"]["head"]["findings"])
    return report


def test_forbidden_file_and_package_edges_are_new_with_exact_attestation(
    tmp_path: Path,
) -> None:
    """A forbidden file edge and a forbidden package edge added after the base
    are reported as new, with identity and attestation taken from the head
    commit objects and the quoted specifier bytes.

    Falsifier: the scanner reports nothing, reports the wrong target or
    specifier, or attests a blob/span that is not the committed source bytes.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    base = _seed_base(repo, home)
    ui_src = (
        'import { client } from "../db/client";\n'
        'import pg from "pg";\n'
        "export const ui = client;\n"
    )
    write_files(repo, {UI_FILE: ui_src})
    head = commit_all(repo, "add forbidden edges", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    assert report["snapshots"]["base"]["scope"]["status"] == "conclusive"
    assert report["snapshots"]["head"]["scope"]["status"] == "conclusive"
    assert report["snapshots"]["base"]["findings"] == []

    ui_bytes = ui_src.encode("utf-8")
    head_tree = tree_id(repo, head, home=home)
    ui_blob = blob_id(repo, head, UI_FILE, home=home)
    file_ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    pkg_ident = identity(source_path=UI_FILE, target="package:pg", edge_kind="import")
    head_findings = findings_by_identity(report["snapshots"]["head"])
    assert identity_key(file_ident) in head_findings
    assert identity_key(pkg_ident) in head_findings

    file_occ = head_findings[identity_key(file_ident)]["occurrences"]
    pkg_occ = head_findings[identity_key(pkg_ident)]["occurrences"]
    assert file_occ == [
        occurrence(
            commit=head,
            tree=head_tree,
            blob=ui_blob,
            span=specifier_span(ui_bytes, FILE_SPEC),
            specifier=FILE_SPEC,
        )
    ]
    assert pkg_occ == [
        occurrence(
            commit=head,
            tree=head_tree,
            blob=ui_blob,
            span=specifier_span(ui_bytes, PKG_SPEC),
            specifier=PKG_SPEC,
        )
    ]
    quoted = ui_bytes[
        file_occ[0]["span"]["start_byte"] : file_occ[0]["span"]["end_byte"]
    ]
    assert quoted == b'"../db/client"'

    diff = differential_by_identity(report)
    assert diff[identity_key(file_ident)]["status"] == "new"
    assert diff[identity_key(pkg_ident)]["status"] == "new"
    assert diff[identity_key(file_ident)]["base_occurrences"] == 0
    assert diff[identity_key(file_ident)]["head_occurrences"] == 1
    assert report["summary"]["new"] == 2
    assert report["summary"]["inherited"] == 0


def test_allowed_dependency_outside_from_to_is_not_a_finding(tmp_path: Path) -> None:
    """Imports outside the rule's from/to produce no finding, in the same
    repository where a forbidden edge is found.

    Falsifier: a scanner that reports every import, or that reports nothing,
    fails one side of this pair.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    base = _seed_base(repo, home)
    write_files(
        repo,
        {
            UI_FILE: 'import { client } from "../db/client";\n',
            LIB_FILE: 'import { client } from "../db/client";\nimport pg from "pg";\n',
        },
    )
    head = commit_all(repo, "ui violation and allowed lib imports", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    head_findings = findings_by_identity(report["snapshots"]["head"])
    violation = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    assert identity_key(violation) in head_findings
    for finding in report["snapshots"]["head"]["findings"]:
        assert finding["identity"]["source_path"] != LIB_FILE
        assert finding["identity"]["rule_id"] == RULE_ID
    assert len(report["snapshots"]["head"]["findings"]) == 1
    diff = differential_by_identity(report)
    assert diff[identity_key(violation)]["status"] == "new"
    assert report["summary"]["new"] == 1


def test_comment_string_template_and_regex_mimics_yield_no_edge(
    tmp_path: Path,
) -> None:
    """Import-looking text inside comments, strings, template literals
    (including nested templates inside and around interpolations) and a regex
    literal yields no edge, while a real import in the same file still does.

    Falsifier: a lexer that treats comment or string text as code reports a
    mimic as a finding; a scanner that reports nothing misses the real import.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    base = _seed_base(repo, home)
    ui_src = """\
// import { client } from "../db/client";
/* import pg from "pg"; */
const single = 'import { client } from "../db/client"';
const double = "import pg from \\"pg\\"";
const tmpl = `import { client } from "../db/client"`;
const around = `before ${single} after import pg from "pg"`;
const inside = `x ${"import pg from \\"pg\\""} y`;
const nested = `outer ${`import { client } from "../db/client"`} end`;
const re = /import pg from "pg"/;
import { client } from "../db/client";
export const ui = client;
"""
    write_files(repo, {UI_FILE: ui_src})
    head = commit_all(repo, "mimics plus one real import", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    assert report["snapshots"]["head"]["scope"]["status"] == "conclusive"
    head_findings = report["snapshots"]["head"]["findings"]
    assert len(head_findings) == 1
    finding = head_findings[0]
    assert finding["identity"] == identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    ui_bytes = ui_src.encode("utf-8")
    real_span = specifier_span(
        ui_bytes, FILE_SPEC, occurrence=ui_bytes.count(b'"../db/client"') - 1
    )
    mimic_span = specifier_span(ui_bytes, FILE_SPEC, occurrence=0)
    assert real_span != mimic_span
    assert finding["occurrences"][0]["span"] == real_span
    assert finding["occurrences"][0]["specifier"] == FILE_SPEC
    assert finding["occurrences"][0]["blob"] == blob_id(repo, head, UI_FILE, home=home)
    diff = differential_by_identity(report)
    assert diff[identity_key(finding["identity"])]["status"] == "new"
    pkg = identity(source_path=UI_FILE, target="package:pg", edge_kind="import")
    assert identity_key(pkg) not in differential_by_identity(report)


def test_export_require_and_literal_dynamic_import_are_edges(tmp_path: Path) -> None:
    """export-from, require, and import() with one string literal are scanned
    edge kinds, each carrying that specifier.

    Falsifier: a scanner that only recognizes `import ... from` misses a
    forbidden re-export, require, or literal dynamic import.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    base = _seed_base(repo, home)
    ui_src = (
        'export { client } from "../db/client";\n'
        'const pg = require("pg");\n'
        'const loaded = import("../db/client");\n'
    )
    write_files(repo, {UI_FILE: ui_src})
    head = commit_all(repo, "other edge kinds", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    head_findings = findings_by_identity(report["snapshots"]["head"])
    export_ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="export-from"
    )
    require_ident = identity(
        source_path=UI_FILE, target="package:pg", edge_kind="require"
    )
    dynamic_ident = identity(
        source_path=UI_FILE,
        target="path:src/db/client.ts",
        edge_kind="dynamic-import",
    )
    assert identity_key(export_ident) in head_findings
    assert identity_key(require_ident) in head_findings
    assert identity_key(dynamic_ident) in head_findings
    ui_bytes = ui_src.encode("utf-8")
    assert head_findings[identity_key(export_ident)]["occurrences"][0]["span"] == (
        specifier_span(ui_bytes, FILE_SPEC, occurrence=0)
    )
    assert head_findings[identity_key(dynamic_ident)]["occurrences"][0]["span"] == (
        specifier_span(ui_bytes, FILE_SPEC, occurrence=1)
    )
    assert report["summary"]["new"] == 3


OTHER_DB = "src/db/other.ts"
TEXT_DB = "src/db/text.ts"
TEXT2_DB = "src/db/text2.ts"


def test_template_substitution_calls_are_edges_template_text_is_not(
    tmp_path: Path,
) -> None:
    """The expression inside a template substitution is code. A static
    require or dynamic import with one string literal inside ${...} yields
    its edge, with the span covering the quoted specifier. The same words
    as template text outside the substitution yield nothing.

    Falsifier: skipping calls inside ${...}, or treating template text as
    code and reporting the mimic strings as edges.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    write_files(
        repo,
        {
            DB_FILE: "export const client = 1;\n",
            OTHER_DB: "export const other = 1;\n",
            TEXT_DB: "export const text = 1;\n",
            TEXT2_DB: "export const text2 = 1;\n",
            UI_FILE: "export const ui = 1;\n",
            LIB_FILE: "export const lib = 1;\n",
        },
    )
    base = commit_all(repo, "base", home=home)
    ui_src = (
        'const foundReq = `${require("../db/client")}`;\n'
        'const foundDyn = `${import("../db/other")}`;\n'
        'const textReq = `require("../db/text")`;\n'
        'const textDyn = `import("../db/text2")`;\n'
        'const nested = `${"require(\\"../db/text\\")"}`;\n'
    )
    write_files(repo, {UI_FILE: ui_src})
    head = commit_all(repo, "substitution calls and template text", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    assert report["snapshots"]["head"]["scope"]["status"] == "conclusive"
    head_findings = findings_by_identity(report["snapshots"]["head"])
    req_ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="require"
    )
    dyn_ident = identity(
        source_path=UI_FILE, target="path:src/db/other.ts", edge_kind="dynamic-import"
    )
    assert identity_key(req_ident) in head_findings
    assert identity_key(dyn_ident) in head_findings
    ui_bytes = ui_src.encode()
    assert head_findings[identity_key(req_ident)]["occurrences"][0]["span"] == (
        specifier_span(ui_bytes, FILE_SPEC)
    )
    assert head_findings[identity_key(dyn_ident)]["occurrences"][0]["span"] == (
        specifier_span(ui_bytes, "../db/other")
    )
    targets = {
        finding["identity"]["target"]
        for finding in report["snapshots"]["head"]["findings"]
    }
    assert "path:src/db/text.ts" not in targets
    assert "path:src/db/text2.ts" not in targets
    assert report["summary"]["new"] == 2


def test_division_after_paren_call_or_identifier_keeps_scope_conclusive(
    tmp_path: Path,
) -> None:
    """Ordinary arithmetic division never makes a file unparseable. A slash
    after a closing parenthesis, a call result, or an identifier is division.
    A forbidden import in the same file is still reported, and head scope is
    conclusive with no partial entries.

    Falsifier: treating those slashes as regex starts so lexing fails and
    the file becomes partial or the finding disappears.
    """
    home = _home(tmp_path)
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    base = _seed_base(repo, home)
    ui_src = (
        'import { client } from "../db/client";\n'
        "const a = (1 + 2) / 3;\n"
        "const b = f() / 4;\n"
        "const n = 8;\n"
        "const c = n / 5;\n"
        "export const ui = client;\n"
    )
    write_files(repo, {UI_FILE: ui_src})
    head = commit_all(repo, "violation plus division", home=home)
    policy, pin = _policy(tmp_path)

    report = _scan(repo, home, base, head, policy, pin)
    assert report["snapshots"]["head"]["scope"]["status"] == "conclusive"
    assert report["snapshots"]["head"]["scope"]["partial"] == []
    ident = identity(
        source_path=UI_FILE, target="path:src/db/client.ts", edge_kind="import"
    )
    head_findings = findings_by_identity(report["snapshots"]["head"])
    assert identity_key(ident) in head_findings
    ui_bytes = ui_src.encode()
    assert head_findings[identity_key(ident)]["occurrences"][0]["span"] == (
        specifier_span(ui_bytes, FILE_SPEC)
    )
    assert differential_by_identity(report)[identity_key(ident)]["status"] == "new"
