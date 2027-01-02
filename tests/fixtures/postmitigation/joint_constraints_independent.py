"""Independent synthetic satisfiability grid: never executes scanner, provider or source."""

import ast
import unittest

import independent as old
from check_vector import BASE, HEAD
from cross_binding import mutate, omit
from native_acceptance import same_base_tree_packet
from native_scan_budget_independent import choose, counts, directory, scope, single, totals

FMAX = 128 * 1024
FIELDS = ("files_scanned", "python_files", "comparison_bodies", "source_bytes")


def clear(p, side):
    for phase in ("before", "after"):
        for field in FIELDS:
            omit(p, phase, (*side, field))


def put(p, phase, side, field, value):
    mutate(p, phase, (*side, field), value)


def leaf(q=0, original=100, measured=60):
    p = single(q, original, measured)
    counts(p, BASE, 1, 1)
    return p


class JointConstraintsIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def denied(self, p):
        result = self.invoke(p)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def accepted(self, p):
        result = self.invoke(p)
        self.assertEqual(result["stage"], "accepted-source")
        self.assertIs(result["fixture_only"], True)
        self.assertEqual(result["production_acceptance"], "not-evaluated")
        self.assertEqual(result["authority"], "none")

    def test_split_same_historical_tree_relations_and_orders(self):
        for phase in ("before", "after"):
            other = "after" if phase == "before" else "before"
            for fields, bad, good in (
                (("files_scanned", "python_files"), (1, 2), (2, 2)),
                (("files_scanned", "source_bytes"), (1, FMAX + 1), (1, FMAX)),
                (("source_bytes", "comparison_bodies"), (0, 1), (0, 0)),
            ):
                for reverse in (False, True):
                    for vals, check in ((bad, self.denied), (good, self.accepted)):
                        p = directory()
                        clear(p, BASE)
                        entries = list(zip(fields, vals, strict=False))
                        if reverse:
                            entries.reverse()
                        put(p, phase, BASE, *entries[0])
                        put(p, other, BASE, *entries[1])
                        with self.subTest(phase=phase, fields=fields, reverse=reverse, vals=vals):
                            check(p)

    def test_split_head_invariant_fields_and_tree_specific_bytes(self):
        for phase in ("before", "after"):
            other = "after" if phase == "before" else "before"
            for file_count in (1, 2):
                p = directory()
                clear(p, HEAD)
                put(p, phase, HEAD, "files_scanned", file_count)
                put(p, other, HEAD, "python_files", 2)
                (self.denied if file_count == 1 else self.accepted)(p)
            for delta in (0, 1):
                p = directory()
                clear(p, HEAD)
                put(p, phase, HEAD, "files_scanned", 1)
                put(p, other, HEAD, "source_bytes", FMAX + delta)
                # Different head tree bytes may differ; same invariant file count still caps either.
                (self.denied if delta or other == "after" else self.accepted)(p)
        p = directory()
        totals(p, HEAD, 100, 60)
        self.accepted(p)

    def test_transitive_same_measured_base_split_invariant_fields(self):
        for base_phase in ("before", "after"):
            for head_phase in ("before", "after"):
                for n in (1, 2):
                    p = same_base_tree_packet("after")
                    clear(p, BASE)
                    clear(p, HEAD)
                    put(p, base_phase, BASE, "python_files", 2)
                    put(p, head_phase, HEAD, "files_scanned", n)
                    (self.denied if n == 1 else self.accepted)(p)

    def test_joint_prefix_line_and_bytes_minimum(self):
        for q, line in ((1, 8), (2, 13), (1, 12), (2, 17)):
            lower = line + 7 + 47 * q
            for delta in (-1, 0, 1):
                start = lower + delta
                for before_count, after_count in ((True, True), (True, False), (False, True)):
                    p = leaf(q, start + 65, start + 25)
                    choose(p, start, start + 65, line=line)
                    if not before_count:
                        omit(p, "before", ("advisory", "patch_count"))
                    if not after_count:
                        omit(p, "after", ("advisory", "patch_count"))
                    with self.subTest(q=q, line=line, delta=delta, b=before_count, a=after_count):
                        (self.denied if delta < 0 else self.accepted)(p)

    def test_one_sided_measured_total_requires_feasible_original_cap(self):
        # Span 65: minimum possible shrink 23 (two negations, i=1, s=1).
        for phase in ("before", "after"):
            for delta in (-1, 0, 1):
                p = leaf()
                totals(p, HEAD, None, FMAX - 23 + delta)
                omit(p, phase, (*HEAD, "files_scanned"))
                with self.subTest(phase=phase, delta=delta):
                    (self.denied if delta > 0 else self.accepted)(p)

    def test_historical_sole_leaf_counts_absence_and_unknown(self):
        for files, python in ((3, 2), (1, 0), (0, 1), (None, 2), (2, None)):
            for phase in ("before", "after"):
                p = leaf()
                clear(p, BASE)
                if files is not None:
                    put(p, phase, BASE, "files_scanned", files)
                if python is not None:
                    put(p, "after" if phase == "before" else "before", BASE, "python_files", python)
                self.denied(p)
        for phase in ("before", "after"):
            p = leaf()
            clear(p, BASE)
            put(p, phase, BASE, "source_bytes", FMAX + 1)
            self.denied(p)
            p = leaf()
            clear(p, BASE)
            put(p, phase, BASE, "proven_absent", [{"path": old.SOURCE}])
            for field in FIELDS:
                p0 = leaf()
                clear(p0, BASE)
                put(p0, phase, BASE, "proven_absent", [{"path": old.SOURCE}])
                put(p0, "after" if phase == "before" else "before", BASE, field, 1)
                self.denied(p0)
            self.accepted(p)
            p = leaf()
            clear(p, BASE)
            put(p, phase, BASE, "unknowns", [{"path": old.SOURCE}])
            self.denied(p)
        for count in (0, 1, None):
            p = leaf()
            clear(p, BASE)
            if count is not None:
                counts(p, BASE, count, count)
                totals(p, BASE, count * 100, count * 100)
            self.accepted(p)
        p = directory()
        counts(p, BASE, 3, 2)
        totals(p, BASE, FMAX + 1, FMAX + 1)
        self.accepted(p)

    def test_zero_python_only_implies_zero_bodies_for_sole_python_leaf(self):
        for phase in ("before", "after"):
            other = "after" if phase == "before" else "before"
            for reverse in (False, True):
                p = leaf()
                clear(p, BASE)
                entries = [("python_files", 0), ("comparison_bodies", 1)]
                if reverse:
                    entries.reverse()
                put(p, phase, BASE, *entries[0])
                put(p, other, BASE, *entries[1])
                self.denied(p)
            for selectors in (["src"], [old.SOURCE, "src/fixture.js"]):
                p = directory()
                scope(p, selectors)
                clear(p, BASE)
                put(p, phase, BASE, "files_scanned", 1)
                put(p, other, BASE, "python_files", 0)
                put(p, phase, BASE, "comparison_bodies", 1)
                put(p, other, BASE, "proven_absent", [{"path": old.SOURCE}])
                self.accepted(p)

    def test_shortest_genuine_python_syntax_only(self):
        # Five physical lines and 52 bytes, including the 9-byte header.
        source = "def f():\n if x:\n  return False\n else:\n  return True\n"
        self.assertEqual(len(source.encode()), 52)
        self.assertEqual(len(source.splitlines()), 5)
        self.assertIsInstance(ast.parse(source).body[0].body[0], ast.If)
        # Add one blank line and selected header: exactly 62 bytes before L8 branch.
        prefix = source + "\ndef g():\n"
        self.assertEqual(len(prefix.encode()), 62)
        self.assertEqual(len(prefix.splitlines()) + 1, 8)


if __name__ == "__main__":
    unittest.main()
