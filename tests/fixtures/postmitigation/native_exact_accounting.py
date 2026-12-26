"""Independent native grammar byte feasibility and same-tree explicit counters."""

import unittest

import independent as old
from check_vector import BASE, HEAD
from cross_binding import get_plan, mutate, omit
from native_acceptance import complete_packet, same_base_tree_packet


def possible_replacements(span):
    # Source grammar: 36 literal bytes, 4 indents, 2 steps and one expression.
    # Replacement: 10 literal bytes, one indent, same expression, 0/1/2 nots.
    # 0 nots requires a guaranteed Boolean expression (at least `not x`).
    result = set()
    for negations, min_expr in ((0, 5), (1, 1), (2, 1)):
        for indent in range(1, span):
            for step in range(1, span):
                expr = span - 36 - 4 * indent - 2 * step
                if expr >= min_expr:
                    result.add(indent + 10 + 4 * negations + expr)
    return result


class NativeExactAccountingIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def denied(self, packet):
        result = self.invoke(packet)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_complete_65_byte_span_all_lengths(self):
        plan = get_plan(complete_packet())
        span = plan["patch"]["span"]
        self.assertEqual((span["start_byte"], span["end_byte"]), (15, 80))
        possible = possible_replacements(65)
        self.assertEqual(possible, set(range(16, 41)) | {42})
        for total in range(46, 79):
            with self.subTest(total=total):
                p = complete_packet()
                mutate(p, "after", (*HEAD, "source_bytes"), total)
                if total - 35 in possible:
                    self.assertEqual(self.invoke(p)["stage"], "accepted-source")
                else:
                    self.denied(p)
        p = complete_packet()
        omit(p, "after", (*HEAD, "source_bytes"))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_original_omitted_has_exact_native_selected_minimum(self):
        for total in (27, 28, 29, 30, 31, 32):
            with self.subTest(total=total):
                p = complete_packet()
                omit(p, "before", (*HEAD, "source_bytes"))
                mutate(p, "after", (*HEAD, "source_bytes"), total)
                if total < 31:
                    self.denied(p)
                else:
                    self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_same_measured_base_inherits_exact_discrete_constraint(self):
        for total in (47, 50, 51, 75, 76, 77):
            for phase in ("before", "after"):
                with self.subTest(total=total, phase=phase):
                    p = same_base_tree_packet("after")
                    omit(p, "after", (*HEAD, "source_bytes"))
                    omit(p, "before" if phase == "after" else "after", (*BASE, "source_bytes"))
                    mutate(p, phase, (*BASE, "source_bytes"), total)
                    if total in (47, 50, 76):
                        self.denied(p)
                    else:
                        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_same_base_overlapping_explicit_counts(self):
        for field, first, second in (
            ("files_scanned", 3, 4),
            ("python_files", 2, 1),
            ("comparison_bodies", 2, 3),
        ):
            for reverse in (False, True):
                with self.subTest(field=field, reverse=reverse):
                    p = complete_packet()
                    mutate(p, "before", (*BASE, field), second if reverse else first)
                    mutate(p, "after", (*BASE, field), first if reverse else second)
                    self.denied(p)
            for omitted in (None, "before", "after"):
                with self.subTest(field=field, omitted=omitted):
                    p = complete_packet()
                    for phase in ("before", "after"):
                        mutate(p, phase, (*BASE, field), first)
                    if omitted:
                        omit(p, omitted, (*BASE, field))
                    self.assertEqual(self.invoke(p)["stage"], "accepted-source")


if __name__ == "__main__":
    unittest.main()
