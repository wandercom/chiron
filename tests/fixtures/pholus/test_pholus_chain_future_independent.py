"""Independent synthetic chained supersession and future-conflict interval oracle."""

import copy
import hashlib
import unittest

from test_pholus_p0_expiry_independent import FIXTURES, pure

JUNE = "2026-06-01T00:00:00Z"
MAY_END = "2026-05-31T23:59:59Z"
APRIL = "2026-04-01T00:00:00Z"
MARCH_END = "2026-03-31T23:59:59Z"
OLD_END = "2027-01-01T00:00:00Z"
MAY = "2026-05-01T00:00:00Z"


def chain(at, expiry=True):
    p = copy.deepcopy(FIXTURES["replacement_valid"])
    p["manifest"]["evaluation_at"] = at
    a3 = next(x for x in p["authorities"] if x["id"] == "A3")
    a4 = next(x for x in p["authorities"] if x["id"] == "A4")
    a5 = copy.deepcopy(a3)
    a5.update(id="A5", applies_to=["Y@1#1"])
    a6 = copy.deepcopy(a4)
    a6.update(id="A6", applies_to=["Y@1#1", "X@1#1"])
    p["authorities"].extend([a5, a6])
    if expiry:
        a3["interval"]["to"] = JUNE
    x = next(e for e in p["evidence"] if e["ref"] == "X@1#1")
    y = copy.deepcopy(x)
    y.update(
        ref="Y@1#1",
        source="Y",
        authority_refs=["A5"],
        digest=hashlib.sha256(b"synthetic Y replacement evidence").hexdigest(),
    )
    p["evidence"].append(y)
    r = copy.deepcopy(p["supersessions"][0])
    r.update(id="R2", authority_ref="A6", displaced_refs=["X@1#1"], replacement_ref="Y@1#1")
    p["supersessions"].append(r)
    return p


def future(at, unrelated=False):
    p = copy.deepcopy(FIXTURES["contradiction"])
    p["manifest"]["evaluation_at"] = at
    if unrelated:
        x = next(e for e in p["evidence"] if e["ref"] == "X@1#1")
        a = next(e for e in p["authorities"] if e["id"] == "A3")
        x["scope"]["entity"] = "other-stay"
        a["scope"]["entity"] = "other-stay"
    return p


class PholusChainFutureIndependent(unittest.TestCase):
    def supported(self, p, expected_end, expected_clauses):
        r = pure(p)["scoped_report"]
        self.assertEqual(r["disposition"], "supported-candidate")
        self.assertEqual(r["candidate"]["interval"]["to"], expected_end)
        self.assertEqual({(c["term"], c["value"]) for c in r["clauses"]}, expected_clauses)
        self.assertIsNotNone(r["support"])
        return r

    def conflict(self, p):
        r = pure(p)["scoped_report"]
        self.assertEqual(r["disposition"], "held-conflict")
        self.assertIsNone(r["candidate"])
        self.assertIsNone(r["support"])
        self.assertEqual(r["test_intents"], [])
        self.assertTrue(r["conflicts"])

    def test_intermediate_replacement_authority_expiry_limits_chain(self):
        expected = {("date-kind", "utc-instant"), ("comparison-basis", "utc-instant")}
        for at in (MAY, MAY_END):
            with self.subTest(at=at):
                r = self.supported(chain(at), JUNE, expected)
                self.assertEqual(r["candidate"]["interval"]["from"], APRIL)
                self.assertEqual(len(r["superseded"]), 3)
                self.assertEqual(r["test_intents"], [])
        self.conflict(chain(JUNE))
        for at in (MAY, MAY_END, JUNE):
            with self.subTest(nonexpiring=at):
                self.supported(chain(at, expiry=False), OLD_END, expected)

    def test_future_relevant_conflict_bounds_existing_candidate_at_activation(self):
        expected = {("date-kind", "civil-date"), ("comparison-basis", "stay-local-civil-date")}
        for at in ("2026-03-15T00:00:00Z", MARCH_END):
            with self.subTest(at=at):
                self.supported(future(at), APRIL, expected)
        self.conflict(future(APRIL))
        # An identifiably unrelated future competing specification cannot shorten this scope.
        for at in (MARCH_END, APRIL):
            with self.subTest(unrelated=at):
                self.supported(future(at, unrelated=True), OLD_END, expected)


if __name__ == "__main__":
    unittest.main()
