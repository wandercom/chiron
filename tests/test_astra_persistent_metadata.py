import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest

p = pathlib.Path(__file__).resolve().parents[1] / "harness/model_settings.py"
spec = importlib.util.spec_from_file_location("model_settings", p)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)


class Metadata(unittest.TestCase):
    def test_legacy_closed_effort_retained(self):
        for v in ("", "minimal", "low", "medium", "high", "xhigh", "max"):
            for model in ("gpt-6.3-astra", "legacy-model"):
                self.assertEqual(
                    m.retained_codex_effort(
                        {"agent": "codex", "model": model, "effort": v}, model
                    ),
                    v,
                )
        self.assertEqual(m.retained_codex_effort({}, "gpt-6.3-astra"), "")

    def test_persistent_only_exact_original_astra_and_adapter(self):
        for a in ("codex", "codex-interactive"):
            self.assertEqual(
                m.retained_codex_effort(
                    {"agent": a, "model": "gpt-6.3-astra", "effort": "persistent"},
                    "gpt-6.3-astra",
                ),
                "persistent",
            )
        for a, stored, original in [
            ("claude", "gpt-6.3-astra", "gpt-6.3-astra"),
            ("codex", "other", "gpt-6.3-astra"),
            ("codex", "gpt-6.3-astra", "other"),
            ("codex", "gpt-6.3-astra ", "gpt-6.3-astra"),
            ("codex", "Gpt-6.3-astra", "gpt-6.3-astra"),
            (None, "gpt-6.3-astra", "gpt-6.3-astra"),
        ]:
            with (
                self.subTest(a=a, stored=stored, original=original),
                self.assertRaises(ValueError),
            ):
                m.retained_codex_effort(
                    {"agent": a, "model": stored, "effort": "persistent"}, original
                )

    def test_malformed_and_unknown_refused(self):
        for v in (
            None,
            42,
            True,
            [],
            {},
            "unknown",
            "Persistent",
            "persistent ",
            " high",
        ):
            with self.subTest(v=v), self.assertRaises(ValueError):
                m.retained_codex_effort(
                    {"agent": "codex", "model": "gpt-6.3-astra", "effort": v},
                    "gpt-6.3-astra",
                )
        for v in (None, [], 42, "{}"):
            with self.assertRaises(ValueError):
                m.retained_codex_effort(v, "gpt-6.3-astra")
        for v in (None, 42, True, {}):
            with self.assertRaises(ValueError):
                m.retained_codex_effort({"model": v, "effort": "high"}, "gpt-6.3-astra")

    def test_strict_json_file_no_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "metadata.json"
            raw = json.dumps(
                {"agent": "codex", "model": "gpt-6.3-astra", "effort": "persistent"}
            ).encode()
            p.write_bytes(raw)
            self.assertEqual(
                m.read_retained_codex_effort(p, "gpt-6.3-astra"), "persistent"
            )
            self.assertEqual(p.read_bytes(), raw)
            for raw in (
                b"{",
                b"[]",
                b'{"agent":"codex","model":"gpt-6.3-astra","effort":"low","effort":"persistent"}',
                b'{"model":12,"effort":"high"}',
                b'{"effort":null}',
            ):
                p.write_bytes(raw)
                with self.assertRaises(ValueError):
                    m.read_retained_codex_effort(p, "gpt-6.3-astra")
                self.assertEqual(p.read_bytes(), raw)


class Capability(unittest.TestCase):
    def test_exact_supported_literal_only(self):
        for adapter in ("codex", "codex-interactive"):
            self.assertIsNone(m.author_effort(adapter, "persistent", "gpt-6.3-astra"))
        for adapter, model in [
            ("codex", ""),
            ("codex", "GPT-6.3-astra"),
            ("codex", "other"),
            ("codex-interactive", "gpt-6.3-astra "),
            ("cursor-agent", "gpt-6.3-astra"),
            ("codex-ollama", "gpt-6.3-astra"),
            ("claude", "gpt-6.3-astra"),
            ("unknown", "gpt-6.3-astra"),
        ]:
            with (
                self.subTest(adapter=adapter, model=model),
                self.assertRaises(ValueError),
            ):
                m.author_effort(adapter, "persistent", model)
        for effort in ("Persistent", "persistent ", "unknown"):
            with self.assertRaises(ValueError):
                m.author_effort("codex", effort, "gpt-6.3-astra")

    def test_prior_enum_and_restrictions(self):
        for adapter in ("codex", "codex-interactive"):
            for effort in ("", "minimal", "low", "medium", "high", "xhigh", "max"):
                self.assertIsNone(m.author_effort(adapter, effort, "legacy-model"))
        for adapter in ("cursor-agent", "codex-ollama"):
            self.assertIsNone(m.author_effort(adapter, "", "legacy-model"))
            for effort in ("minimal", "low", "medium", "high", "xhigh", "max"):
                with self.assertRaises(ValueError):
                    m.author_effort(adapter, effort, "legacy-model")


if __name__ == "__main__":
    unittest.main()
