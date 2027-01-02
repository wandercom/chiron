"""Independent synthetic selected-source byte accounting and output identity."""

import json
import unittest

import independent as old
from check_vector import BASE, HEAD, check
from cross_binding import get_after, get_before, get_plan, mutate, omit
from native_acceptance import complete_packet, same_base_tree_packet


def preserved_floor(p):
    span = get_plan(p)["patch"]["span"]
    original = get_before(p)["advisory"]["snapshots"]["head"]["scope"]["source_bytes"]
    # The selected native replacement contains exactly one LF-terminated line.
    # Raw replacement length is not proven by its digest.
    # Native grammar needs at least 16 bytes for this odd span.
    return original - (span["end_byte"] - span["start_byte"]) + 16


class ByteOutputIdentityIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, p):
        result = self.invoke(p)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_measured_total_cannot_lose_preserved_scanned_bytes(self):
        p = complete_packet()
        self.assertEqual(preserved_floor(p), 51)
        # These values all satisfy the prior local start+1 lower bound (16).
        for measured in (16, 17, 30, 34, 35):
            with self.subTest(measured=measured):
                p = complete_packet()
                mutate(p, "after", (*HEAD, "source_bytes"), measured)
                self.refused(p)
        p = complete_packet()
        mutate(p, "after", (*HEAD, "source_bytes"), 51)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        p = complete_packet()
        mutate(p, "before", (*HEAD, "source_bytes"), 80)
        mutate(p, "after", (*HEAD, "source_bytes"), 31)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        # With original total unknown, only retained per-span bound can be known.
        p = complete_packet()
        omit(p, "before", (*HEAD, "source_bytes"))
        mutate(p, "after", (*HEAD, "source_bytes"), 31)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        p = complete_packet()
        omit(p, "after", (*HEAD, "source_bytes"))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        self.assertEqual(self.invoke(complete_packet())["stage"], "accepted-source")
        self.assertEqual(self.invoke(old.fixture())["stage"], "accepted-source")

    def test_measured_tree_equal_base_requires_identical_explicit_byte_totals(self):
        for phase in ("before", "after"):
            for measured, base in ((100, 99), (100, 101), (99, 100), (101, 100)):
                with self.subTest(phase=phase, measured=measured, base=base):
                    p = same_base_tree_packet("after")
                    mutate(p, "after", (*HEAD, "source_bytes"), measured)
                    # Both base reports must be identical to isolate same-tree comparison.
                    for other in ("before", "after"):
                        mutate(p, other, (*BASE, "source_bytes"), base)
                    if phase == "before":
                        omit(p, "after", (*BASE, "source_bytes"))
                    else:
                        omit(p, "before", (*BASE, "source_bytes"))
                    self.refused(p)
        p = same_base_tree_packet("after")
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        for phase in ("before", "after"):
            omit(p, phase, (*BASE, "source_bytes"))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        p = same_base_tree_packet("after")
        omit(p, "after", (*HEAD, "source_bytes"))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        # When the measured observation is omitted, mutually inconsistent base observations
        # still describe the same measured tree, not two distinct source inventories.
        for first, second in ((36, 37), (100, 101)):
            with self.subTest(first=first, second=second):
                p = same_base_tree_packet("after")
                omit(p, "after", (*HEAD, "source_bytes"))
                mutate(p, "before", (*BASE, "source_bytes"), first)
                mutate(p, "after", (*BASE, "source_bytes"), second)
                self.refused(p)
        # Same measured tree must also inherit a known sole base byte count.
        for phase in ("before", "after"):
            for too_small in (16, 34, 35):
                with self.subTest(phase=phase, inherited=too_small):
                    p = same_base_tree_packet("after")
                    omit(p, "after", (*HEAD, "source_bytes"))
                    other = "after" if phase == "before" else "before"
                    omit(p, other, (*BASE, "source_bytes"))
                    mutate(p, phase, (*BASE, "source_bytes"), too_small)
                    self.refused(p)
        p = same_base_tree_packet("after")
        for phase in ("before", "after"):
            mutate(p, phase, (*BASE, "source_bytes"), 51)
        mutate(p, "after", (*HEAD, "source_bytes"), 51)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        omit(p, "after", (*HEAD, "source_bytes"))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        for phase in ("before", "after"):
            p = same_base_tree_packet("after")
            omit(p, "after", (*HEAD, "source_bytes"))
            other = "after" if phase == "before" else "before"
            omit(p, other, (*BASE, "source_bytes"))
            mutate(p, phase, (*BASE, "source_bytes"), 51)
            self.assertEqual(self.invoke(p)["stage"], "accepted-source")
            omit(p, phase, (*BASE, "source_bytes"))
            self.assertEqual(self.invoke(p)["stage"], "accepted-source")
            omit(p, "before", (*HEAD, "source_bytes"))
            mutate(p, phase, (*BASE, "source_bytes"), 31)
            self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        # Distinct trees may have distinct totals, subject to preserved-byte bounds.
        p = complete_packet()
        mutate(p, "after", (*HEAD, "source_bytes"), 77)
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_behavior_distinct_challenge_and_source_require_distinct_stdout(self):
        p = complete_packet()
        proof = json.loads(p["verified_receipt"]["raw"])["verification"]["evidence"]
        b, a = (proof["checks"][s]["behavior"] for s in ("baseline", "patched"))
        self.assertNotEqual(b["source_sha256"], a["source_sha256"])
        self.assertNotEqual(b["observations"]["challenge"], a["observations"]["challenge"])
        for source_stage, dest_stage in (("baseline", "patched"), ("patched", "baseline")):
            with self.subTest(source=source_stage):
                p = complete_packet()
                check(p, dest_stage, "behavior", "stdout_sha256",
                      proof["checks"][source_stage]["behavior"]["stdout_sha256"])
                self.refused(p)
        # Coherent re-pinning doesn't make common stdout independently observed.
        p = complete_packet()
        for stage in ("baseline", "patched"):
            check(p, stage, "behavior", "stdout_sha256", old.h("same nonempty stdout bytes"))
        self.refused(p)
        # No mandated serialization: distinguish independent outputs without hashing our own JSON.
        p = complete_packet()
        # Preserve the explicit one-remaining-candidate positive with enough source bytes.
        mutate(p, "before", ("advisory", "patch_count"), 2)
        mutate(p, "after", ("advisory", "patch_count"), 1)
        mutate(p, "before", (*HEAD, "source_bytes"), 160)
        mutate(p, "after", (*HEAD, "source_bytes"), 120)
        for stage in ("baseline", "patched"):
            check(
                p, stage, "behavior", "stdout_sha256", old.h("arbitrary distinct encoding " + stage)
            )
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        self.assertEqual(get_after(p)["advisory"]["patch_count"], 1)


if __name__ == "__main__":
    unittest.main()
