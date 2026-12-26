"""Separate route-status ordinary review controls; no actual provider or runtime effects."""

import os
import unittest

from tests import test_independent_route_status as prior


class RoleSuccessor(unittest.TestCase):
    setUp = prior.RouteStatus.setUp
    tearDown = prior.RouteStatus.tearDown
    stub = prior.RouteStatus.stub
    snapshot = prior.RouteStatus.snapshot
    proc = prior.RouteStatus.proc
    get = prior.RouteStatus.get
    no_calls = prior.RouteStatus.no_calls

    def one(self, role, *args, status=0, extra=None):
        rows = self.get("--role", role, *args, status=status, extra=extra)["routes"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["role"], role)
        return rows[0]

    def catalog_stub(self, directory, label):
        p = directory / "agy"
        p.write_text(
            f"#!/bin/sh\nprintf '%s\\n' '{label}' \"$@\" >> '{self.calls}'\n"
            '[ "$#" -eq 1 ] && [ "$1" = models ] || exit 97\n'
            "printf 'gemini-fixture\\tTitle\\n'\nexit 0\n"
        )
        p.chmod(0o755)
        return p

    def test_bound_and_role_specific_fallback(self):
        bound = self.root / "bound"
        runtime = self.root / "runtime"
        bound.mkdir()
        runtime.mkdir()
        targets = {
            "bound": self.catalog_stub(bound, "bound"),
            "ambient": self.catalog_stub(self.bin, "ambient"),
            "runtime": self.catalog_stub(runtime, "runtime"),
        }
        (bound / "notes.txt").write_text("inert")
        targets["runtime"].chmod(0o555)
        runtime.chmod(0o555)
        args = (
            "--agent",
            "agy",
            "--model",
            "gemini-fixture",
            "--check-catalog",
            "--runtime-dir",
            str(runtime),
        )
        try:
            for binding in ("bound", "partial", "none"):
                if binding == "partial":
                    targets["bound"].unlink()
                    self.stub(bound, "codex")
                extra = {"FACTORY_AGENT_BIN": "" if binding == "none" else str(bound)}
                for role in ("orchestrator", "coder"):
                    with self.subTest(binding=binding, role=role):
                        expect = (
                            "bound"
                            if binding == "bound"
                            else "ambient"
                            if role == "orchestrator"
                            else "runtime"
                        )
                        before = self.calls.read_text().splitlines() if self.calls.exists() else []
                        r = self.one(role, *args, extra=extra)
                        self.assertTrue(os.path.samefile(r["executable"]["path"], targets[expect]))
                        self.assertEqual(
                            r["executable"]["provenance"],
                            "entrypoint-binding" if expect == "bound" else "path-lookup",
                        )
                        self.assertEqual(r["catalog"]["status"], "listed")
                        self.assertEqual(
                            self.calls.read_text().splitlines(), before + [expect, "models"]
                        )
            # Irrelevant invalid author runtime cannot refuse a coordinator.
            r = self.one(
                "validator", "--agent", "agy", "--runtime-dir", str(self.root / "missing-runtime")
            )
            self.assertTrue(os.path.samefile(r["executable"]["path"], targets["ambient"]))
            r = self.one(
                "coder",
                "--agent",
                "agy",
                "--runtime-dir",
                str(self.root / "missing-runtime"),
                status=1,
            )
            self.assertEqual(r["reason"], "runtime-path-invalid")
        finally:
            runtime.chmod(0o755)

    def test_invalid_binding_never_ambient_fallback(self):
        directory = self.root / "binding"
        directory.mkdir()
        missing = self.root / "absent"
        for value in (str(missing), "relative", str(directory)):
            with self.subTest(value=value):
                r = self.one(
                    "coder",
                    "--agent",
                    "agy",
                    "--model",
                    "gemini-fixture",
                    "--check-catalog",
                    status=1,
                    extra={"FACTORY_AGENT_BIN": value},
                )
                self.assertEqual(r["reason"], "entrypoint-binding-invalid")
                self.no_calls()
        for name, mode in (("agy", 0o644), ("agent", 0o755), ("unexpected", 0o755)):
            p = directory / name
            p.write_text("synthetic fixture")
            p.chmod(mode)
            with self.subTest(name=name):
                r = self.one(
                    "orchestrator",
                    "--agent",
                    "agy",
                    "--model",
                    "gemini-fixture",
                    "--check-catalog",
                    status=1,
                    extra={"FACTORY_AGENT_BIN": str(directory)},
                )
                self.assertEqual(r["reason"], "entrypoint-binding-invalid")
                self.no_calls()
            p.unlink()

    def test_role_specific_native_registry(self):
        for executable in ("ollama", "prime-agent", "muse"):
            self.stub(self.bin, executable)
        for role in ("validator", "orchestrator"):
            for agent in ("codex-interactive", "codex-ollama", "claude-ollama"):
                with self.subTest(role=role, agent=agent):
                    r = self.one(role, "--agent", agent, "--check-catalog", status=1)
                    self.assertEqual(r["reason"], "native-adapter-unsupported")
            r = self.one(role, "--agent", "ollama", "--model", "fixture:latest", "--check-catalog")
            self.assertEqual(r["routing"], "compatible")
            self.assertEqual(r["executable"]["name"], "ollama")
            self.assertEqual(r["catalog"]["status"], "not-applicable")
            for args in ((), ("--model", "bad model")):
                with self.subTest(role=role, args=args):
                    r = self.one(role, "--agent", "ollama", *args, status=1)
                    self.assertEqual(r["reason"], "invalid-selection")
        r = self.one("validator", "--agent", "kickoff", "--check-catalog")
        self.assertEqual(r["routing"], "compatible")
        self.assertIsNone(r["executable"]["path"])
        self.assertEqual(r["catalog"]["status"], "not-applicable")
        for role, agent in (("orchestrator", "kickoff"), ("coder", "ollama")):
            r = self.one(role, "--agent", agent, status=1)
            self.assertEqual(r["reason"], "native-adapter-unsupported")
        for agent in ("codex-interactive", "codex-ollama", "claude-ollama"):
            args = ("--model", "fixture:latest") if agent.endswith("ollama") else ()
            r = self.one(
                "coder", "--agent", agent, *args, extra={"FACTORY_CLAUDE_LAUNCHER": "claude"}
            )
            self.assertEqual(r["routing"], "compatible")
        self.no_calls()

    def test_invalid_utf8_stdout_and_stderr_are_typed(self):
        for invalid in ("stdout", "stderr"):
            with self.subTest(invalid=invalid):
                p = self.bin / "agy"
                base = (
                    f"#!/bin/sh\nprintf '%s\\n' agy \"$@\" >> '{self.calls}'\n"
                    '[ "$#" -eq 1 ] && [ "$1" = models ] || exit 97\n'
                    "printf 'gemini-fixture\\tTitle\\n'\n"
                )
                p.write_text(
                    base + "printf '\\377'" + (" >&2" if invalid == "stderr" else "") + "\n"
                )
                p.chmod(0o755)
                count = len(self.calls.read_text().splitlines()) if self.calls.exists() else 0
                r = self.one(
                    "coder",
                    "--agent",
                    "agy",
                    "--model",
                    "gemini-fixture",
                    "--check-catalog",
                    status=1,
                )
                self.assertEqual(r["routing"], "refused")
                self.assertEqual(r["reason"], "catalog-probe-failed")
                self.assertEqual(r["catalog"], {"status": "probe-failed", "models": []})
                self.assertEqual(self.calls.read_text().splitlines()[count:], ["agy", "models"])
        self.catalog_stub(self.bin, "valid")
        r = self.one("coder", "--agent", "agy", "--model", "gemini-fixture", "--check-catalog")
        self.assertEqual(r["catalog"]["status"], "listed")


if __name__ == "__main__":
    unittest.main()
