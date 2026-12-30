"""Source-free native routing regression: no provider launched by these fixtures."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.agents import harness
from harness.lane_agent import agent
from harness.model_settings import resolve
from harness.run_record import resident_command


class NativeRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="native-routing-fixture-")
        self.root = Path(self.tmp.name)
        self.config = self.root / "config.toml"
        self.config.write_text("[roles]\n", encoding="utf-8")
        self.env = {"HOME": str(self.root), "FACTORY_CONFIG": str(self.config)}

    def tearDown(self):
        self.tmp.cleanup()

    def selected(self, role, explicit=None, additions=None):
        return resolve(role, explicit=explicit, environ={**self.env, **(additions or {})})

    def assert_route(self, actual, agent_name, model="", effort=""):
        self.assertEqual(actual, {"agent": agent_name, "model": model, "effort": effort})

    def test_shipped_native_defaults_without_fixed_model(self):
        for role, native in (
            ("validator", "codex"),
            ("orchestrator", "agy"),
            ("coder", "codex"),
            ("tester", "codex"),
        ):
            with self.subTest(role=role):
                self.assert_route(self.selected(role), native)

    def test_explicit_and_role_environment_and_config_precedence(self):
        self.config.write_text(
            '[roles.coder]\nagent="claude"\nmodel="claude-config-fixture"\neffort="low"\n',
            encoding="utf-8",
        )
        self.assert_route(self.selected("coder"), "claude", "claude-config-fixture", "low")
        self.assert_route(
            self.selected(
                "coder",
                additions={
                    "FACTORY_CODER_AGENT": "codex",
                    "FACTORY_CODER_MODEL": "gpt-env-fixture",
                    "FACTORY_CODER_EFFORT": "medium",
                },
            ),
            "codex",
            "gpt-env-fixture",
            "medium",
        )
        self.assert_route(
            self.selected(
                "coder",
                {"agent": "agy", "model": "gemini-explicit-fixture", "effort": "high"},
                {
                    "FACTORY_CODER_AGENT": "codex",
                    "FACTORY_CODER_MODEL": "gpt-env-fixture",
                    "FACTORY_CODER_EFFORT": "medium",
                },
            ),
            "agy",
            "gemini-explicit-fixture",
            "high",
        )

    def test_agent_change_clears_other_harness_inherited_model_and_effort(self):
        self.config.write_text(
            '[roles.coder]\nagent="claude"\nmodel="claude-config-fixture"\neffort="low"\n',
            encoding="utf-8",
        )
        self.assert_route(
            self.selected("coder", additions={"FACTORY_CODER_AGENT": "codex"}), "codex"
        )
        self.assert_route(
            self.selected(
                "coder",
                {"agent": "agy"},
                {
                    "FACTORY_CODER_AGENT": "codex",
                    "FACTORY_CODER_MODEL": "gpt-env-fixture",
                    "FACTORY_CODER_EFFORT": "medium",
                },
            ),
            "agy",
        )
        self.assert_route(
            self.selected("coder", {"agent": "claude", "model": "claude-other-fixture"}),
            "claude",
            "claude-other-fixture",
            "low",
        )

    def test_known_families_stay_on_exact_native_harness(self):
        for adapter, model in (
            ("codex", "gpt-fixture-high"),
            ("codex-interactive", "gpt-fixture-high"),
            ("claude", "claude-fixture-medium"),
            ("agy", "gemini-4-carbon-high"),
            ("cursor-agent", "grok-4.7-high"),
        ):
            with self.subTest(adapter=adapter, model=model):
                # This pure selection does not attest availability in a provider catalog.
                self.assert_route(
                    self.selected("coder", {"agent": adapter, "model": model}), adapter, model
                )
        self.assert_route(
            self.selected("coder", {"agent": "muse", "model": "muse-fixture-model"}),
            "muse",
            "muse-fixture-model",
        )
        self.assert_route(
            self.selected("coder", {"agent": "cursor-agent", "model": "cursor-fixture-model"}),
            "cursor-agent",
            "cursor-fixture-model",
        )

    def test_known_family_cross_routes_fail_without_substitution(self):
        for adapter, model, route in (
            ("cursor-agent", "gemini-4-carbon-high", "agy"),
            ("agy", "gpt-fixture", "codex"),
            ("codex", "claude-fixture", "claude"),
            ("claude", "gemini-fixture", "agy"),
            ("agy", "grok-fixture", "cursor-agent"),
            ("codex", "grok-fixture", "cursor-agent"),
        ):
            with self.subTest(adapter=adapter, model=model):
                with self.assertRaises(ValueError) as raised:
                    self.selected("orchestrator", {"agent": adapter, "model": model})
                text = str(raised.exception).lower()
                for expected in (adapter, model, route):
                    self.assertIn(expected.lower(), text)
        with self.assertRaises(ValueError):
            self.selected("coder", {"model": "gemini-fixture"})

    def test_invalid_known_route_at_lower_configuration_layer_is_not_silent_fallback(self):
        self.config.write_text(
            '[roles.orchestrator]\nagent="cursor-agent"\nmodel="gemini-4-carbon-high"\n',
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            self.selected("orchestrator")
        self.config.write_text("[roles]\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.selected(
                "orchestrator",
                additions={
                    "FACTORY_ORCHESTRATOR_AGENT": "cursor-agent",
                    "FACTORY_ORCHESTRATOR_MODEL": "gemini-4-carbon-high",
                },
            )

    def test_unknown_model_exact_selection_and_local_ollama_exemption_no_provider_call(self):
        # Unknown names are never silently rewritten; this is not an availability attestation.
        self.assert_route(
            self.selected("coder", {"agent": "claude", "model": "custom-opaque-fixture"}),
            "claude",
            "custom-opaque-fixture",
        )
        self.assert_route(
            self.selected("coder", {"agent": "codex-ollama", "model": "claude-local-fixture"}),
            "codex-ollama",
            "claude-local-fixture",
        )

    def test_malformed_or_missing_explicit_config_refuses(self):
        self.config.write_text("[roles.invalid\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.selected("coder")
        self.config.unlink()
        with self.assertRaises((FileNotFoundError, ValueError)):
            self.selected("coder")

    def test_cursor_executable_identity_not_generic_agent_collision(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir(mode=0o700)
        for name, marker in (("agent", "GROK_SENTINEL"), ("cursor-agent", "CURSOR_SENTINEL")):
            path = bin_dir / name
            path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{marker}'\n", encoding="utf-8")
            path.chmod(0o700)
        self.assertEqual(harness("cursor-agent").executable, "cursor-agent")
        self.assertEqual(agent("cursor-agent").executable, "cursor-agent")
        # Isolate the chosen executable lookup; execute inert fixture files only.
        with patch.dict(os.environ, {"PATH": str(bin_dir), "HOME": str(self.root)}, clear=True):
            argv = resident_command(
                "cursor-agent", "cursor-fixture-model", "", "fixture", self.root
            )
        self.assertEqual(argv[0], "cursor-agent")
        selected = shutil.which(argv[0], path=str(bin_dir))
        self.assertEqual(selected, str(bin_dir / "cursor-agent"))
        out = subprocess.run(
            [selected],
            cwd=self.root,
            env={"PATH": str(bin_dir)},
            capture_output=True,
            text=True,
            check=True,
            timeout=3,
        )
        self.assertEqual(out.stdout.strip(), "CURSOR_SENTINEL")
        self.assertNotIn("GROK_SENTINEL", out.stdout)

    def test_direct_constructors_refuse_known_cross_family_without_rewriting_record(self):
        record = self.root / "recorded-active-selection.json"
        record.write_text(
            '{"agent":"cursor-agent","model":"gemini-4-carbon-high","effort":"high"}',
            encoding="utf-8",
        )
        before = record.read_bytes()
        # A recorded mismatch is held, not silently migrated into a fresh harness.
        with self.assertRaises(ValueError):
            resident_command(
                "cursor-agent", "gemini-4-carbon-high", "high", "synthetic fixture", self.root
            )
        with self.assertRaises(ValueError):
            harness("cursor-agent").turn(model="claude-fixture", effort="", cwd=self.root)
        self.assertEqual(record.read_bytes(), before)
        self.assertEqual(
            sorted(p.name for p in self.root.iterdir()),
            ["config.toml", "recorded-active-selection.json"],
        )

    def test_native_catalog_exact_model_available_or_deterministic_refusal_without_fallback(self):
        from harness.lane_agent import PreflightRefused, preflight

        bin_dir = self.root / "bin"
        bin_dir.mkdir(mode=0o700)
        for name in ("agy", "cursor-agent", "agent"):
            f = bin_dir / name
            f.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
            f.chmod(0o700)
        env = {**self.env, "PATH": str(bin_dir)}
        calls = []

        def runner(argv, **kwargs):
            calls.append(list(argv))
            cmd = [Path(argv[0]).name, *argv[1:]]
            if cmd == ["agy", "login", "--status"]:
                return subprocess.CompletedProcess(argv, 0, stdout="Signed in (fixture)", stderr="")
            if cmd == ["agy", "models"]:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=(
                        "gemini-4-hydrogen-high\tGemini Hydrogen (High)\n"
                        "gemini-helium-high\tGemini Helium (High)\n"
                    ),
                    stderr="",
                )
            if cmd == ["cursor-agent", "status", "--format", "json"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout='{"isAuthenticated":true}', stderr=""
                )
            if cmd == ["cursor-agent", "models"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="cursor-fixture-model - Cursor Fixture\n", stderr=""
                )
            raise AssertionError("unexpected or substituted provider command: " + repr(cmd))

        self.assertTrue(
            preflight(
                "agy", model="gemini-4-hydrogen-high", environ=env, runner=runner, cwd=self.root
            )
        )
        self.assertEqual(
            [[Path(a[0]).name, *a[1:]] for a in calls],
            [["agy", "login", "--status"], ["agy", "models"]],
        )
        calls.clear()
        with self.assertRaises(PreflightRefused) as missing:
            preflight(
                "agy", model="gemini-4-carbon-high", environ=env, runner=runner, cwd=self.root
            )
        err = str(missing.exception) + " " + missing.exception.remediation
        self.assertIn("gemini-4-carbon-high", err)
        self.assertIn("gemini-4-hydrogen-high", err)
        self.assertEqual(
            [[Path(a[0]).name, *a[1:]] for a in calls],
            [["agy", "login", "--status"], ["agy", "models"]],
        )
        calls.clear()
        self.assertTrue(
            preflight(
                "cursor-agent",
                model="cursor-fixture-model",
                environ=env,
                runner=runner,
                cwd=self.root,
            )
        )
        self.assertEqual(
            [[Path(a[0]).name, *a[1:]] for a in calls],
            [["cursor-agent", "status", "--format", "json"], ["cursor-agent", "models"]],
        )
        calls.clear()
        with self.assertRaises(PreflightRefused) as missing_cursor:
            preflight(
                "cursor-agent", model="cursor-fixture", environ=env, runner=runner, cwd=self.root
            )
        self.assertIn(
            "cursor-fixture-model",
            str(missing_cursor.exception) + " " + missing_cursor.exception.remediation,
        )
        self.assertEqual(
            [[Path(a[0]).name, *a[1:]] for a in calls],
            [["cursor-agent", "status", "--format", "json"], ["cursor-agent", "models"]],
        )
        calls.clear()
        with self.assertRaises((ValueError, PreflightRefused)):
            preflight(
                "cursor-agent",
                model="gemini-4-hydrogen-high",
                environ=env,
                runner=runner,
                cwd=self.root,
            )
        self.assertEqual(calls, [], "known cross-family model refuses before any provider command")
