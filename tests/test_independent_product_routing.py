"""Frozen source-free fixture oracle for FB3K product routing."""

from __future__ import annotations

import copy
import hashlib
import json
import unittest

from factory_runtime.product_routing import resolve


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


def seal(record):
    record.pop("digest", None)
    record["digest"] = digest(record)
    return record


def assignment(**changes):
    row = dict(
        tenant="fixture-tenant",
        scope_kind="issue",
        scope_id="fixture-issue",
        decision_type="product-scope",
        assignment_id="fixture-assignment",
        revision=1,
        owner_id="fixture-person",
        channel_id="fixture-channel",
        source_kind="confirmed-current",
        source_ref="fixture-record",
        source_sha256=digest("fixture source"),
        verified_fixture=True,
        recorded_at=990000,
        observed_at=990000,
        effective_from=None,
        effective_until=None,
        supersedes=None,
    )
    row.update(changes)
    return seal(row)


def case(*records, **query):
    q = dict(
        tenant="fixture-tenant",
        request_id="fixture-request",
        project_id=None,
        issue_id="fixture-issue",
        decision_type="product-scope",
        question_sha256=digest("fixture question"),
        as_of=1000000,
    )
    q.update(query)
    return dict(
        schema="factory-product-routing-fixture/1",
        mode="fixture-only",
        query=q,
        policy=dict(max_observation_age_ms=60000),
        assignments=list(records),
        prior_question_keys=[],
    )


class Routing(unittest.TestCase):
    resolve = staticmethod(resolve)

    def report(self, fixture, status):
        before = copy.deepcopy(fixture)
        result = self.resolve(fixture)
        self.assertEqual(before, fixture)
        self.assertEqual(result["schema"], "factory-product-routing-report/1")
        self.assertIs(result["fixture_only"], True)
        self.assertEqual(result["status"], status)
        self.assertEqual(result["authority"], "none")
        self.assertIs(result["dispatch"], False)
        self.assertIs(result["send"], False)
        self.assertEqual(result["acceptance"], "not-evaluated")
        self.assertNotIn("fixture-record", json.dumps(result))
        if status != "resolved":
            for key in (
                "owner_id",
                "channel_id",
                "assignment_id",
                "assignment_revision",
                "assignment_digest",
                "effective_from",
                "effective_until",
                "question_key",
            ):
                self.assertIsNone(result[key], key)
            self.assertEqual(result["question_state"], "unresolved")
            self.assertTrue(result["reason"])
        else:
            self.assertIsNone(result["reason"])
        return result

    def test_exact_issue_fallback_current_confirmation_no_invented_effective_date(self):
        r = assignment()
        out = self.report(case(r), "resolved")
        self.assertEqual((out["scope_kind"], out["scope_id"]), ("issue", "fixture-issue"))
        self.assertEqual(out["owner_id"], r["owner_id"])
        self.assertEqual(out["channel_id"], r["channel_id"])
        self.assertEqual(out["assignment_digest"], r["digest"])
        self.assertIsNone(out["effective_from"])
        self.assertIsNone(out["effective_until"])

    def test_project_priority_and_exact_scope_type_tenant(self):
        project = assignment(scope_kind="project", scope_id="fixture-project")
        self.report(case(assignment(), project_id="fixture-project"), "unknown")
        self.report(case(project, project_id="fixture-project"), "resolved")
        for changes in (
            dict(tenant="other-tenant"),
            dict(decision_type="architecture"),
            dict(scope_id="other-issue"),
            dict(scope_kind="project"),
        ):
            with self.subTest(changes=changes):
                self.report(case(assignment(**changes)), "unknown")

    def test_unverified_pointer_and_literal_boolean(self):
        self.report(case(), "unknown")
        for row in (
            assignment(verified_fixture=False),
            assignment(verified_fixture=1),
            assignment(source_kind="routing-pointer"),
        ):
            with self.subTest(row=row["digest"]):
                self.report(case(row), "unknown")

    def test_dates_freshness_and_exclusive_effective_endpoint(self):
        for row in (
            assignment(recorded_at=1000001, observed_at=1000001),
            assignment(effective_from=1000001),
            assignment(effective_until=1000000),
            assignment(observed_at=939999, recorded_at=939999),
        ):
            with self.subTest(row=row["digest"]):
                self.report(case(row), "unknown")
        self.report(case(assignment(observed_at=940000, recorded_at=940000)), "resolved")
        self.report(case(assignment(effective_from=950000, effective_until=1000001)), "resolved")

    def test_duplicate_exact_and_conflicting_current_assignment(self):
        r = assignment()
        self.assertEqual(
            self.report(case(r), "resolved"), self.report(case(r, copy.deepcopy(r)), "resolved")
        )
        other = assignment(assignment_id="other-assignment", owner_id="other-person")
        self.report(case(r, other), "conflict")
        fork = assignment(owner_id="other-person")
        self.report(case(r, fork), "conflict")

    def test_explicit_supersession_not_recency_and_unverified_cannot_supersede(self):
        old = assignment()
        link = {k: old[k] for k in ("assignment_id", "revision", "digest")}
        new = assignment(
            revision=2,
            owner_id="new-person",
            recorded_at=995000,
            observed_at=995000,
            supersedes=link,
        )
        out = self.report(case(old, new), "resolved")
        self.assertEqual(out["owner_id"], "new-person")
        self.assertEqual(out["assignment_revision"], 2)
        unverified = seal({**new, "verified_fixture": False})
        self.assertEqual(
            self.report(case(old, unverified), "resolved")["owner_id"], "fixture-person"
        )
        no_link = seal({**new, "supersedes": None})
        self.report(case(old, no_link), "conflict")

    def test_tampered_digest_refuses_no_owner(self):
        row = assignment()
        row["owner_id"] = "tampered"
        self.report(case(row), "unknown")

    def test_question_dedup_identity_and_material_revision(self):
        row = assignment()
        fixture = case(row)
        out = self.report(fixture, "resolved")
        expected = digest(
            [
                "factory-product-question-v1",
                "fixture-tenant",
                "fixture-request",
                "issue",
                "fixture-issue",
                "product-scope",
                fixture["query"]["question_sha256"],
                row["assignment_id"],
                1,
                row["owner_id"],
                row["channel_id"],
            ]
        )
        self.assertEqual(out["question_key"], expected)
        self.assertEqual(out["question_state"], "new")
        fixture["prior_question_keys"] = [expected]
        self.assertEqual(self.report(fixture, "resolved")["question_state"], "already-recorded")
        updated = copy.deepcopy(fixture)
        updated["query"]["question_sha256"] = digest("material revision")
        self.assertNotEqual(self.report(updated, "resolved")["question_key"], expected)
        self.assertEqual(self.report(updated, "resolved")["question_state"], "new")
        refreshed = seal({**row, "observed_at": 991000, "recorded_at": 991000})
        self.assertEqual(self.report(case(refreshed), "resolved")["question_key"], expected)
        revised = assignment(revision=2)
        self.assertNotEqual(self.report(case(revised), "resolved")["question_key"], expected)

    def test_effective_successor_retirement_does_not_resurrect_predecessor(self):
        old = assignment(effective_from=900000)
        link = {k: old[k] for k in ("assignment_id", "revision", "digest")}
        successor = assignment(
            revision=2,
            owner_id="successor-person",
            recorded_at=995000,
            observed_at=995000,
            effective_from=995000,
            effective_until=1000000,
            supersedes=link,
        )
        # At the exclusive expiry, predecessor remains historical rather than returning.
        self.report(case(old, successor), "unknown")
        self.report(case(successor, old), "unknown")
        valid = seal({**successor, "effective_until": 1000001})
        self.assertEqual(self.report(case(old, valid), "resolved")["owner_id"], "successor-person")
        future = seal({**successor, "effective_from": 1000001, "effective_until": 1000010})
        pointer = seal({**valid, "source_kind": "routing-pointer"})
        unverified = seal({**valid, "verified_fixture": False})
        for not_effective in (future, pointer, unverified):
            with self.subTest(row=not_effective["digest"]):
                self.assertEqual(
                    self.report(case(old, not_effective), "resolved")["owner_id"], "fixture-person"
                )

    def test_foreign_malformed_witness_isolation_and_outer_envelope_refusal(self):
        local = assignment()
        foreign = assignment(tenant="other-tenant", verified_fixture=1)
        self.assertEqual(
            self.report(case(local, foreign), "resolved"), self.report(case(local), "resolved")
        )
        invalid = case(local)
        invalid["query"] = "not-a-query"
        with self.assertRaises(ValueError):
            self.resolve(invalid)


if __name__ == "__main__":
    unittest.main()
