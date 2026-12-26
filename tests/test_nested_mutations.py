"""Portable review-scan controls. TypeScript is data in disposable, locally pinned trees."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from factory_core.manifest import digest_obj
from factory_core.mutation_calls import Unsupported
from factory_core.nested_mutation_calls import nested_calls
from factory_core.refactor_policy import Refusal
from factory_runtime.cli import main
from factory_runtime.mutation_policy import _parse
from tests.arch_scan_support import (
    blob_id,
    commit_all,
    default_policy_obj,
    git_text,
    init_repo,
    sha256_bytes,
    tree_id,
    write_files,
    write_policy,
)

_PATH = "src/ui/call.ts"
_ANCHOR = ".rule-review/rules/calls.json"
_ARCH = ".rule-review/rules/arch.json"
_IMPORT = 'import { seed } from "@fixture/owner";'
_CALL = "seed({ id: item.id })"
_TRUE = "seed({ id: item.id, onlyMissing: true })"
_RULE = {
    "id": "seed-rule",
    "kind": "required-atomic-argument",
    "from": ["src/"],
    "owner": "db",
    "module": "@fixture/owner",
    "export": "seed",
    "arity": 1,
    "argument": 0,
    "property": "onlyMissing",
    "value": True,
}
_DIRECT = {k: v for k, v in _RULE.items() if k not in ("argument", "property", "value")}
_DIRECT.update(kind="direct-foreign-mutation", export="write", arity=2)
_FLAT = {
    "schema": "factory-mutation-policy/1",
    "revision": "r1",
    "owners": [{"prefix": "src/", "owner": "ui"}, {"prefix": "src/db/", "owner": "db"}],
    "rules": [_RULE],
}
_NESTED = dict(_FLAT, schema="factory-mutation-policy/2", call_grammar="nested-explicit/1")


def _serve(body: str, name: str = "serve") -> str:
    return f"export async function {name}(item) {{ {body} }}"


def _invoke(argv: list[str], *, refused: str | None = None) -> str:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    if refused:
        assert code == 2 and not out.getvalue()
        assert err.getvalue() == f"factory review-scan refused ({refused})\n"
    else:
        assert code == 0 and not err.getvalue(), err.getvalue()
    return out.getvalue()


def _packet(argv: list[str]) -> dict:
    packet = json.loads(_invoke(argv))
    assert packet.pop("packet_digest") == digest_obj(packet)
    assert packet["disposition"] == "report-only"
    return packet


class TestMutationReview(unittest.TestCase):
    def pair(self, before, after, policy=_NESTED, *, edit=None, mode="pr"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.repo = self.home / "repo"
        init_repo(self.repo, home=self.home)
        arch, arch_pin = write_policy(self.home / "arch.json", default_policy_obj())
        calls, call_pin = write_policy(self.home / "calls.json", policy)
        self.anchor = calls.read_bytes()
        write_files(self.repo, {_ARCH: arch.read_bytes(), _ANCHOR: self.anchor, **before})
        self.base = commit_all(self.repo, "before", home=self.home)
        write_files(self.repo, after)
        if edit is not None:
            write_files(self.repo, {_ANCHOR: json.dumps(edit)})
        self.head = commit_all(self.repo, "after", home=self.home)
        self.common = [
            "review-scan", "--repo", str(self.repo), "--repo-id", "portable", "--mode", mode,
            "--base", self.base, "--expect-merge-base", self.base, "--head", self.head,
            "--path", "src", "--policy", str(arch), "--policy-sha256", arch_pin,
            "--anchor-path", _ARCH, "--anchor-sha256", arch_pin,
            "--anchor-blob", blob_id(self.repo, self.base, _ARCH, home=self.home),
        ]
        return self.common + [
            "--mutation-policy", str(calls), "--mutation-policy-sha256", call_pin,
            "--mutation-anchor-path", _ANCHOR, "--mutation-anchor-sha256", call_pin,
            "--mutation-anchor-blob", blob_id(self.repo, self.base, _ANCHOR, home=self.home),
        ]

    def test_foreign_and_in_owner_differ_only_by_caller_path(self):
        source = 'import { write } from "@fixture/owner";' + (
            "function applyRow(row) { { write(row.id, { key: row.key }); } }"
        )
        files = {_PATH: source, "src/db/call.ts": source}
        argv = self.pair({}, files, dict(_NESTED, rules=[_DIRECT]))
        lens = _packet(argv)["lenses"]["runtime_write_authority"]
        assert lens["status"] == "bounded" and lens["runtime_behavior"] == "not-run"
        new, = lens["findings"]
        safe, = lens["non_violations"]
        assert (new["source_owner"], new["status"], new["head"]["count"]) == ("ui", "new", 1)
        assert safe["source_owner"] == "db" and safe["head"]["count"] == 0
        assert safe["head"]["occurrences"][0]["reason"] == "in-owner"
        assert len(new["head"]["occurrences"][0]["arguments"]) == 2

    def test_awaited_literal_and_exact_byte_links_despite_head_policy_edit(self):
        body = _serve(f"if (item.good) {{ await {_CALL}; }}", "serveFixtureRow")
        source = (
            "// é ☃\r\n" + _IMPORT + "\r\n" + body + "\r\n"
            + _serve(f"await {_TRUE};", "control")
        ).encode()
        argv = self.pair({_PATH: "export {};"}, {_PATH: source}, edit=_FLAT)
        raw = _invoke(argv)
        sensitive = ("serveFixtureRow", "item.good", "@fixture/owner", "onlyMissing")
        assert all(s not in raw for s in sensitive)
        lens = _packet(argv)["lenses"]["runtime_write_authority"]
        policy = lens["policy"]
        assert policy["call_grammar"] == "nested-explicit/1"
        assert policy["projection_digest"] == digest_obj(_NESTED)
        assert policy["sha256"] == "sha256:" + sha256_bytes(self.anchor)
        assert policy["anchor"]["commit"] == self.base
        assert policy["head"]["blob"] != policy["anchor"]["blob"]
        row, = lens["findings"]
        assert row["authority_digest"] == digest_obj(policy)
        assert row["rule_digest"] == digest_obj(_RULE) == policy["rules"][0]["rule_digest"]
        assert row["head"]["commit"] == self.head
        assert row["head"]["tree"] == tree_id(self.repo, self.head, home=self.home)
        oid = blob_id(self.repo, self.head, _PATH, home=self.home)

        def read(proof, data=source):
            if data is source:
                assert proof["path"] == _PATH and proof["blob"] == oid
            span = proof["span"]
            lo, hi = span["start_byte"], span["end_byte"]
            assert 0 <= lo < hi <= len(data)
            assert proof["span_sha256"] == "sha256:" + sha256_bytes(data[lo:hi])
            assert span["line"] == 1 + data[:lo].count(b"\n")
            assert span["end_line"] == 1 + data[:hi - 1].count(b"\n")
            return data[lo:hi].decode()

        assert json.loads(read(policy["rules"][0], self.anchor)) == _RULE
        proof, = row["head"]["occurrences"]
        assert read(proof["declaration"]) == _IMPORT[:-1]
        assert read(proof["binding"]) == read(proof["callee"]) == "seed"
        assert read(proof["function"]) == body
        assert read(proof["function_name"]) == "serveFixtureRow"
        assert row["function_digest"] == proof["function_name"]["span_sha256"]
        blocks = [body[body.index("{"):], f"{{ await {_CALL}; }}"]
        assert [read(b) for b in proof["blocks"]] == blocks
        assert read(proof["call"]) == _CALL and read(proof["argument"]) == "{ id: item.id }"
        assert proof["reason"] == "missing-property" and read(proof["missing_at"]) == "}"
        safe, = lens["non_violations"]
        flag, = safe["head"]["occurrences"]
        assert read(flag["property"]) == "onlyMissing" and read(flag["literal"]) == "true"
        assert flag["reason"] == "literal-true" and "missing_at" not in flag

    def test_only_literal_flag_changes_between_nested_awaited_calls(self):
        before = _IMPORT + _serve(f"if (item.good) {{ await {_CALL}; }}")
        after = before.replace(_CALL, _TRUE)
        argv = self.pair({_PATH: before}, {_PATH: after})
        lens = _packet(argv)["lenses"]["runtime_write_authority"]
        row, = lens["history"]
        assert row["status"] == "resolved" and not (lens["uncertain"] or lens["findings"])
        assert row["base"]["occurrences"][0]["reason"] == "missing-property"
        assert row["head"]["occurrences"][0]["reason"] == "literal-true"

    def test_indexed_object_and_arity_come_from_the_merge_base(self):
        rule = dict(_RULE, argument=1, arity=2)
        policy = dict(_NESTED, rules=[rule])
        source = _IMPORT + _serve("await seed({onlyMissing:true}, {id:item.id});")
        edited = dict(_NESTED, rules=[dict(rule, argument=0)])
        argv = self.pair({}, {_PATH: source}, policy, edit=edited)
        # The two tips share a tree with the edit. Only their common parent has the pin.
        tree = tree_id(self.repo, self.head, home=self.home)
        tip = git_text(
            self.repo, ["commit-tree", tree, "-p", self.base, "-m", "base tip"], home=self.home
        )
        argv[argv.index("--base") + 1] = tip
        packet = _packet(argv)
        assert packet["subject"]["base"] == tip != packet["subject"]["merge_base"]
        lens = packet["lenses"]["runtime_write_authority"]
        assert lens["policy"]["anchor"]["commit"] == self.base
        row, = lens["findings"]
        assert row["head"]["occurrences"][0]["reason"] == "missing-property"
        assert row["rule_digest"] == digest_obj(rule)
        argv[argv.index("--mutation-anchor-blob") + 1] = blob_id(
            self.repo, tip, _ANCHOR, home=self.home
        )
        _invoke(argv, refused="anchor-mismatch")
        for invalid in ("seed({})", "seed(1,item)", "seed(...item, {})"):
            argv = self.pair({}, {_PATH: _IMPORT + _serve(invalid)}, policy)
            lens = _packet(argv)["lenses"]["runtime_write_authority"]
            assert lens["uncertain"] and not (lens["findings"] or lens["non_violations"])

    def test_wrapping_and_repetition_preserve_function_identity(self):
        call = f"await {_CALL};"
        before = _IMPORT + _serve(call) + _serve(call, "grow")
        after = _IMPORT + _serve(f"if (!item.skip) {{ {call} }}") + _serve(call * 2, "grow")
        packet = _packet(self.pair({_PATH: before}, {_PATH: after}, mode="portfolio"))
        lens = packet["lenses"]["runtime_write_authority"]
        old, = lens["history"]
        increment, = lens["findings"]
        assert old["status"] == "inherited" and old["head"]["count"] == 1
        assert increment["status"] == "worsened" and increment["head"]["count"] == 2
        assert old["function_digest"] != increment["function_digest"]
        assert any(c["evidence_id"] == old["id"] for c in packet["candidates"])

    def test_changed_flag_can_resolve_only_in_the_same_known_function(self):
        before = _IMPORT + _serve("return await " + _TRUE.replace("true", "false"))
        for name in ("serve", "moved"):
            after = _IMPORT + _serve("return await " + _TRUE, name)
            argv = self.pair({_PATH: before}, {_PATH: after})
            lens = _packet(argv)["lenses"]["runtime_write_authority"]
            if name == "serve":
                row, = lens["history"]
                assert row["status"] == "resolved"
                assert row["base"]["occurrences"][0]["reason"] == "literal-false"
            else:
                assert len(lens["uncertain"]) == 2
                assert {r["reason"] for r in lens["uncertain"]} == {"scope-ambiguous"}
                assert not (lens["findings"] or lens["history"] or lens["non_violations"])

    def test_equal_totals_cannot_hide_an_exchange_between_functions(self):
        left, right = "seed({id:1})", "seed({id:2})"
        before = _IMPORT + _serve(left, "one") + _serve(right, "two")
        after = _IMPORT + _serve(right, "one") + _serve(left, "two")
        argv = self.pair({_PATH: before}, {_PATH: after})
        lens = _packet(argv)["lenses"]["runtime_write_authority"]
        assert len(lens["uncertain"]) == 2
        assert not (lens["findings"] or lens["history"] or lens["non_violations"])

    def test_one_gap_invalidates_all_earlier_observations(self):
        clean = _IMPORT + _serve(_CALL)
        unsafe = [
            _IMPORT + _serve(_CALL + "; if (item.good) { var seed; }"),
            clean + "function sibling(seed) {}",
            clean + _serve("seed({ onlyMissing: item.good })", "sibling"),
            clean + _serve("seed(...item)", "sibling"),
            clean + "/*",
        ]
        for source in unsafe:
            with self.subTest(source=source):
                argv = self.pair({_PATH: clean}, {_PATH: source})
                lens = _packet(argv)["lenses"]["runtime_write_authority"]
                row, = lens["uncertain"]
                assert row["head"]["count"] is None and row["head"]["occurrences"] is None
                assert not (lens["findings"] or lens["history"] or lens["non_violations"])

    def test_missing_blob_or_tree_never_clears_or_creates(self):
        for rev, path in (("head", _PATH), ("base", "src")):
            argv = self.pair({_PATH: _IMPORT + _serve(_CALL)}, {_PATH: _IMPORT + _serve(_TRUE)})
            oid = blob_id(self.repo, getattr(self, rev), path, home=self.home)
            loose = self.repo / ".git" / "objects" / oid[:2] / oid[2:]
            loose.rename(self.home / "withheld")
            lens = _packet(argv)["lenses"]["runtime_write_authority"]
            row, = lens["uncertain"]
            assert row["reason"] == "missing-object" and row[rev]["count"] is None
            assert not (lens["findings"] or lens["history"] or lens["non_violations"])

    def test_head_cannot_select_grammar_or_supply_external_authority(self):
        source = _IMPORT + _serve(_CALL)
        argv = self.pair({_PATH: "export {};"}, {_PATH: source}, _FLAT, edit=_NESTED)
        lens = _packet(argv)["lenses"]["runtime_write_authority"]
        assert "call_grammar" not in lens["policy"]
        assert lens["uncertain"] and not lens["findings"]
        path, pin = write_policy(self.home / "changed.json", _NESTED)
        argv[argv.index("--mutation-policy") + 1] = str(path)
        argv[argv.index("--mutation-policy-sha256") + 1] = pin
        _invoke(argv, refused="anchor-mismatch")
        _invoke(self.common + ["--call-grammar", "nested-explicit/1"], refused="invalid-request")

    def test_flat_and_unselected_packet_repeat(self):
        argv = self.pair({_PATH: _IMPORT}, {_PATH: _IMPORT + "seed({});"}, _FLAT)
        assert _invoke(self.common) == _invoke(self.common)
        assert _invoke(argv) == _invoke(argv)
        plain = _packet(self.common)["lenses"]
        flat = _packet(argv)["lenses"]
        assert plain["runtime_write_authority"]["status"] == "not-run"
        for name in ("architecture", "advisory", "test_quality"):
            assert plain[name] == flat[name]
        row, = flat["runtime_write_authority"]["findings"]
        assert "function_digest" not in row and "callee" not in row["head"]["occurrences"][0]


class TestClosedGrammar(unittest.TestCase):
    def test_only_the_fixed_policy_pair_selects_nested(self):
        for invalid in (
            dict(_FLAT, call_grammar="nested-explicit/1"),
            dict(_FLAT, schema="factory-mutation-policy/2"),
            dict(_NESTED, call_grammar="anything"),
            dict(_NESTED, allow_alias=True),
        ):
            with self.assertRaises(Refusal):
                _parse(json.dumps(invalid).encode())

    def test_unsupported_syntax_anywhere_prevents_resolution(self):
        for tail in (
            "var seed;", "{var seed;}", "{ const seed = 1; }", "const item = 0;",
            "{const id = 1;} const id = 2;", "seed(item); const seed = 1;",
            "const f = seed;", "seed({id: seed});", "if (seed.enabled) {}",
            "function inner() {}", "try {} catch (seed) {}", "while (true) {}",
            "for (;;) {}", "seed = item;", "if (item.good()) {}", "if (item) seed({});",
            "item.seed({});", "seed?.({});", "seed(...item);", "seed({...item});",
            "seed({[item.key]: true});", 'seed({id: 1, "id": 2});',
            'seed({"only\\u004dissing": true});', "seed({onlyMissing: (true)});",
            "seed({onlyMissing: true as const});", "seed(() => {});", "seed({id: f()});",
            "return\nseed({});", "if (item = true) {}", "if (item) {", "seed({}); ]",
        ):
            with self.subTest(tail=tail), self.assertRaises(Unsupported):
                nested_calls((_IMPORT + _serve(_CALL + "; " + tail)).encode())
        for sibling in (
            'import { x as y } from "p";', 'import type { X } from "p";',
            'import { type X } from "p";', 'import * as x from "p";',
            'import x from "p";', 'export {seed} from "p";', "export { seed };",
            "function f({seed}) {}", "function f(x=1) {}", "function f() { await seed({}) }",
            "function f() { return seed; }", "function f() { const seed = 0; }",
            "async\nfunction other() {}", "const item = 1;", "function unfinished() {",
        ):
            with self.subTest(sibling=sibling), self.assertRaises(Unsupported):
                nested_calls((_IMPORT + _serve(_CALL) + sibling).encode())

    def test_block_budget_and_contextual_identifier(self):
        def blocks(n):
            return (_IMPORT + _serve("{" * n + _CALL + "}" * n)).encode()

        (call, location), = nested_calls(blocks(31))
        assert len(location.blocks) == 32 and call.binding.export == "seed"
        with self.assertRaises(Unsupported):
            nested_calls(blocks(32))
        (call, location), = nested_calls(b'import { async } from "p"; async({});')
        assert call.binding.export == "async" and location.function is None

    def test_sibling_scopes_and_late_module_binding(self):
        body = (
            "if (item.id !== null) { const x = 1; const result = await seed({ id: x }); }"
            "else { const x = 2; return seed({ id: x }); }"
        )
        sites = nested_calls((_serve(body) + _IMPORT).encode())
        assert len(sites) == 2
        assert sites[0][1].blocks[0] == sites[1][1].blocks[0]
        assert sites[0][1].blocks[1] != sites[1][1].blocks[1]
