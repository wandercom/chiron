"""Native report-only closed bounds from the independently documented scanner contract."""

import unittest

import independent as old
from additive import repin_plan, repin_span
from check_vector import BASE, HEAD
from cross_binding import mutate, omit
from native_acceptance import complete_packet
from native_candidate_capacity import packet

FILE_MAX = 128 * 1024
TOTAL_MAX = 4 * 1024 * 1024


def scope(p, paths):
    p["context"]["scope_paths"] = list(paths)
    p["witnesses"]["plan_evidence"]["scope_paths"] = list(paths)

    def edit(raw):
        raw["plan"]["paths"] = list(paths)
        raw["evidence"]["subject"]["paths"] = list(paths)

    repin_plan(p, edit)


def counts(p, side, files, python):
    for phase in ("before", "after"):
        for field, value in (("files_scanned", files), ("python_files", python)):
            if value is None:
                omit(p, phase, (*side, field))
            else:
                mutate(p, phase, (*side, field), value)


def totals(p, side, before, after):
    for phase, value in (("before", before), ("after", after)):
        if value is None:
            omit(p, phase, (*side, "source_bytes"))
        else:
            mutate(p, phase, (*side, "source_bytes"), value)


def choose(p, start, end, line=2):
    repin_span(p, start, start, start, detector_end=end, finding_end=end, patch_end=end)

    def edit(raw):
        raw["plan"]["patch"]["span"].update(line=line, end_line=line + 3)

    repin_plan(p, edit)


def single(q=0, original=100, measured=60):
    p = packet(q, original, measured)
    scope(p, [old.SOURCE])
    # The exact historical selected leaf is scanned or genuinely absent, not a directory.
    counts(p, BASE, 1, 1)
    counts(p, HEAD, 1, 1)
    return p


def directory():
    p = complete_packet()
    scope(p, ["src"])
    return p


class NativeScanBudget(unittest.TestCase):
    invoke = old.Independent.invoke

    def denied(self, p):
        r = self.invoke(p)
        if r is not None:
            self.assertNotEqual(r["stage"], "accepted-source")
            self.assertEqual(r["accepted_scope"], "none")

    def accepted(self, p):
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_separate_function_header_disjoint_original_and_measured(self):
        for q in (1, 2):
            for delta in (-1, 0):
                before = 80 + 52 * q + delta
                for b, a in ((True, True), (True, False), (False, True)):
                    with self.subTest(q=q, delta=delta, b=b, a=a):
                        p = single(q, before, before - 40)
                        if not b:
                            omit(p, "before", ("advisory", "patch_count"))
                        if not a:
                            omit(p, "after", ("advisory", "patch_count"))
                        (self.denied if delta < 0 else self.accepted)(p)

    def test_line_capacity_cannot_place_prior_top_level_function(self):
        # Prefix80 has enough bytes but line2 permits only selected function header.
        for delta in (-1, 0):
            p = single(1, 145 + 52 + delta, 105 + 52 + delta)
            choose(p, 80, 145)
            with self.subTest(delta=delta):
                (self.denied if delta < 0 else self.accepted)(p)

    def test_selected_header_bytes_and_single_file_span_ceiling(self):
        for start in (8, 9):
            p = single(0, 100, 60)
            choose(p, start, start + 65)
            with self.subTest(start=start):
                (self.denied if start < 9 else self.accepted)(p)
        for end in (FILE_MAX, FILE_MAX + 1):
            p = single()
            totals(p, HEAD, None, None)
            choose(p, end - 65, end)
            with self.subTest(end=end):
                (self.denied if end > FILE_MAX else self.accepted)(p)

    def test_native_directory_file_and_python_caps_in_each_snapshot(self):
        for side in (BASE, HEAD):
            for n in (200, 201):
                for files, python in ((n, 2), (None, n)):
                    with self.subTest(side=side, files=files, python=python):
                        p = directory()
                        counts(p, side, files, python)
                        (self.denied if n > 200 else self.accepted)(p)

    def test_native_total_cap_independent_of_optional_file_count(self):
        for side in (BASE, HEAD):
            for n in (TOTAL_MAX, TOTAL_MAX + 1):
                with self.subTest(side=side, n=n):
                    p = directory()
                    counts(p, side, None, None)
                    totals(p, side, n, n if side == BASE else n - 40)
                    (self.denied if n > TOTAL_MAX else self.accepted)(p)

    def test_per_file_aggregate_cap_from_explicit_counts(self):
        for side in (BASE, HEAD):
            for n in (2 * FILE_MAX, 2 * FILE_MAX + 1):
                with self.subTest(side=side, n=n):
                    p = directory()
                    counts(p, side, 2, 2)
                    totals(p, side, n, n if side == BASE else n - 40)
                    (self.denied if n > 2 * FILE_MAX else self.accepted)(p)

    def test_sole_selected_file_caps_even_without_counts(self):
        for files, python, original in (
            (1, 1, FILE_MAX),
            (2, 1, 100),
            (None, 2, 100),
            (None, None, FILE_MAX + 1),
            (None, None, FILE_MAX),
        ):
            with self.subTest(files=files, python=python, original=original):
                p = single(0, original, original - 40)
                counts(p, HEAD, files, python)
                if files == 2 or python == 2 or original > FILE_MAX:
                    self.denied(p)
                else:
                    self.accepted(p)

    def test_distinct_historical_base_directory_cannot_prove_selected_leaf(self):
        # A directory at the selected Python path is unknown, not proven absence.
        p = single()
        counts(p, BASE, 3, 2)
        totals(p, BASE, FILE_MAX + 1, FILE_MAX + 1)
        self.denied(p)
        # Multi-file coverage remains valid when the actual selector is a directory.
        p = directory()
        counts(p, BASE, 3, 2)
        totals(p, BASE, FILE_MAX + 1, FILE_MAX + 1)
        self.accepted(p)


if __name__ == "__main__":
    unittest.main()
