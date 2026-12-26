"""Independent additive postmitigation report-only integrity controls."""

import copy
import json
import unittest

import independent as old


def repin_plan(p, edit):
    raw = json.loads(p["plan_receipt"]["raw"])
    edit(raw)
    raw["plan"]["evidence_digest"] = old.obj(raw["evidence"])
    raw["plan_digest"] = old.obj(raw["plan"])
    old.set_receipt(p, "plan", raw)
    p["witnesses"]["plan_evidence"]["plan_digest"] = raw["plan_digest"]
    verified = json.loads(p["verified_receipt"]["raw"])
    verified.update(
        plan=copy.deepcopy(raw["plan"]),
        evidence=copy.deepcopy(raw["evidence"]),
        plan_digest=raw["plan_digest"],
    )
    ev = verified["verification"]["evidence"]
    ev["candidate"] = raw["plan_digest"]
    verified["verification"]["evidence_pin"] = old.obj(ev)
    p["witnesses"]["verification_evidence"].update(
        evidence_pin=verified["verification"]["evidence_pin"], plan_digest=raw["plan_digest"]
    )
    old.set_receipt(p, "verified", verified)


def repin_span(
    p,
    detector_value=1,
    finding_value=1,
    patch_value=1,
    detector_end=80,
    finding_end=80,
    patch_end=80,
):
    source = json.loads(p["detector_report"]["raw"])
    source["findings"][0]["span"].update(start_byte=detector_value, end_byte=detector_end)
    d = old.envelope(source)
    p["detector_report"] = d
    p["witnesses"]["detector_sha256"] = d["sha256"]
    p["context"]["report_digest"] = d["sha256"]
    p["finding"]["report_digest"] = d["sha256"]
    p["finding"]["span"].update(start_byte=finding_value, end_byte=finding_end)

    def edit(raw):
        raw["plan"]["patch"]["span"].update(start_byte=patch_value, end_byte=patch_end)
        raw["evidence"]["advisory"]["digest"] = d["sha256"]

    repin_plan(p, edit)


class NewIndependent(unittest.TestCase):
    invoke = old.Independent.invoke

    def refused(self, p):
        r = self.invoke(p)
        if r is not None:
            self.assertNotEqual(r["stage"], "accepted-source")
            self.assertEqual(r["accepted_scope"], "none")

    def test_same_commit_tree_consistency_includes_merge_base(self):
        for role in ("pr-head", "merged"):
            with self.subTest(role=role):
                p = old.fixture()
                original = json.loads(p["plan_receipt"]["raw"])["plan"]
                base = original["merge_base"]
                self.assertNotEqual(original["merge_base_tree"], original["delta"]["after_tree"])
                if role == "pr-head":
                    p["context"]["current_pr_head"] = base
                    p["witnesses"]["review_authority"]["head_sha"] = base
                    old.coherent_review_change(
                        p, lambda r, base=base: r.update(head_sha=base, reviewed_head_sha=base)
                    )
                else:
                    old.coherent_review_change(p, lambda r, base=base: r.update(merged_commit=base))
                self.refused(p)

    def test_strict_detector_and_patch_span_integer_equality(self):
        for kind in ("detector", "patch", "finding"):
            with self.subTest(kind=kind):
                p = old.fixture()
                repin_span(
                    p,
                    detector_value=True if kind == "detector" else 1,
                    finding_value=True if kind == "finding" else 1,
                    patch_value=True if kind == "patch" else 1,
                )
                self.refused(p)
        for kind in ("detector", "patch"):
            for value in (True, 1.0):
                with self.subTest(kind=kind, value_type=type(value).__name__):
                    p = old.fixture()
                    repin_span(
                        p,
                        detector_value=0,
                        finding_value=0,
                        patch_value=0,
                        detector_end=value if kind == "detector" else 1,
                        finding_end=1,
                        patch_end=value if kind == "patch" else 1,
                    )
                    self.refused(p)

    def test_review_identity_nonnull_and_strict_json_identity(self):
        for value, witness in (
            (None, None),
            (1, True),
            (True, 1),
            (True, True),
            (1, 1.0),
            (1.0, 1.0),
            ("1", 1),
        ):
            with self.subTest(value_type=type(value).__name__, witness_type=type(witness).__name__):
                p = old.fixture()
                old.coherent_review_change(p, lambda r, value=value: r.update(review_id=value))
                p["witnesses"]["review_authority"]["review_id"] = witness
                self.refused(p)
        p = old.fixture()
        old.coherent_review_change(p, lambda r: r.update(pr_number=1))
        p["witnesses"]["review_authority"]["pr_number"] = True
        self.refused(p)

    def test_selected_absent_cannot_overrule_explicit_owner_recheck_failure(self):
        for drift in (
            {"status": "owner-unknown", "new": 0, "worsened": 0},
            {"status": "unknown", "new": 0, "worsened": 0},
            {"status": "complete", "new": 1, "worsened": 0},
            {"status": "complete", "new": 0, "worsened": 1},
            {"status": "no-new-findings", "reasons": ["owner-unknown"], "findings": []},
            {"status": "no-new-findings", "reasons": [], "findings": [{"fixture": "new"}]},
            {"status": "complete", "new": False, "worsened": 0},
        ):
            with self.subTest(drift=drift):
                p = old.fixture()
                old.coherent_verify_change(
                    p, lambda e, drift=drift: e["recheck"].update(owner_drift=drift)
                )
                self.refused(p)

    def test_positive_exact_integer_span_same_pr_merge_oid_and_complete_owner_recheck(self):
        p = old.fixture()
        repin_span(p, 15, 15, 15)
        old.coherent_review_change(p, lambda r: r.update(merged_commit=r["head_sha"]))
        old.coherent_verify_change(
            p,
            lambda e: e["recheck"].update(
                owner_drift={"status": "complete", "new": 0, "worsened": 0}
            ),
        )
        r = self.invoke(p)
        self.assertIsNotNone(r)
        self.assertEqual(r["stage"], "accepted-source")
        self.assertEqual(r, self.invoke(p))
        # Legitimate numeric review ID and native empty owner recheck.
        p = old.fixture()
        old.coherent_review_change(p, lambda review: review.update(review_id=42))
        p["witnesses"]["review_authority"]["review_id"] = 42
        old.coherent_verify_change(
            p,
            lambda e: e["recheck"].update(
                owner_drift={"status": "no-new-findings", "reasons": [], "findings": []}
            ),
        )
        self.assertEqual(self.invoke(p)["stage"], "accepted-source")


if __name__ == "__main__":
    unittest.main()
