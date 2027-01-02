"""Independent synthetic report-only native candidate spatial and receipt bounds."""

import unittest

import independent as old
from check_vector import HEAD
from cross_binding import mutate, omit
from native_acceptance import complete_packet, same_base_tree_packet
from native_candidate_capacity import packet


class SpatialCeiling(unittest.TestCase):
    invoke = old.Independent.invoke

    def denied(self, p):
        r = self.invoke(p)
        if r is not None:
            self.assertNotEqual(r["stage"], "accepted-source")
            self.assertEqual(r["accepted_scope"], "none")

    def test_indivisible_span_capacity_not_aggregate_bytes(self):
        # Selected span [15,80), other candidate requires a contiguous >=43-byte
        # disjoint span. 15 prefix +28 suffix cannot be pooled into one span.
        for b, a, original, measured in (
            (True, True, 108, 68),
            (True, False, 108, 68),
            (False, True, 108, 68),
            (True, True, 108, None),
            (True, True, None, 68),
        ):
            with self.subTest(b=b, a=a, original=original, measured=measured):
                self.denied(packet(1, original, measured, before_count=b, after_count=a))
        # Clear feasible capacity (not full physical native source proof).
        for q, original, measured in ((1, 160, 120), (0, 100, 60)):
            with self.subTest(q=q, original=original, measured=measured):
                self.assertEqual(
                    self.invoke(packet(q, original, measured))["stage"], "accepted-source"
                )

    def test_native_result_ceiling_all_count_presence_pairs(self):
        # Absent before count cannot license 50 remaining: selected candidate existed.
        for q, b, a in ((50, True, True), (50, True, False), (50, False, True)):
            with self.subTest(q=q, b=b, a=a):
                p = packet(q, 10000, 9960, before_count=b, after_count=a)
                for phase in ("before", "after"):
                    mutate(p, phase, (*HEAD, "comparison_bodies"), 100)
                self.denied(p)
        for b, a in ((True, True), (True, False), (False, True)):
            with self.subTest(b=b, a=a):
                p = packet(49, 10000, 9960, before_count=b, after_count=a)
                for phase in ("before", "after"):
                    mutate(p, phase, (*HEAD, "comparison_bodies"), 100)
                self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_single_if_to_return_preserves_comparison_bodies(self):
        for before, after in ((3, 2), (2, 3)):
            p = complete_packet()
            mutate(p, "before", (*HEAD, "comparison_bodies"), before)
            mutate(p, "after", (*HEAD, "comparison_bodies"), after)
            with self.subTest(before=before, after=after):
                self.denied(p)
        p = same_base_tree_packet("after")
        mutate(p, "before", (*HEAD, "comparison_bodies"), 3)
        omit(p, "after", (*HEAD, "comparison_bodies"))
        # The measured base tree's explicit body count remains 2.
        with self.subTest(transitive=True):
            self.denied(p)
        p = complete_packet()
        for phase in ("before", "after"):
            mutate(p, phase, (*HEAD, "comparison_bodies"), 3)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")


if __name__ == "__main__":
    unittest.main()
