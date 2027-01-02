"""Independent selected novelty and head coverage, synthetic report receipts only."""
import json
import unittest

import independent as old
from additive import repin_plan
from cross_binding import get_plan, mutate, omit
from native_acceptance import complete_packet, same_base_tree_packet

COUNTS = ("advisory", "patch_count")


def counts(p, before, after):
    for phase, value in (("before", before), ("after", after)):
        if value is None:
            omit(p, phase, COUNTS)
        else:
            mutate(p, phase, COUNTS, value)


def selected(path):
    original = old.SOURCE
    try:
        old.SOURCE = path
        p = complete_packet()
    finally:
        old.SOURCE = original
    verified = json.loads(p["verified_receipt"]["raw"])
    diff = verified["patch"].replace(original, path)
    repin_plan(p, lambda raw: raw["plan"]["patch"].update(diff_sha256=old.pin(diff)))
    verified = json.loads(p["verified_receipt"]["raw"])
    verified["patch"] = diff
    old.set_receipt(p, "verified", verified)
    return p


class NovelBranchIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, p):
        result = self.invoke(p)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_original_head_equals_merge_base_cannot_have_novel_branch(self):
        for before, after in ((2, 1), (1, 0), (None, 1), (2, None), (None, None)):
            with self.subTest(before=before, after=after):
                p = same_base_tree_packet("before")
                counts(p, before, after)
                self.refused(p)
        p = same_base_tree_packet("before")
        for phase in ("before", "after"):
            omit(p, phase, COUNTS)
            for kind in ("architecture", "advisory", "owner_drift", "reachability"):
                omit(p, phase, (kind, "snapshots"))
        self.refused(p)

    def test_measured_base_equality_cannot_have_positive_remaining(self):
        for before, after in ((2, 1), (None, 1), (2, None), (4, 3), (4, None)):
            with self.subTest(before=before, after=after):
                p = same_base_tree_packet("after")
                counts(p, before, after)
                self.refused(p)

    def test_measured_base_equality_zero_remaining_or_counts_omitted(self):
        for before, after in ((1, 0), (None, 0), (1, None), (None, None)):
            with self.subTest(before=before, after=after):
                p = same_base_tree_packet("after")
                counts(p, before, after)
                self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        self.assertEqual(self.invoke(complete_packet())["stage"], "accepted-source")

    def test_selected_head_cannot_be_absent_non_source_or_zero_bytes(self):
        for phase in ("before", "after"):
            for field, value in (
                ("proven_absent", [{"path": old.SOURCE}]),
                ("non_source", [{"path": old.SOURCE}]),
                ("source_bytes", 0),
            ):
                with self.subTest(phase=phase, field=field):
                    p = complete_packet()
                    mutate(p, phase, ("advisory", "snapshots", "head", "scope", field), value)
                    self.refused(p)

    def test_base_absence_and_unrelated_head_non_source_are_valid(self):
        p = complete_packet()
        for phase in ("before", "after"):
            base = ("advisory", "snapshots", "base", "scope")
            head = ("advisory", "snapshots", "head", "scope")
            mutate(p, phase, (*base, "proven_absent"), [{"path": old.SOURCE}])
            for field in ("source_bytes", "python_files", "files_scanned", "comparison_bodies"):
                mutate(p, phase, (*base, field), 0)
            mutate(p, phase, (*head, "proven_absent"), [{"path": old.SOURCE + ".bak"}])
            mutate(p, phase, (*head, "non_source"), [{"path": "src/unrelated.ts"}])
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")
        for phase in ("before", "after"):
            for field in ("proven_absent", "non_source", "source_bytes"):
                omit(p, phase, ("advisory", "snapshots", "head", "scope", field))
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")

    def test_coherent_non_python_selected_patch_refuses(self):
        self.assertEqual(self.invoke(selected("src/check.py"))["stage"], "accepted-source")
        for path in ("src/check.ts", "src/check.PY"):
            with self.subTest(path=path):
                p = selected(path)
                self.assertEqual(get_plan(p)["patch"]["path"], path)
                self.refused(p)


if __name__ == "__main__":
    unittest.main()
