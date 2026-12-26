"""Independent conservative native replacement byte bounds and base equality."""

import unittest

import independent as old
from check_vector import BASE, HEAD
from cross_binding import get_plan, mutate, omit
from native_acceptance import complete_packet, same_base_tree_packet


class NativeByteBoundsIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, packet):
        result = self.invoke(packet)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_known_original_total_native_bounds(self):
        span = get_plan(complete_packet())["patch"]["span"]
        self.assertEqual((span["start_byte"], span["end_byte"]), (15, 80))
        # Native grammar: at least 1 indent + "return " + (expr) + LF = 12 bytes.
        # Original four lines minus replacement shrinks by >=23 bytes even for
        # two added "not " operators and shortest indentation/step.
        for measured in (36, 46, 78, 99, 1000):
            with self.subTest(measured=measured):
                p = complete_packet()
                mutate(p, "after", (*HEAD, "source_bytes"), measured)
                self.refused(p)
        for measured in (47, 60, 77):
            with self.subTest(valid=measured):
                p = complete_packet()
                mutate(p, "after", (*HEAD, "source_bytes"), measured)
                self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        p = complete_packet()
        omit(p, "after", (*HEAD, "source_bytes"))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_omitted_original_total_preserves_native_prefix_floor(self):
        for measured in (16, 26):
            with self.subTest(measured=measured):
                p = complete_packet()
                omit(p, "before", (*HEAD, "source_bytes"))
                mutate(p, "after", (*HEAD, "source_bytes"), measured)
                self.refused(p)
        p = complete_packet()
        omit(p, "before", (*HEAD, "source_bytes"))
        mutate(p, "after", (*HEAD, "source_bytes"), 27)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_distinct_measured_tree_base_total_still_identical(self):
        for first, second in ((100, 101), (101, 100), (0, 1)):
            with self.subTest(first=first, second=second):
                p = complete_packet()
                plan = get_plan(p)
                self.assertNotEqual(plan["merge_base_tree"], plan["delta"]["after_tree"])
                mutate(p, "after", (*HEAD, "source_bytes"), 60)
                mutate(p, "before", (*BASE, "source_bytes"), first)
                mutate(p, "after", (*BASE, "source_bytes"), second)
                self.refused(p)
        for omitted in ("before", "after", None):
            with self.subTest(omitted=omitted):
                p = complete_packet()
                mutate(p, "after", (*HEAD, "source_bytes"), 60)
                if omitted:
                    omit(p, omitted, (*BASE, "source_bytes"))
                self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_same_measured_base_inherits_conservative_both_bounds(self):
        for measured in (46, 78):
            for phase in ("before", "after"):
                with self.subTest(measured=measured, phase=phase):
                    p = same_base_tree_packet("after")
                    omit(p, "after", (*HEAD, "source_bytes"))
                    omit(p, "before" if phase == "after" else "after", (*BASE, "source_bytes"))
                    mutate(p, phase, (*BASE, "source_bytes"), measured)
                    self.refused(p)
        for measured in (47, 77):
            p = same_base_tree_packet("after")
            omit(p, "after", (*HEAD, "source_bytes"))
            for phase in ("before", "after"):
                mutate(p, phase, (*BASE, "source_bytes"), measured)
            self.assertEqual(self.invoke(p)["stage"], "accepted-source")


if __name__ == "__main__":
    unittest.main()
