"""Supplemental native report-only scanner field and one-sided bounds."""

import unittest

import independent as old
from check_vector import BASE, HEAD
from cross_binding import mutate, omit
from native_scan_budget_independent import choose, counts, directory, single, totals

LIMITS = {
    "paths": 32,
    "files": 200,
    "file_bytes": 131072,
    "total_bytes": 4194304,
    "tree_bytes": 4194304,
    "results": 50,
}


class ScanBudgetSupplement(unittest.TestCase):
    invoke = old.Independent.invoke

    def denied(self, p):
        r = self.invoke(p)
        if r is not None:
            self.assertNotEqual(r["stage"], "accepted-source")
            self.assertEqual(r["accepted_scope"], "none")

    def accepted(self, p):
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_explicit_known_scanner_limits_exact_on_each_phase(self):
        for field, n in LIMITS.items():
            for bad in (n - 1, n + 1, True):
                for where in ("before", "after"):
                    with self.subTest(field=field, bad=bad, where=where):
                        p = directory()
                        mutate(p, where, ("advisory", "scanner"), {"limits": {field: bad}})
                        self.denied(p)
            p = directory()
            for where in ("before", "after"):
                mutate(p, where, ("advisory", "scanner"), {"limits": {field: n}})
            self.accepted(p)
        p = directory()
        for where in ("before", "after"):
            mutate(p, where, ("advisory", "scanner"), {"limits": LIMITS})
        self.accepted(p)

    def test_header_and_line_minimum(self):
        for start in (9, 10):
            p = single()
            choose(p, start, start + 65, line=3)
            with self.subTest(start=start):
                (self.denied if start < 10 else self.accepted)(p)

    def test_omitted_totals_and_known_candidate_count(self):
        for q in (1, 2):
            for delta in (-1, 0):
                for side in ("original", "measured"):
                    with self.subTest(q=q, delta=delta, side=side):
                        p = single(q)
                        if side == "original":
                            totals(p, HEAD, 80 + 52 * q + delta, None)
                        else:
                            totals(p, HEAD, None, 31 + 52 * q + delta)
                        (self.denied if delta < 0 else self.accepted)(p)

    def test_zero_scanned_or_zero_bytes_cannot_claim_nonzero_body_count(self):
        for files, python, size in ((0, 0, 0), (None, None, 0), (0, 0, None)):
            p = directory()
            counts(p, BASE, files, python)
            totals(p, BASE, size, size)
            with self.subTest(files=files, python=python, size=size):
                self.denied(p)
            for phase in ("before", "after"):
                mutate(p, phase, (*BASE, "comparison_bodies"), 0)
            self.accepted(p)

    def test_omissions_do_not_invent_counts_or_scanner_limits(self):
        p = single()
        counts(p, HEAD, None, None)
        totals(p, HEAD, None, None)
        for phase in ("before", "after"):
            omit(p, phase, (*HEAD, "comparison_bodies"))
            omit(p, phase, ("advisory", "patch_count"))
        self.accepted(p)


if __name__ == "__main__":
    unittest.main()
