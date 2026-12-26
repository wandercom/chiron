"""Independent coherent report-accounting fixture controls, no execution effects."""

import copy
import json
import unittest

import independent as old
from additive import repin_plan


def repin_delta(p, changes):
    repin_plan(p, lambda raw: raw["plan"]["delta"].update(changes))
    delta = json.loads(p["plan_receipt"]["raw"])["plan"]["delta"]
    old.coherent_verify_change(p, lambda proof: proof.update(delta=copy.deepcopy(delta)))


class AccountingIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, packet):
        result = self.invoke(packet)
        if result is not None:
            self.assertNotEqual(result["stage"], "accepted-source")
            self.assertEqual(result["accepted_scope"], "none")

    def test_owner_drift_explicit_contradictions(self):
        cases = [
            {"status": "complete", "new": 0, "worsened": 0, "findings": [{"id": "fixture"}]},
            {"status": "complete", "new": 0, "worsened": 0, "reasons": ["owner-unknown"]},
            {"status": "complete", "new": False, "worsened": 0},
            {"status": "no-new-findings", "reasons": [], "findings": [{"id": "fixture"}]},
            {"status": "no-new-findings", "reasons": ["owner-unknown"], "findings": []},
        ]
        for drift in cases:
            with self.subTest(drift=drift):
                p = old.fixture()
                repin_plan(p, lambda raw, drift=drift: raw["evidence"].update(owner_drift=drift))
                self.refused(p)

    def test_selected_advisory_count_is_strict_positive(self):
        for count in (0, -1, True, 1.0, None):
            with self.subTest(count=count, value_type=type(count).__name__):
                p = old.fixture()
                repin_plan(
                    p,
                    lambda raw, count=count: raw["evidence"]["advisory"].update(patch_count=count),
                )
                self.refused(p)

    def test_native_rule_exact_three_net_line_reduction(self):
        for count in (1, 4, 6, True, 5.0):
            with self.subTest(count=count, value_type=type(count).__name__):
                p = old.fixture()
                repin_delta(p, {"changed_lines": count})
                self.refused(p)
        for end in (2, 4, 6):
            with self.subTest(end_line=end):
                p = old.fixture()
                repin_plan(
                    p, lambda raw, end=end: raw["plan"]["patch"]["span"].update(end_line=end)
                )
                self.refused(p)

    def test_changed_blob_requires_distinct_inventory(self):
        p = old.fixture()
        delta = json.loads(p["plan_receipt"]["raw"])["plan"]["delta"]
        self.assertNotEqual(delta["before_blob"], delta["after_blob"])
        self.assertNotEqual(p["context"]["tree"], delta["after_tree"])
        repin_delta(p, {"after_inventory": delta["before_inventory"]})
        self.refused(p)

    def test_valid_minimized_and_explicit_receipts(self):
        self.assertEqual(self.invoke(old.fixture())["stage"], "accepted-source")
        for drift in (
            {"status": "complete", "new": 0, "worsened": 0, "reasons": [], "findings": []},
            {"status": "no-new-findings", "reasons": [], "findings": []},
        ):
            with self.subTest(drift=drift):
                p = old.fixture()

                def edit(raw, drift=drift):
                    raw["evidence"]["owner_drift"] = drift
                    raw["evidence"]["advisory"]["patch_count"] = 2

                repin_plan(p, edit)
                result = self.invoke(p)
                self.assertEqual(result["stage"], "accepted-source")
                self.assertEqual(result, self.invoke(p))


if __name__ == "__main__":
    unittest.main()
