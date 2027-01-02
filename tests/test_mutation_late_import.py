"""Regression for calls before named imports, under the flat grammar in docs/REVIEW-SCAN.md.

The original TypeScript bytes are the oracle for every source range. Moving an
import must neither hide a missing property nor make an invalid module usable.
"""

import unittest
from hashlib import sha1
from itertools import product

from factory_core.manifest import digest_obj
from factory_core.mutation_calls import Unsupported, direct_calls
from factory_runtime.mutation_policy import MutationPolicy
from factory_runtime.review_mutations import mutations
from factory_runtime.review_objects import Catalog
from factory_runtime.review_scope import ReviewScope

_CALL = b"seedRows({ id: 1 })"
_IMPORT = b'import { seedRows } from "@fixture/service";'
_PATH = "call.ts"


def _both_orders(declaration: bytes = _IMPORT) -> tuple[bytes, bytes]:
    statement = _CALL + b";"
    return declaration + b"\n" + statement, statement + b"\n" + declaration


class TestMutationLateImport(unittest.TestCase):
    def test_either_order_binds_one_call_to_the_imported_identifier(self):
        for source in _both_orders():
            with self.subTest(source=source):
                (call,) = direct_calls(source)
                self.assertEqual(
                    (call.binding.module, call.binding.export), ("@fixture/service", "seedRows")
                )
                start, end = call.span
                self.assertEqual(source[start:end], _CALL)
                self.assertEqual(start, source.index(_CALL))
                # The callee has the same spelling. Only the import declares the name.
                start, end = call.binding.name
                self.assertEqual(source[start:end], b"seedRows")
                self.assertEqual(start, source.index(_IMPORT) + len(b"import { "))
                self.assertEqual(source[slice(*call.binding.declaration)], _IMPORT[:-1])
                (argument,) = call.arguments
                self.assertEqual(source[slice(*argument.span)], b"{ id: 1 }")

    def test_interleaved_calls_keep_source_order_and_utf8_byte_ranges(self):
        write = 'writeRow({ text: "é" })'.encode()
        other_import = b'import { readRow, writeRow } from "@fixture/storage";'
        expected = [
            (_CALL, "@fixture/service", "seedRows", _IMPORT),
            (write, "@fixture/storage", "writeRow", other_import),
        ] * 2
        # Insert each import at every possible boundary, keeping the four calls fixed.
        n = len(expected)
        for first, second in product(range(n + 1), range(n + 2)):
            lines = [text + b";" for text, *_ in expected]
            lines.insert(first, _IMPORT)
            lines.insert(second, other_import)
            source = b"\r\n".join(('const label = "π";'.encode(), *lines))
            calls = direct_calls(source)
            # Each repeated call must point to its own occurrence, even across imports.
            cursor = 0
            for call, (text, module, export, declaration) in zip(calls, expected, strict=True):
                self.assertEqual((call.binding.module, call.binding.export), (module, export))
                start = source.index(text, cursor)
                cursor = start + len(text)
                self.assertEqual(call.span, (start, cursor))
                name = source.index(export.encode(), source.index(declaration))
                self.assertEqual(call.binding.name, (name, name + len(export.encode())))

    def test_only_a_unique_unaliased_import_can_supply_a_binding(self):
        with self.assertRaises(Unsupported):
            direct_calls(_CALL + b";")
        for declaration in (
            b'import { otherRows } from "@fixture/service";',
            b'import { otherRows as seedRows } from "@fixture/service";',
            b'import { seedRows as otherRows } from "@fixture/service";',
            b'import { seedRows, seedRows } from "@fixture/service";',
        ):
            for source in _both_orders(declaration):
                with self.subTest(source=source), self.assertRaises(Unsupported):
                    direct_calls(source)

    def test_unresolved_calls_and_invalid_tails_reject_the_entire_module(self):
        for source in _both_orders():
            with self.subTest(source=source), self.assertRaises(Unsupported):
                direct_calls(b"unbound({});\n" + source)
        tails = (
            b"unbound({});",
            _IMPORT,
            b'import { seedRows } from "@fixture/other";',
            b"const seedRows = 1;",
            b'import { x as y } from "@fixture/other";',
            b"if (true) {}",
        )
        for source, tail in product(_both_orders(), tails):
            with self.subTest(source=source, tail=tail), self.assertRaises(Unsupported):
                direct_calls(source + b"\n" + tail)

    def test_flat_policy_reports_missing_property_in_either_order(self):
        policy = {
            "schema": "factory-mutation-policy/1",
            "revision": "r1",
            "owners": [
                {"prefix": _PATH, "owner": "feature"},
                {"prefix": "db/", "owner": "storage"},
            ],
            "rules": [
                {
                    "id": "seed-missing",
                    "kind": "required-atomic-argument",
                    "from": [_PATH],
                    "owner": "storage",
                    "module": "@fixture/service",
                    "export": "seedRows",
                    "arity": 1,
                    "argument": 0,
                    "property": "onlyMissing",
                    "value": True,
                }
            ],
        }
        authority = MutationPolicy(policy, {"projection_digest": digest_obj(policy)})
        for source in _both_orders():
            with self.subTest(source=source):
                # Removing only the required flag must turn a supported call into a finding.
                guarded = source.replace(b"id: 1", b"id: 1, onlyMissing: true")
                base = _snapshot(guarded, commit="a" * 40, tree="b" * 40)
                head = _snapshot(source, commit="c" * 40, tree="d" * 40)
                report = mutations(ReviewScope.read((_PATH,), base, head), authority)
                self.assertEqual([gap["reason"] for gap in report["uncertain"]], [])
                (finding,) = report["findings"]
                self.assertEqual(finding["rule_id"], "seed-missing")
                self.assertEqual(finding["base"]["count"], 0)
                self.assertEqual(len(finding["base"]["occurrences"]), 1)
                self.assertEqual(finding["head"]["count"], 1)
                (occurrence,) = finding["head"]["occurrences"]
                self.assertEqual(occurrence["reason"], "missing-property")
                span = occurrence["missing_at"]["span"]
                brace = source.index(b"})")
                self.assertEqual((span["start_byte"], span["end_byte"]), (brace, brace + 1))


def _snapshot(source: bytes, *, commit: str, tree: str) -> Catalog:
    """Supply a single regular file to the review lens entirely in memory."""
    blob = sha1(f"blob {len(source)}\0".encode() + source).hexdigest()
    return Catalog(
        commit,
        tree,
        trees={"": tree},
        modes={_PATH: "100644"},
        objects={_PATH: blob},
        contents={blob: source},
    )
