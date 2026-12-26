"""Independent native disjoint-candidate byte capacity and count transitivity."""

import unittest

import independent as old
from check_vector import BASE, HEAD
from cross_binding import mutate, omit
from native_acceptance import complete_packet, same_base_tree_packet

COUNT = ("advisory", "patch_count")


def packet(q, original, measured, *, before_count=True, after_count=True):
    p = complete_packet()
    for phase, val, present in (("before", q + 1, before_count), ("after", q, after_count)):
        if present:
            mutate(p, phase, COUNT, val)
        else:
            omit(p, phase, COUNT)
    for phase, total in (("before", original), ("after", measured)):
        if total is None:
            omit(p, phase, (*HEAD, "source_bytes"))
        else:
            mutate(p, phase, (*HEAD, "source_bytes"), total)
    return p


class NativeCandidateCapacityIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def denied(self, p):
        result = self.invoke(p)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_all_disjoint_candidate_bytes_conserved(self):
        # Selected span length 65, prefix 15, feasible replacement 25.
        # Prefix15 cannot fit a separate 9-byte function header and 43-byte
        # branch. Every other candidate needs 52 bytes in the suffix or another file.
        for q in (0, 1, 2, 9):
            floor = 80 + 52 * q
            for delta in (-1, 0, 1):
                for before_count, after_count in ((True, True), (True, False), (False, True)):
                    with self.subTest(q=q, delta=delta, b=before_count, a=after_count):
                        original = floor + delta
                        measured = original - 65 + 25
                        p = packet(q, original, measured, before_count=before_count,
                                   after_count=after_count)
                        if delta < 0:
                            self.denied(p)
                        else:
                            self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        for q in (1, 9, (1 << 53) - 2):
            with self.subTest(q=q):
                self.denied(packet(q, 100, 60))
        # Count omission does not invent extra branches.
        self.assertEqual(self.invoke(packet(1, 100, 60, before_count=False,
                                            after_count=False))["stage"], "accepted-source")

    def test_one_byte_total_omitted_preserves_independent_capacity_floor(self):
        for q in (1, 2, 9):
            for b, a in ((True, True), (True, False), (False, True)):
                for delta in (-1, 0):
                    with self.subTest(q=q, b=b, a=a, delta=delta, total="original"):
                        p = packet(q, 80 + 52*q + delta, None, before_count=b, after_count=a)
                        if delta < 0:
                            self.denied(p)
                        else:
                            self.assertEqual(self.invoke(p)["stage"], "accepted-source")
                    with self.subTest(q=q, b=b, a=a, delta=delta, total="measured"):
                        p = packet(q, None, 31 + 52*q + delta, before_count=b, after_count=a)
                        if delta < 0:
                            self.denied(p)
                        else:
                            self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        self.assertEqual(self.invoke(packet(9, None, None))["stage"], "accepted-source")

    def test_same_measured_base_transitive_invariant_count_with_omissions(self):
        for field, original, base in (("files_scanned", 3, 4), ("python_files", 2, 1)):
            for base_phase in ("before", "after", "both"):
                for reverse in (False, True):
                    with self.subTest(field=field, base_phase=base_phase, reverse=reverse):
                        p = same_base_tree_packet("after")
                        mutate(p, "before", (*HEAD, field), base if reverse else original)
                        omit(p, "after", (*HEAD, field))
                        for phase in ("before", "after"):
                            if base_phase in (phase, "both"):
                                mutate(p, phase, (*BASE, field), original if reverse else base)
                            else:
                                omit(p, phase, (*BASE, field))
                        self.denied(p)
            for omitted in ("before", "after"):
                p = same_base_tree_packet("after")
                for phase in ("before", "after"):
                    mutate(p, phase, (*BASE, field), original)
                mutate(p, "before", (*HEAD, field), original)
                omit(p, "after", (*HEAD, field))
                omit(p, omitted, (*BASE, field))
                self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        # Comparison-body eligibility is invariant under one final If→Return.
        # A same-base measured tree provides the same explicit count even if omitted.
        p = same_base_tree_packet("after")
        mutate(p, "before", (*HEAD, "comparison_bodies"), 3)
        omit(p, "after", (*HEAD, "comparison_bodies"))
        for phase in ("before", "after"):
            mutate(p, phase, (*BASE, "comparison_bodies"), 3)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")


if __name__ == "__main__":
    unittest.main()
