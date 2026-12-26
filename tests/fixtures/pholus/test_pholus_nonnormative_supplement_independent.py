"""Supplementary independently selected prior/note temporal boundaries."""

import unittest

from test_pholus_nonnormative_independent import BEFORE, CLAUSES, END, START, packet, pure


class PriorNoteTemporalIndependent(unittest.TestCase):
    def test_relevant_prior_note_malformed_rule_boundary(self):
        for ref in ("P@1#1", "N@1#1"):
            for at in (BEFORE, START):
                with self.subTest(ref=ref, at=at):
                    p = packet(at, ref)
                    p["supersessions"][0]["replacement_ref"] = "foreign@1#1"
                    r = pure(p)["scoped_report"]
                    if at == BEFORE:
                        self.assertEqual(r["disposition"], "supported-candidate")
                        self.assertEqual(r["candidate"]["interval"]["to"], START)
                        self.assertEqual(
                            {(c["term"], c["value"]) for c in r["clauses"]}, CLAUSES
                        )
                    else:
                        self.assertEqual(r["disposition"], "invalid-input")
                        self.assertIsNone(r["candidate"])
                        self.assertIsNone(r["support"])
                        self.assertEqual(r["test_intents"], [])

    def test_prior_note_unrelated_or_uncited_stable(self):
        for ref in ("P@1#1", "N@1#1"):
            for at in (BEFORE, START):
                for scoped, malformed in ((False, True), (True, False)):
                    with self.subTest(ref=ref, at=at, scoped=scoped, malformed=malformed):
                        p = packet(at, ref, scoped=scoped, malformed=malformed)
                        if malformed:
                            p["supersessions"][0]["replacement_ref"] = "foreign@1#1"
                        r = pure(p)["scoped_report"]
                        self.assertEqual(r["disposition"], "supported-candidate")
                        self.assertEqual(r["candidate"]["interval"]["to"], END)
                        self.assertEqual(
                            {(c["term"], c["value"]) for c in r["clauses"]}, CLAUSES
                        )


if __name__ == "__main__":
    unittest.main()
