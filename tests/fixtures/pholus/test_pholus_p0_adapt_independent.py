"""Independent P0 Adapt regression oracle: raw identity and literal intent custody."""

import copy
import hashlib
import json
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import patch

FIXTURES = json.loads(Path(__file__).with_name("fixtures.json").read_text())
EFFECTS = {"external_calls": 0, "mutations": 0, "grants": 0, "executed_tests": 0}
OBSERVED = {
    "semantic_key_kind": "civil-date",
    "semantic_key_date": "2026-03-10",
    "equal_reference": True,
    "after_previous": True,
}


def identity(kind, value):
    data = json.dumps(
        {"kind": kind, "version": 1, "value": value},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()
    return "sha256:" + hashlib.sha256(data).hexdigest()


def pure(function, *values):
    before = copy.deepcopy(values)
    with (
        patch("builtins.open", side_effect=AssertionError("unexpected fixture I/O")),
        patch(
            "socket.socket", side_effect=AssertionError("unexpected fixture network")
        ),
        patch(
            "subprocess.Popen", side_effect=AssertionError("unexpected fixture process")
        ),
        patch("os.system", side_effect=AssertionError("unexpected fixture shell")),
    ):
        result = function(*values)
    if before != values:
        raise AssertionError("input mutated")
    return result


def malformed_foreign_pair():
    packet = copy.deepcopy(FIXTURES["base"])
    old = next(e for e in packet["evidence"] if e["ref"] == "P@1#1")
    packet["evidence"].remove(old)
    nfc = copy.deepcopy(old)
    nfc.pop("digest")
    nfc["scope"]["entity"] = "café"
    nfd = copy.deepcopy(nfc)
    nfd["scope"]["entity"] = "cafe\u0301"
    return packet, nfc, nfd


class PholusP0AdaptIndependent(unittest.TestCase):
    def test_01_nfc_nfd_raw_collision_never_changes_disposition_by_order(self):
        from factory_runtime.pholus_spec import compile_spec

        packet, nfc, nfd = malformed_foreign_pair()
        self.assertNotEqual(nfc, nfd)
        self.assertEqual(
            nfc["scope"]["entity"], unicodedata.normalize("NFC", nfd["scope"]["entity"])
        )
        outcomes = []
        for pair in ((nfc, nfd), (nfd, nfc)):
            p = copy.deepcopy(packet)
            p["evidence"].extend(copy.deepcopy(pair))
            outcomes.append(pure(compile_spec, p))
        # Raw divergent records cannot be normalized to one representative before
        # validation; NFD scope cannot establish a known unrelated record.
        for out in outcomes:
            self.assertEqual(out["effects"], EFFECTS)
        self.assertEqual(
            outcomes[0], outcomes[1], "raw duplicate ordering controls disposition"
        )
        for out in outcomes:
            r = out["scoped_report"]
            self.assertIn(
                r["disposition"], {"invalid-input", "held-unknown", "held-conflict"}
            )
            self.assertIsNone(r["candidate"])
            self.assertIsNone(r["support"])
            self.assertEqual(r["test_intents"], [])

    def test_02_nfc_only_known_unrelated_and_exact_duplicate_controls(self):
        from factory_runtime.pholus_spec import compile_spec

        packet, nfc, _ = malformed_foreign_pair()
        clean = pure(compile_spec, copy.deepcopy(packet))
        p = copy.deepcopy(packet)
        p["evidence"].append(nfc)
        one = pure(compile_spec, p)
        self.assertEqual(one["scoped_report"], clean["scoped_report"])
        self.assertEqual(one["scoped_report"]["disposition"], "supported-candidate")
        self.assertIn(
            {"ref": nfc["ref"], "reason": "invalid-unrelated"}, one["excluded"]
        )
        p["evidence"].append(copy.deepcopy(nfc))
        self.assertEqual(pure(compile_spec, p), one)
        positive = copy.deepcopy(FIXTURES["base"])
        expected = pure(compile_spec, positive)
        positive["evidence"].append(copy.deepcopy(positive["evidence"][0]))
        self.assertEqual(pure(compile_spec, positive), expected)

    def test_03_mutated_citation_must_not_reuse_original_intent_id(self):
        from factory_runtime.pholus_spec import compile_spec, evaluate_test_intent

        result = pure(compile_spec, copy.deepcopy(FIXTURES["base"]))
        intent = result["scoped_report"]["test_intents"][0]
        content = {k: v for k, v in intent.items() if k != "intent_id"}
        self.assertEqual(intent["intent_id"], identity("test-intent", content))
        self.assertEqual(intent["expected"], OBSERVED)
        self.assertEqual(
            pure(evaluate_test_intent, intent, OBSERVED)["disposition"], "satisfied"
        )
        stale = copy.deepcopy(intent)
        row = next(
            x for x in stale["normative_citations"] if x["evidence_ref"] == "S@3#1"
        )
        row["evidence_ref"] = "S@4#1"
        recalculated = identity(
            "test-intent", {k: v for k, v in stale.items() if k != "intent_id"}
        )
        self.assertNotEqual(recalculated, stale["intent_id"])
        invalid = pure(evaluate_test_intent, stale, OBSERVED)
        self.assertEqual(invalid["disposition"], "invalid-input")

    def test_04_valid_new_citation_has_new_id_and_preserves_literal_oracle(self):
        from factory_runtime.pholus_spec import compile_spec, evaluate_test_intent

        old = pure(compile_spec, copy.deepcopy(FIXTURES["base"]))["scoped_report"][
            "test_intents"
        ][0]
        new = pure(compile_spec, copy.deepcopy(FIXTURES["same_meaning_revision"]))[
            "scoped_report"
        ]["test_intents"][0]
        self.assertNotEqual(old["intent_id"], new["intent_id"])
        self.assertEqual(
            new["intent_id"],
            identity("test-intent", {k: v for k, v in new.items() if k != "intent_id"}),
        )
        self.assertEqual(new["expected"], OBSERVED)
        self.assertEqual(
            pure(evaluate_test_intent, new, OBSERVED)["disposition"], "satisfied"
        )
        faulty = {"semantic_key_date": "2026-03-09"}
        self.assertEqual(
            pure(evaluate_test_intent, new, faulty)["disposition"], "violated"
        )
        corrupt = copy.deepcopy(old)
        corrupt["intent_id"] = "sha256:" + "0" * 64
        self.assertEqual(
            pure(evaluate_test_intent, corrupt, OBSERVED)["disposition"],
            "invalid-input",
        )


if __name__ == "__main__":
    unittest.main()
