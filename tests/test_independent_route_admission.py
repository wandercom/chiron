"""Independent fresh-route admission diagnostics; fixture-only executable paths."""

import os
import unittest

from tests import test_independent_route_status_successor as prev


class TestAdmission(unittest.TestCase):
    setUp = prev.RoleSuccessor.setUp
    tearDown = prev.RoleSuccessor.tearDown
    stub = prev.RoleSuccessor.stub
    snapshot = prev.RoleSuccessor.snapshot
    proc = prev.RoleSuccessor.proc
    get = prev.RoleSuccessor.get
    no_calls = prev.RoleSuccessor.no_calls
    one = prev.RoleSuccessor.one

    def test_author_admissibility_and_legacy_model(self):
        self.stub(self.bin, "ollama")
        rejected = [
            ("cursor-agent", "composer-fixture", "high", {}),
            ("codex", "gpt-fixture", "unknown", {}),
            ("codex-ollama", "fixture:latest", "low", {}),
            ("codex-ollama", "", "", {}),
            ("codex-ollama", "bad model", "", {}),
            ("codex-ollama", "fixture:latest", "", {"FACTORY_LANE_OLLAMA_MODEL": "other"}),
            ("claude-ollama", "", "", {"FACTORY_CLAUDE_LAUNCHER": "claude"}),
            ("claude-ollama", "bad model", "", {"FACTORY_CLAUDE_LAUNCHER": "claude"}),
        ]
        for agent, model, effort, extra in rejected:
            with self.subTest(agent=agent, model=model, effort=effort, extra=bool(extra)):
                r = self.one(
                    "coder",
                    "--agent",
                    agent,
                    "--model",
                    model,
                    "--effort",
                    effort,
                    "--check-catalog",
                    status=1,
                    extra=extra,
                )
                self.assertEqual(r["reason"], "invalid-selection")
                self.no_calls()
        for agent in ("codex-ollama", "claude-ollama"):
            r = self.one(
                "tester",
                "--agent",
                agent,
                "--model",
                "fixture:latest",
                "--effort",
                "",
                "--check-catalog",
                extra={"FACTORY_CLAUDE_LAUNCHER": "claude"},
            )
            self.assertEqual(r["routing"], "compatible")
            self.assertEqual(r["catalog"]["status"], "not-applicable")
        r = self.one(
            "coder",
            "--agent",
            "codex-ollama",
            "--check-catalog",
            extra={"FACTORY_LANE_OLLAMA_MODEL": "fixture:latest"},
        )
        self.assertEqual(
            r["selection"]["model"],
            {
                "value": "fixture:latest",
                "origin": "environment",
                "reset_by_agent": False,
                "redacted": False,
            },
        )
        self.assertEqual(r["routing"], "compatible")
        self.no_calls()

    def test_direct_and_bound_native_launcher(self):
        (self.bin / "claude").unlink()
        wrapper = self.stub(self.bin, "fixture-claude")
        shell = self.stub(self.bin, "fixture-shell")
        for name in (str(wrapper), "fixture-claude"):
            for role, agent in (
                ("validator", "claude"),
                ("coder", "claude"),
                ("tester", "claude-ollama"),
            ):
                with self.subTest(name=name, role=role, agent=agent):
                    args = ["--agent", agent]
                    if agent.endswith("ollama"):
                        args += ["--model", "fixture:latest"]
                    r = self.one(
                        role, *args, extra={"FACTORY_CLAUDE_LAUNCHER": name, "SHELL": str(shell)}
                    )
                    self.assertEqual(r["executable"]["name"], "fixture-claude")
                    self.assertEqual(r["executable"]["provenance"], "native-launcher")
                    self.assertTrue(os.path.samefile(r["executable"]["path"], wrapper))
        bound = self.root / "bound"
        bound.mkdir()
        claude = self.stub(bound, "claude")
        for role in ("validator", "coder"):
            r = self.one(
                role,
                "--agent",
                "claude",
                extra={
                    "FACTORY_AGENT_BIN": str(bound),
                    "FACTORY_CLAUDE_LAUNCHER": str(wrapper),
                    "SHELL": str(shell),
                },
            )
            self.assertEqual(r["executable"]["provenance"], "entrypoint-binding")
            self.assertTrue(os.path.samefile(r["executable"]["path"], claude))
        self.no_calls()

    def test_no_profile_probe_uncertain_launcher_and_invalid(self):
        shell = self.stub(self.bin, "fixture-shell")
        extra = {"SHELL": str(shell)}
        for name in ("fixture-function", ""):
            with self.subTest(name=name):
                r = self.one(
                    "validator",
                    "--agent",
                    "claude",
                    status=1,
                    extra={**extra, "FACTORY_CLAUDE_LAUNCHER": name},
                )
                self.assertEqual(r["routing"], "not-evaluated")
                self.assertEqual(r["reason"], "launcher-not-evaluated")
                self.assertEqual(
                    r["executable"],
                    {"name": name or "cl", "path": None, "provenance": "not-evaluated"},
                )
                self.no_calls()
        cl = self.stub(self.bin, "cl")
        r = self.one("validator", "--agent", "claude", extra=extra)
        self.assertEqual(r["executable"]["name"], "cl")
        self.assertTrue(os.path.samefile(r["executable"]["path"], cl))
        self.assertEqual(r["executable"]["provenance"], "native-launcher")
        cl.unlink()
        for value, reason in (
            ("fixture command text", "invalid-selection"),
            (str(self.root / "absent-launcher"), "executable-missing"),
        ):
            with self.subTest(value=value):
                r = self.one(
                    "coder",
                    "--agent",
                    "claude",
                    status=1,
                    extra={**extra, "FACTORY_CLAUDE_LAUNCHER": value},
                )
                self.assertEqual(r["reason"], reason)
        r = self.one(
            "validator", "--agent", "claude", extra={"SHELL": str(self.root / "absent-shell")}
        )
        self.assertEqual(r["executable"]["provenance"], "path-lookup")
        self.assertTrue(os.path.samefile(r["executable"]["path"], self.bin / "claude"))
        self.no_calls()

    def test_cyclic_binding_refuses_typed_no_probe(self):
        bound = self.root / "binding"
        bound.mkdir()
        (bound / "agy").symlink_to("agy")
        cyclic = self.root / "cyclic-binding"
        cyclic.symlink_to("cyclic-binding")
        for directory in (bound, cyclic):
            with self.subTest(directory=directory.name):
                self.cyclic_refusal(directory)
        self.no_calls()

    def cyclic_refusal(self, bound):
        r = self.one(
            "coder",
            "--agent",
            "agy",
            "--model",
            "gemini-fixture",
            "--check-catalog",
            status=1,
            extra={"FACTORY_AGENT_BIN": str(bound)},
        )
        self.assertEqual(r["reason"], "entrypoint-binding-invalid")
        self.assertEqual(r["executable"]["provenance"], "not-evaluated")
        self.no_calls()
