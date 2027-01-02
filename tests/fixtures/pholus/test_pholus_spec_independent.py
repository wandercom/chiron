"""Frozen independent observable P0 synthesis oracle; fixture only, no actual authority."""

import copy
import hashlib
import json
import unicodedata
import unittest
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

FIXTURES = json.loads(Path(__file__).with_name("fixtures.json").read_text())
CITATIONS = [
    dict(evidence_ref="D@1#2", authority_ref="A2"),
    dict(evidence_ref="S@3#1", authority_ref="A1"),
]
S_CITATION = [CITATIONS[1]]
EFFECTS = dict(external_calls=0, mutations=0, grants=0, executed_tests=0)


def normalize(x):
    if isinstance(x, str):
        return unicodedata.normalize("NFC", x)
    if isinstance(x, list):
        return [normalize(v) for v in x]
    if isinstance(x, dict):
        return {normalize(k): normalize(v) for k, v in x.items()}
    return x


def digest(kind, value):
    raw = json.dumps(
        normalize({"kind": kind, "version": 1, "value": value}),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def fields(obj, names):
    return {name: obj[name] for name in names}


def run_compile(packet):
    # Import outside I/O denial; computation itself must have no external effects.
    from factory_runtime.pholus_spec import compile_spec

    p = copy.deepcopy(packet)
    with (
        patch("builtins.open", side_effect=AssertionError("fixture compiler attempted file I/O")),
        patch("socket.socket", side_effect=AssertionError("fixture compiler attempted network")),
        patch(
            "subprocess.Popen", side_effect=AssertionError("fixture compiler attempted execution")
        ),
        patch("os.system", side_effect=AssertionError("fixture compiler attempted shell")),
    ):
        out = compile_spec(p)
    if p != packet:
        raise AssertionError("compiler mutated input")
    return out


class PholusP0Independent(unittest.TestCase):
    def result(self, name):
        packet = FIXTURES[name]
        out = run_compile(packet)
        self.assertEqual(out["schema"], "pholus-report/1")
        self.assertEqual(out["effects"], EFFECTS)
        r = out["scoped_report"]
        self.assertEqual(r["scope"], packet["manifest"]["scope"])
        self.assertEqual(r["evaluation_at"], packet["manifest"]["evaluation_at"])
        self.assertEqual(
            r["report_id"],
            digest("scoped-report", {k: v for k, v in r.items() if k != "report_id"}),
        )
        return out, r

    def held(self, name, allowed, reason=None):
        _, r = self.result(name)
        self.assertIn(r["disposition"], allowed)
        self.assertIsNone(r["candidate"])
        self.assertIsNone(r["support"])
        self.assertEqual(r["test_intents"], [])
        if reason:
            self.assertIn(reason, r["hold_reasons"])
        self.assertTrue(r["hold_reasons"] or r["diagnostics"])
        return r

    def test_01_compatible_normative_clauses_and_exact_citations(self):
        _, r = self.result("base")
        self.assertEqual(r["disposition"], "supported-candidate")
        cs = r["clauses"]
        self.assertEqual(
            [(c["term"], c["value"]) for c in cs],
            [("date-kind", "civil-date"), ("comparison-basis", "stay-local-civil-date")],
        )
        self.assertEqual(cs[0]["citations"], S_CITATION)
        self.assertEqual(cs[1]["citations"], CITATIONS)
        self.assertEqual(
            cs[0]["interval"], {"from": "2026-01-01T00:00:00Z", "to": "2027-01-01T00:00:00Z"}
        )
        self.assertEqual(
            cs[1]["interval"], {"from": "2026-02-01T00:00:00Z", "to": "2027-01-01T00:00:00Z"}
        )
        for c in cs:
            self.assertEqual(
                c["clause_id"], digest("clause", fields(c, ["term", "value", "scope", "interval"]))
            )
        c = r["candidate"]
        self.assertEqual(c["clause_ids"], [x["clause_id"] for x in cs])
        self.assertEqual(c["interval"], cs[1]["interval"])
        self.assertEqual(
            c["candidate_id"], digest("candidate", fields(c, ["clause_ids", "interval"]))
        )
        support = r["support"]
        self.assertEqual(support["citations"], CITATIONS)
        self.assertEqual(support["candidate_id"], c["candidate_id"])
        packet = FIXTURES["base"]
        value = {
            "candidate_id": c["candidate_id"],
            "citations": CITATIONS,
            "authority_records": sorted(packet["authorities"], key=lambda a: a["id"]),
            "evidence_records": sorted(
                [e for e in packet["evidence"] if e["ref"] in {"S@3#1", "D@1#2"}],
                key=lambda e: e["ref"],
            ),
        }
        self.assertEqual(support["support_id"], digest("support", value))
        self.assertEqual(len(r["test_intents"]), 1)

    def test_02_incompatible_scope_is_audited_not_normative(self):
        out, r = self.result("base")
        self.assertIn({"ref": "P@1#1", "reason": "scope-mismatch"}, out["excluded"])
        self.assertNotIn("P@1#1", {e["ref"] for e in r["classified"]})
        self.assertNotIn("P@1#1", {c["evidence_ref"] for c in r["support"]["citations"]})

    def test_03_authority_independently_verified_exact_owner_scope_and_revision(self):
        for name in [
            "missing_issuer",
            "wrong_owner",
            "wrong_jurisdiction",
            "unknown_authority",
            "wrong_revision",
        ]:
            with self.subTest(name=name):
                self.held(name, {"held-unknown"}, "authority-unknown")

    def test_04_later_repeated_unverified_note_is_not_supersession(self):
        _, old = self.result("base")
        _, new = self.result("repeated_note")
        self.assertEqual(new["candidate"], old["candidate"])
        self.assertEqual(new["support"], old["support"])
        self.assertEqual(new["test_intents"], old["test_intents"])
        self.assertEqual(new["superseded"], [])
        note = next(x for x in new["classified"] if x["ref"] == "N@1#1")
        self.assertIn(note["standing"], {"advisory", "non-authoritative"})
        self.assertEqual(new["disposition"], "supported-candidate")

    def test_05_real_authoritative_contradiction_preserves_both(self):
        r = self.held("contradiction", {"held-conflict"}, "normative-conflict")
        self.assertTrue(r["conflicts"])
        text = json.dumps(r["conflicts"], sort_keys=True)
        for value in ["S@3#1", "X@1#1", "civil-date", "utc-instant"]:
            self.assertIn(value, text)
        self.assertEqual(r["superseded"], [])

    def test_06_supersession_exact_authority_scope_overlap_and_cycles(self):
        _, r = self.result("replacement_valid")
        self.assertEqual(r["disposition"], "supported-candidate")
        self.assertEqual(
            {(c["term"], c["value"]) for c in r["clauses"]},
            {("date-kind", "utc-instant"), ("comparison-basis", "utc-instant")},
        )
        self.assertEqual(
            {
                (s["replacement_ref"], s["displaced_ref"], s["authority_ref"])
                for s in r["superseded"]
            },
            {("X@1#1", "S@3#1", "A4"), ("X@1#1", "D@1#2", "A4")},
        )
        self.assertEqual(
            r["candidate"]["interval"],
            {"from": "2026-04-01T00:00:00Z", "to": "2027-01-01T00:00:00Z"},
        )
        self.assertEqual(r["test_intents"], [])
        for name in [
            "replacement_expired",
            "replacement_partial",
            "replacement_unverified",
            "replacement_cycle",
        ]:
            with self.subTest(name=name):
                self.held(name, {"held-conflict", "held-unknown", "invalid-input"})

    def test_07_observations_alone_cannot_yield_normative_claim(self):
        _, r = self.result("observations_only")
        self.assertEqual(r["disposition"], "hypothesis-only")
        self.assertIsNone(r["candidate"])
        self.assertIsNone(r["support"])
        self.assertEqual(r["clauses"], [])
        self.assertEqual(r["test_intents"], [])
        self.assertTrue(r["hypotheses"])
        text = json.dumps(r["hypotheses"])
        self.assertIn("I@1#4", text)
        self.assertIn("T@2#7", text)

    def test_08_required_coverage_partial_and_missing(self):
        for name, gap in [("partial_coverage", "specification"), ("missing_coverage", "directive")]:
            with self.subTest(name=name):
                r = self.held(name, {"held-unknown"}, "coverage-incomplete")
                self.assertIn(r["coverage"].get(gap, "unknown"), {"partial", "unknown"})

    def test_09_order_and_exact_duplicates_reproduce_whole_report(self):
        a, _ = self.result("base")
        b, _ = self.result("reordered_duplicate")
        self.assertEqual(a, b)
        self.assertEqual(a, run_compile(FIXTURES["base"]))

    def test_10_changed_revision_preserves_meaning_but_changes_support_and_intent(self):
        _, a = self.result("base")
        _, b = self.result("same_meaning_revision")
        self.assertEqual(a["candidate"], b["candidate"])
        self.assertEqual(
            [x["clause_id"] for x in a["clauses"]], [x["clause_id"] for x in b["clauses"]]
        )
        self.assertNotEqual(a["support"]["support_id"], b["support"]["support_id"])
        self.assertNotEqual(a["test_intents"][0]["intent_id"], b["test_intents"][0]["intent_id"])
        self.assertIn("S@4#1", json.dumps(b["support"]["citations"]))
        _, x = self.result("replacement_valid")
        self.assertNotEqual(x["candidate"]["candidate_id"], a["candidate"]["candidate_id"])

    def test_11_unrelated_evidence_and_authority_leave_scoped_report_untouched(self):
        a, r = self.result("base")
        b, q = self.result("unrelated")
        self.assertEqual(r, q)
        self.assertIn({"ref": "U@1#1", "reason": "scope-mismatch"}, b["excluded"])
        self.assertNotEqual(a["excluded"], b["excluded"])

    def test_12_invalid_interval_dangling_and_conflicting_immutable_content_isolation(self):
        self.held("invalid_interval", {"invalid-input", "held-unknown"})
        self.held("dangling_authority", {"invalid-input", "held-unknown"})
        self.held("divergent_immutable", {"invalid-input"})
        _, base = self.result("base")
        bad, other = self.result("invalid_unrelated")
        self.assertEqual(base, other)
        self.assertIn({"ref": "P@1#1", "reason": "invalid-unrelated"}, bad["excluded"])

    def test_13_literal_civil_date_oracle_discriminates_seeded_counterexample(self):
        from factory_runtime.pholus_spec import evaluate_test_intent

        _, r = self.result("base")
        intent = r["test_intents"][0]
        stay = date(2026, 3, 10)
        prev = date(2026, 3, 9)
        same = date(2026, 3, 10)
        expected = {
            "semantic_key_kind": "civil-date",
            "semantic_key_date": stay.isoformat(),
            "equal_reference": stay == same,
            "after_previous": stay > prev,
        }
        projected = (
            datetime(2026, 3, 10, tzinfo=UTC).astimezone(timezone(timedelta(hours=-7))).date()
        )
        self.assertEqual(projected, prev)  # independently computed seeded coercion witness
        faulty = {
            "semantic_key_kind": "utc-instant",
            "semantic_key_date": projected.isoformat(),
            "equal_reference": projected == same,
            "after_previous": projected > prev,
        }
        self.assertEqual(intent["kind"], "stay-civil-date-comparison/1")
        self.assertEqual(intent["expected"], expected)
        self.assertEqual(
            intent["inputs"],
            dict(
                stay_date="2026-03-10",
                fixed_offset="-07:00",
                reference_previous="2026-03-09",
                reference_equal="2026-03-10",
            ),
        )
        self.assertEqual(intent["normative_citations"], CITATIONS)
        self.assertEqual(intent["independence"], "literal-calendar-order")
        self.assertEqual(
            intent["falsifier"],
            dict(coerced_key_kind="utc-instant", projected_civil_date="2026-03-09"),
        )
        self.assertEqual(
            intent["intent_id"],
            digest("test-intent", {k: v for k, v in intent.items() if k != "intent_id"}),
        )
        self.assertEqual(evaluate_test_intent(intent, expected)["disposition"], "satisfied")
        failure = evaluate_test_intent(intent, faulty)
        self.assertEqual(failure["disposition"], "violated")
        self.assertEqual(set(failure["violations"]), set(expected))
        unknown = evaluate_test_intent(intent, {"semantic_key_date": stay.isoformat()})
        self.assertEqual(unknown["disposition"], "unknown")
        self.assertEqual(set(unknown["unknown"]), set(expected) - {"semantic_key_date"})

    def test_14_all_dispositions_inert_and_repeatable(self):
        for name, packet in FIXTURES.items():
            with self.subTest(name=name):
                first = run_compile(packet)
                second = run_compile(packet)
                self.assertEqual(first["effects"], EFFECTS)
                self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
