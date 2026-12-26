import importlib.util
import json
import pathlib
import sys
import unittest

p = pathlib.Path(__file__).resolve().parents[1] / "harness/model_settings.py"
spec = importlib.util.spec_from_file_location("model_settings", p)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
choices = {
    "tester": {"agent": "fixture-test", "model": "", "effort": ""},
    "coder": {"agent": "codex", "model": "gpt-6.3-astra", "effort": "persistent"},
    "orchestrator": {"agent": "fixture-orch", "model": 'M "quoted"', "effort": "high"},
    "validator": {"agent": "fixture-val", "model": "model-1", "effort": "low"},
}
roles = ["validator", "orchestrator", "coder", "tester"]
label = "Factory role assignments (literal metadata):"


def metadata(text):
    pos = text.index(label) + len(label)
    return json.JSONDecoder().raw_decode(text[pos:].lstrip())[0]


class Brief(unittest.TestCase):
    def test_coordinator_exact_literal_and_order(self):
        for r in roles[:2]:
            result = m.assignment_brief(r, choices)
            self.assertEqual(metadata(result), choices)
            self.assertEqual(list(metadata(result)), roles)
            self.assertEqual(
                result, m.assignment_brief(r, dict(reversed(list(choices.items()))))
            )

    def test_author_owns_only_exact_single_assignment(self):
        for r in roles[2:]:
            one = {r: choices[r]}
            result = m.assignment_brief(r, one)
            self.assertEqual(metadata(result), one)
            with self.assertRaises(ValueError):
                m.assignment_brief(r, choices)
        with self.assertRaises(ValueError):
            m.assignment_brief("coder", {"tester": choices["tester"]})

    def test_invalid_closed_shape(self):
        for r, c in [
            ("unknown", choices),
            ("validator", {"validator": choices["validator"]}),
            ("validator", {**choices, "other": choices["coder"]}),
            ("coder", {"coder": {"agent": "", "model": "x", "effort": "high"}}),
            (
                "coder",
                {"coder": {"agent": "a", "model": "x", "effort": "high", "extra": "x"}},
            ),
            ("coder", {"coder": {"agent": "a", "model": "x"}}),
            ("coder", {"coder": {"agent": "a", "model": 42, "effort": "high"}}),
            ("coder", {"coder": {"agent": "a", "model": "x\x00x", "effort": "high"}}),
        ]:
            with self.subTest(r=r, c=c), self.assertRaises(ValueError):
                m.assignment_brief(r, c)

    def test_text_not_authority(self):
        text = m.assignment_brief("coder", {"coder": choices["coder"]}).lower()
        for term in (
            "authorized",
            "native",
            "transport",
            "task",
            "network",
            "data",
            "override",
            "stop",
        ):
            self.assertIn(term, text)


class Repair(unittest.TestCase):
    def test_strict_json(self):
        self.assertEqual(
            m.strict_assignment_json('{"version":1,"choices":{}}'),
            {"version": 1, "choices": {}},
        )
        for x in (
            '{"version":1,"version":2}',
            '{"choices":{"coder":{},"coder":{}}}',
            '{"model":NaN}',
            "[1]",
            "{",
        ):
            with self.assertRaises(ValueError):
                m.strict_assignment_json(x)

    def test_exact_retained_and_alias_explicit(self):
        expected = {
            "agent": "codex-interactive",
            "model": "gpt-6.3-astra",
            "effort": "persistent",
        }
        self.assertIsNone(m.validate_author_assignment("coder", choices, expected, {}))
        for key, value in [
            ("agent", "fixture-other"),
            ("model", "other"),
            ("effort", "high"),
        ]:
            with self.assertRaises(ValueError):
                m.validate_author_assignment(
                    "coder", choices, {**expected, key: value}, {}
                )
        self.assertIsNone(
            m.validate_author_assignment(
                "coder", choices, {**expected, "effort": "high"}, {"effort": "high"}
            )
        )
        self.assertIsNone(
            m.validate_author_assignment(
                "coder",
                choices,
                {"agent": "fixture-other", "model": "", "effort": ""},
                {"agent": "fixture-other"},
            )
        )
        with self.assertRaises(ValueError):
            m.validate_author_assignment(
                "coder",
                choices,
                {
                    "agent": "fixture-other",
                    "model": "gpt-6.3-astra",
                    "effort": "persistent",
                },
                {"agent": "fixture-other"},
            )
        for explicit in ({"unknown": "foo"}, {"model": ""}, {"effort": "high\x00"}):
            with self.assertRaises(ValueError):
                m.validate_author_assignment("coder", choices, expected, explicit)

    def test_persistent_invalid_combo_refused(self):
        for bad in (
            {
                "agent": "fixture-other",
                "model": "gpt-6.3-astra",
                "effort": "persistent",
            },
            {"agent": "codex", "model": "other", "effort": "persistent"},
        ):
            selections = {**choices, "coder": bad}
            with self.assertRaises(ValueError):
                m.assignment_record(selections)
            with self.assertRaises(ValueError):
                m.read_assignment_record({"version": 1, "choices": selections})
            with self.assertRaises(ValueError):
                m.assignment_brief("coder", {"coder": bad})
        for version in (True, "1", 2, None):
            with self.assertRaises(ValueError):
                m.read_assignment_record({"version": version, "choices": choices})


if __name__ == "__main__":
    unittest.main()
