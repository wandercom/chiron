"""Public scanner regressions for exact lexical and recursive inventory boundaries."""

import json

import pytest

from factory_core.arch_lexer import edges
from factory_runtime import arch_scan, cli
from tests.arch_scan_support import (
    commit_all,
    default_policy_obj,
    delete_paths,
    git_text,
    init_repo,
    run_git,
    write_files,
    write_policy,
)


@pytest.mark.parametrize("prefix", [
    b"const ratio = receiver.return / 4;\n",
    b"const ratio = receiver.value / 4;\n",
    b'function probe() { return /require("not-a-module")/; }\n',
])
def test_regex_goal_distinguishes_property_operand_from_keyword(prefix):
    token = b'"pg"'
    data = prefix + b'import query from ' + token + b';'
    found, = edges(data, tsx=False)
    assert found == ("import", "pg", {
        "start_byte": data.index(token), "end_byte": data.index(token) + len(token),
        "line": 2, "column": 19,
    })


@pytest.mark.parametrize("separator", [
    "\n",
    "\u2028",
    " /* newline\n*/ ",
    "; ",
])
def test_regex_after_completed_break_does_not_invent_dependency(separator):
    prefix = f'while (true) {{ break{separator}/require("not-a-module")/.test(""); }}\n'
    tail = 'import "pg";'
    data = (prefix + tail).encode()
    found, = edges(data, tsx=False)
    assert found == ("import", "pg", {
        "start_byte": len(prefix.encode()) + 7, "end_byte": len(prefix.encode()) + 11,
        "line": 2 if separator == "; " else 3, "column": 8,
    })


@pytest.mark.parametrize("separator", [" ", "\u2003", "\u202f"])
def test_ecmascript_space_separators_keep_original_byte_offsets(separator):
    prepared = f"import{separator}x{separator}from{separator}".encode()
    data = prepared + b'"pg";'
    assert list(edges(data, tsx=False)) == [
        ("import", "pg", {
            "start_byte": len(prepared), "end_byte": len(prepared) + 4,
            "line": 1, "column": len(prepared) + 1,
        }),
    ]


@pytest.fixture
def repository(tmp_path):
    home = tmp_path / "git-home"
    home.mkdir()
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    policy, pin = write_policy(tmp_path / "policy.json", default_policy_obj())
    return repo, home, policy, pin


def command(repository, base, head):
    repo, _, policy, pin = repository
    return [
        "arch-scan", "--repo", str(repo), "--base", base, "--head", head,
        "--policy", str(policy), "--policy-sha256", pin,
    ]


def report(repository, base, head, capsys):
    assert cli.main(command(repository, base, head)) == 0
    captured = capsys.readouterr()
    assert not captured.err
    return json.loads(captured.out)


@pytest.mark.parametrize(("specifier", "is_scalar"), [
    (r"../db/\uD83D\uDE00.json", True),
    (r"../db/\u{1F600}.json", True),
    ("../db/😀.json", True),
    (r"../db/\uD83D.json", False),
    (r"../db/\uD83G\uDE00.json", False),
])
def test_unicode_literal_resolves_exact_non_typescript_leaf(
    repository, capsys, specifier, is_scalar,
):
    repo, home, _, _ = repository
    prefix = b"import resource from "
    quoted = f'"{specifier}"'.encode()
    source = prefix + quoted + b";"
    write_files(repo, {"src/ui/app.ts": source, "src/db/😀.json": "{}\n"})
    commit = commit_all(repo, "inert module specimen", home=home)
    snapshot = report(repository, commit, commit, capsys)["snapshots"]["head"]

    if not is_scalar:
        assert snapshot["scope"]["status"] == "partial"
        assert not snapshot["findings"]
        assert {row["reason"] for row in snapshot["scope"]["partial"]} == {"unparseable"}
        return

    assert snapshot["scope"]["status"] == "conclusive"
    finding, = snapshot["findings"]
    assert finding["identity"]["target"] == "path:src/db/😀.json"
    occurrence, = finding["occurrences"]
    assert occurrence["specifier"] == "../db/😀.json"
    assert occurrence["span"] == {
        "start_byte": len(prefix), "end_byte": len(prefix) + len(quoted),
        "line": 1, "column": len(prefix) + 1,
    }


@pytest.mark.parametrize(("head_case", "expected"), [
    ("deletion-only", ["resolved", "resolved"]),
    ("unchanged-copy", ["inherited", "resolved"]),
    ("one-new-exact-copy", ["rename_ambiguous", "rename_ambiguous", "rename_ambiguous"]),
    ("unknown-head-path", ["coverage_lost", "coverage_lost"]),
])
def test_identical_old_sources_need_a_supported_destination(
    repository, capsys, head_case, expected,
):
    repo, home, _, _ = repository
    violation = 'import "pg";'
    write_files(repo, {"src/ui/alpha.ts": violation, "src/ui/beta.ts": violation})
    base = commit_all(repo, "two identical sources", home=home)
    delete_paths(repo, ["src/ui/alpha.ts"])
    if head_case != "unchanged-copy":
        delete_paths(repo, ["src/ui/beta.ts"])
    if head_case == "one-new-exact-copy":
        write_files(repo, {"src/ui/gamma.ts": violation})
    elif head_case == "unknown-head-path":
        write_files(repo, {"src/ui/gamma.ts": b"import \xff"})
    head = commit_all(repo, "change destination inventory", home=home)
    observed = report(repository, base, head, capsys)
    assert sorted(row["status"] for row in observed["differential"]) == sorted(expected)


def test_tree_budget_counts_metadata_before_ts_and_publishes_no_partial_report(
    repository, capsys, monkeypatch,
):
    repo, home, _, _ = repository
    write_files(repo, {
        "src/ui/source.ts": 'import "../db/record.json";',
        "src/db/record.json": "{}",
    })
    small = commit_all(repo, "local literal target", home=home)
    write_files(repo, {f"pinned-notes/entry-{i:03}.txt": "untouched" for i in range(24)})
    big = commit_all(repo, "only nonsource tree metadata grows", home=home)

    def listing(commit):
        tree = git_text(repo, ["rev-parse", f"{commit}^{{tree}}"], home=home)
        return run_git(repo, ["ls-tree", "-rlz", "--full-tree", tree], home=home).stdout

    cap = len(listing(small))
    assert 0 < cap < len(listing(big))
    # Use the real bounded object reader on a small controlled Git object store.
    monkeypatch.setattr(arch_scan, "_MAX_INVENTORY_BYTES", cap, raising=False)
    result = report(repository, small, small, capsys)
    assert result["snapshots"]["head"]["scope"]["files_scanned"] == 1
    assert result["snapshots"]["head"]["findings"][0]["identity"]["target"] == (
        "path:src/db/record.json"
    )
    code = cli.main(command(repository, small, big))
    captured = capsys.readouterr()
    assert (code != 0, not captured.out) == (True, True)
    assert "snapshot-too-large" in captured.err and "tree metadata" in captured.err


@pytest.mark.parametrize(("statement", "separator"), [
    ("break outer", "\n"),
    ("continue outer", " /* newline\n */ "),
    ("debugger", "\u2029"),
])
def test_completed_statement_separates_regex_from_literal_dependency(statement, separator):
    prefix = f'outer: while (state) {{ {statement}{separator}/require("inert")/.test(""); }}\n'
    data = prefix.encode() + b'import "pg";'
    found, = edges(data, tsx=False)
    assert found[:2] == ("import", "pg")
    start = len(prefix.encode()) + 7
    assert found[2]["start_byte"] == start
    assert found[2]["end_byte"] == start + len(b'"pg"')


@pytest.mark.parametrize("prefix", [
    'outer: while (state) { break\nouter / require("real"); }',
    'outer: while (state) { continue\nouter\n / require("real"); }',
    'let x = receiver.debugger / require("real");',
    'let x = receiver.break / require("real");',
    'class X { #debugger=1; probe() { return this.#debugger\n / require("real"); } }',
])
def test_no_label_bleed_or_member_keyword_does_not_hide_division_operand(prefix):
    data = prefix.encode()
    found, = edges(data, tsx=False)
    assert found[:2] == ("require", "real")
    start = data.index(b'"real"')
    assert found[2]["start_byte"] == start
    assert found[2]["end_byte"] == start + len(b'"real"')


@pytest.mark.parametrize("label", ["\u037a", "\u0e33", r"\u{invalid}"])
def test_uncertified_restricted_label_never_yields_regex_dependency(
    repository, capsys, label,
):
    repo, home, _, _ = repository
    outer = "outer" if label.startswith("\\") else label
    source = f'{outer}: while (state) {{ break {label}\n/require("pg")/.test(""); }}'
    write_files(repo, {
        "src/ui/ambiguous.ts": source,
        "src/ui/known.ts": b'require("pg");',
    })
    commit = commit_all(repo, "inert restricted label", home=home)
    snapshot = report(repository, commit, commit, capsys)["snapshots"]["head"]
    assert snapshot["scope"]["status"] == "partial"
    assert [row["reason"] for row in snapshot["scope"]["partial"]] == ["unparseable"]
    finding, = snapshot["findings"]
    occurrence, = finding["occurrences"]
    assert occurrence["span"] == {
        "start_byte": 8, "end_byte": 12, "line": 1, "column": 9,
    }


@pytest.mark.parametrize(("label", "keyword_gap", "slash_gap", "is_regex"), [
    ("π", " ", "\n", True), ("n\u200c", " ", "\n", True),
    ("ascii", " ", "\n", True), ("\u037a", "\n", "\n", False),
    ("\u0e33", "\n", "\n", False), ("\u037a", " ", "; ", True),
])
def test_known_restricted_label_or_line_boundary_preserves_real_anchor(
    label, keyword_gap, slash_gap, is_regex,
):
    slash = '/require("inert")/.test(""); require("real");' if is_regex else '/ require("real");'
    data = f'{label}: while (state) {{ break{keyword_gap}{label}{slash_gap}{slash} }}'.encode()
    found, = edges(data, tsx=False)
    assert found[:2] == ("require", "real")
    offset = data.index(b'"real"')
    assert found[2]["start_byte"] == offset
    assert found[2]["end_byte"] == offset + len(b'"real"')


@pytest.mark.parametrize("source", [
    'require: while (state) { break require\n("inert"); }',
    'require: while (state) { continue require /* line\nbreak */ (value); }',
    'require: while (state) { break require; ("inert"); }',
    'class C { #require(value) {} run() { this.#require("inert"); this.#require?.(value); } }',
    'class C { #import(value) {} run() { this.#import(value); this.#import?.("inert"); } }',
    'const o = {}; o.require("inert"); o?.import(value); o["require"]("inert");',
    'require: while (state) { break\nrequire\n("real"); }',
])
def test_loader_names_in_private_members_or_restricted_labels(source):
    if not source.endswith('require\n("real"); }'):
        source += '\nrequire\n("real");'
    data = source.encode()
    found, = edges(data, tsx=False)
    assert found[:2] == ("require", "real")
    offset = data.index(b'"real"')
    assert found[2]["start_byte"] == offset
    assert found[2]["end_byte"] == offset + len(b'"real"')


def test_real_nonliteral_import_next_to_private_member_remains_gap():
    data = b'class C { #import(x) {} run() { this.#import(x); import(target); } }'
    found, = edges(data, tsx=False)
    assert found[:2] == ("dynamic-specifier", None)
    assert data[found[2]["start_byte"]:found[2]["end_byte"]] == b"target"
