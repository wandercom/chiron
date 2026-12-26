"""Independent synthetic temporal relatedness boundary regressions."""

import copy
import unittest

from test_pholus_p0_expiry_independent import FIXTURES, pure

BEFORE = "2026-02-28T23:59:59Z"
START = "2026-03-01T00:00:00Z"
END = "2027-01-01T00:00:00Z"
CLAUSES = {("date-kind", "civil-date"), ("comparison-basis", "stay-local-civil-date")}


def packet(at, ref, *, scoped=True, malformed=True):
    p = copy.deepcopy(FIXTURES["base"])
    p["manifest"]["evaluation_at"] = at
    target = next(row for row in p["evidence"] if row["ref"] == ref)
    target["scope"] = copy.deepcopy(p["manifest"]["scope"])
    if not scoped:
        target["scope"]["entity"] = "other-synthetic-entity"
    target["interval"]["from"] = START
    if malformed:
        rule = copy.deepcopy(FIXTURES["replacement_valid"]["supersessions"][0])
        prior = next(row for row in p["evidence"] if row["ref"] == "P@1#1")
        # Authenticated authority is intentionally absent; the claimed foreign
        # scope cannot hide a rule that cites a relevant active record.
        rule["scope"] = copy.deepcopy(prior["scope"])
        rule["scope"]["entity"] = "foreign-synthetic-entity"
        rule["authority_ref"] = "absent-authority"
        rule["replacement_ref"] = "P@1#1"
        rule["displaced_refs"] = [ref]
        rule["interval"]["from"] = "2026-01-01T00:00:00Z"
        p["supersessions"].append(rule)
    return p


class NonNormativeBoundaryIndependent(unittest.TestCase):
    def supported(self, packet_, end):
        r = pure(packet_)["scoped_report"]
        self.assertEqual(r["disposition"], "supported-candidate")
        self.assertEqual(r["candidate"]["interval"]["to"], end)
        self.assertEqual({(c["term"], c["value"]) for c in r["clauses"]}, CLAUSES)
        self.assertIsNotNone(r["support"])

    def test_delayed_related_incident_or_trace_bounds_prior_support(self):
        for ref in ("I@1#4", "T@2#7"):
            with self.subTest(ref=ref, phase="before"):
                self.supported(packet(BEFORE, ref), START)
            with self.subTest(ref=ref, phase="at"):
                r = pure(packet(START, ref))["scoped_report"]
                self.assertEqual(r["disposition"], "invalid-input")
                self.assertIsNone(r["candidate"])
                self.assertIsNone(r["support"])
                self.assertEqual(r["test_intents"], [])

    def test_unrelated_non_normative_boundary_does_not_shorten_support(self):
        for ref in ("I@1#4", "T@2#7"):
            for at in (BEFORE, START):
                with self.subTest(ref=ref, at=at):
                    self.supported(packet(at, ref, scoped=False), END)
                    self.supported(packet(at, ref, malformed=False), END)


if __name__ == "__main__":
    unittest.main()
