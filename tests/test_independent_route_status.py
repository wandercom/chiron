"""Source-free synthetic CLI smoke: no actual provider, config or work records."""

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# CI has the repository's immutable merged/startup resolver in the same checkout.
# The frozen external-baseline oracle was separately run against the old source.
SOURCE = Path(__file__).resolve().parents[1]
BASELINE = SOURCE
PYTHON = sys.executable
ROLES = ["validator", "orchestrator", "coder", "tester"]
SENTINEL = "SYNTHETIC_UNRELATED_SECRET_DO_NOT_REFLECT"
EFFECTS = {"provider_turns": 0, "writes": 0, "authority_granted": False}


class RouteStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="route-status-fixture-")
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.cfg = self.home / ".config/factory/config.toml"
        self.cfg.parent.mkdir(parents=True)
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.bin),
            "PYTHONPATH": str(SOURCE),
            "PYTHONDONTWRITEBYTECODE": "1",
            "OPENAI_API_KEY": SENTINEL,
            "FACTORY_TESTER_UNRELATED_SECRET": SENTINEL,
        }
        for name in ("agent", "codex", "agy", "cursor-agent", "claude"):
            self.stub(self.bin, name)
        self.record = self.root / "active-run.json"
        self.record.write_text('{"synthetic":"immutable"}')

        # Only a disposable copy of the exact checkout receives this fixture path mapping.
        # The production policy lookup and actual machine policy are never read or modified.
        self.fixture_source = self.root / "source"
        self.fixture_source.mkdir()
        for dirname in ("factory_core", "factory_runtime", "harness"):
            shutil.copytree(
                SOURCE / dirname,
                self.fixture_source / dirname,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        shutil.copyfile(SOURCE / "pyproject.toml", self.fixture_source / "pyproject.toml")
        fixture_module = self.fixture_source / "harness/agy_billing.py"
        original = fixture_module.read_text()
        tree = ast.parse(original)
        function = next(
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "managed_policy_path"
        )
        lines = original.splitlines(keepends=True)
        lines[function.lineno - 1 : function.end_lineno] = [
            "def managed_policy_path() -> Path:\n",
            '    return Path.home() / ".fixture-managed-antigravity.json"\n',
        ]
        fixture_module.write_text("".join(lines))
        self.fixture_policy = self.home / ".fixture-managed-antigravity.json"

    def tearDown(self):
        self.tmp.cleanup()

    def stub(self, directory, name, listing="", status=0, delay=0):
        p = directory / name
        p.write_text(
            f"#!/bin/sh\nprintf '%s\\n' '{name}' \"$@\" >> '{self.calls}'\n"
            f'[ "$#" -eq 1 ] && [ "$1" = models ] || exit 97\n'
            + (f"/bin/sleep {delay}\n" if delay else "")
            + f"printf '%b' '{listing}'\nprintf '%s' '{SENTINEL}' >&2\nexit {status}\n"
        )
        p.chmod(0o755)
        return p

    def snapshot(self):
        return (
            self.record.read_bytes(),
            self.record.stat().st_ino,
            (
                (self.cfg.read_bytes(), self.cfg.stat().st_ino)
                if self.cfg.exists()
                else None
            ),
        )

    def proc(self, *args, extra=None, baseline=False, timeout=30):
        env = {**self.env, **(extra or {}), "PYTHONPATH": str(self.fixture_source)}
        # BASELINE equals SOURCE in this retained test suite; never execute an
        # unmapped real-host policy lookup even for the baseline parity case.
        if baseline:
            self.assertEqual(BASELINE, SOURCE)
        cwd = self.fixture_source
        command = [PYTHON, "-m", "factory_runtime.cli", *args]
        return subprocess.run(
            command, check=False, cwd=cwd, env=env, capture_output=True, timeout=timeout
        )

    def get(self, *args, status=0, extra=None):
        before = self.snapshot()
        p = self.proc("route-status", "--json", *args, extra=extra)
        self.assertEqual(p.returncode == 0, status == 0, (p.stdout, p.stderr))
        self.assertNotIn(SENTINEL.encode(), p.stdout + p.stderr)
        self.assertNotIn(b"Traceback", p.stdout + p.stderr)
        value = json.loads(p.stdout)
        self.assertEqual(value["schema"], "factory-native-route/1")
        self.assertEqual(value["scope"], "fresh-invocation")
        self.assertEqual(value["effects"], EFFECTS)
        self.assertEqual(self.snapshot(), before)
        return value

    def role(self, *args, status=0, extra=None):
        routes = self.get("--role", "coder", *args, status=status, extra=extra)[
            "routes"
        ]
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["role"], "coder")
        return routes[0]

    def startup(self, route, *args, extra=None):
        env = {**self.env, **(extra or {}), "PYTHONPATH": str(BASELINE)}
        p = subprocess.run(
            [PYTHON, str(BASELINE / "harness/model_settings.py"), route["role"], *args],
            check=False,
            env=env,
            capture_output=True,
            cwd=BASELINE,
            timeout=10,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        expected = p.stdout.decode().split("\0")
        self.assertEqual(expected.pop(), "")
        self.assertEqual(
            [route["selection"][f]["value"] for f in ("agent", "model", "effort")],
            expected,
        )

    def field(self, route, field, value, origin, reset=False):
        self.assertEqual(
            route["selection"][field],
            {
                "value": value,
                "origin": origin,
                "reset_by_agent": reset,
                "redacted": False,
            },
        )

    def no_calls(self):
        self.assertFalse(self.calls.exists())

    def test_defaults_compare_all_startup_roles(self):
        report = self.get()
        self.assertEqual([r["role"] for r in report["routes"]], ROLES)
        for r in report["routes"]:
            native = "agy" if r["role"] == "orchestrator" else "codex"
            self.field(r, "agent", native, "shipped-default")
            self.field(r, "model", "", "shipped-default")
            self.field(r, "effort", "", "shipped-default")
            self.assertEqual(r["routing"], "compatible")
            self.assertEqual(r["catalog"]["status"], "not-checked")
            self.startup(r)
        self.no_calls()

    def test_origin_partial_alias_reset_and_empty(self):
        self.cfg.write_text(
            '[roles.coder]\nagent="codex"\nmodel="gpt-fixture"\neffort="high"\n'
        )
        extra = {
            "FACTORY_CODER_AGENT": "codex-interactive",
            "FACTORY_CODER_EFFORT": "medium",
        }
        r = self.role("--model", "", extra=extra)
        self.field(r, "agent", "codex-interactive", "environment")
        # Actual tmux startup omits empty explicit model flags; the raw resolver
        # API's distinct explicit-empty behavior is covered in the presence matrix.
        self.field(r, "model", "gpt-fixture", "local-config")
        self.field(r, "effort", "medium", "environment")
        self.startup(r, extra=extra)
        r = self.role("--agent", "agy", extra=extra)
        self.field(r, "agent", "agy", "explicit-run")
        self.field(r, "model", "", "explicit-run", True)
        self.field(r, "effort", "", "explicit-run", True)
        self.startup(r, "--agent", "agy", extra=extra)
        r = self.role(extra={"FACTORY_CODER_MODEL": "gpt-env"})
        self.field(r, "agent", "codex", "local-config")
        self.field(r, "model", "gpt-env", "environment")
        self.field(r, "effort", "high", "local-config")
        self.no_calls()

    def test_known_mismatch_no_fallback(self):
        for model in ("gemini-fixture", "claude-fixture"):
            self.cfg.write_text(
                f'[roles.coder]\nagent="cursor-agent"\nmodel="{model}"\n'
            )
            r = self.role("--check-catalog", status=1)
            self.assertEqual(r["routing"], "refused")
            self.assertEqual(r["reason"], "native-route-mismatch")
        r = self.role("--agent", "grok", "--model", "grok-fixture", status=1)
        self.assertEqual(r["reason"], "native-adapter-unsupported")
        self.no_calls()

    def test_config_error_minimized(self):
        self.cfg.write_text(f"[roles.coder\n{SENTINEL}")
        r = self.role(status=1)
        self.assertEqual(r["routing"], "configuration-invalid")
        missing = self.root / (SENTINEL + "-absent.toml")
        r = self.role(status=1, extra={"FACTORY_CONFIG": str(missing)})
        self.assertEqual(r["reason"], "configuration-invalid")
        self.no_calls()

    def test_native_path_real_traversal_and_runtime(self):
        directory = self.root / "real"
        directory.mkdir()
        sub = directory / "sub"
        sub.mkdir()
        link = self.bin / "hop"
        link.symlink_to(sub, target_is_directory=True)
        decoy = self.bin / "cursor-agent"
        target = self.stub(directory, "cursor-agent")
        path = str(link) + "/..:" + str(self.bin)
        r = self.role("--agent", "cursor-agent", extra={"PATH": path})
        exe = r["executable"]
        self.assertEqual(exe["name"], "cursor-agent")
        self.assertEqual(exe["provenance"], "path-lookup")
        self.assertTrue(os.path.samefile(exe["path"], target))
        runtime = self.root / "runtime"
        runtime.mkdir()
        native = self.stub(runtime, "cursor-agent")
        native.chmod(0o555)
        runtime.chmod(0o555)
        try:
            r = self.role("--agent", "cursor-agent", "--runtime-dir", str(runtime))
            self.assertTrue(os.path.samefile(r["executable"]["path"], native))
        finally:
            runtime.chmod(0o755)
        decoy.unlink()
        r = self.role("--agent", "cursor-agent", status=1)
        self.assertEqual(r["executable"]["name"], "cursor-agent")
        self.assertEqual(r["executable"]["provenance"], "not-found")
        self.no_calls()

    def test_catalog_exact_no_prompt(self):
        for agent, model, listing in [
            ("agy", "gemini-fixture", "gemini-fixture\\tFixture\\n"),
            ("cursor-agent", "composer-fixture", "composer-fixture - Fixture\\n"),
        ]:
            self.stub(self.bin, agent, listing + "invalid value SECRET\\n")
            r = self.role("--agent", agent, "--model", model)
            self.assertEqual(r["catalog"]["status"], "not-checked")
            r = self.role("--agent", agent, "--model", model, "--check-catalog")
            self.assertEqual(r["catalog"]["status"], "listed")
            self.assertIn(model, r["catalog"]["models"])
            r = self.role(
                "--agent",
                agent,
                "--model",
                model + "-missing",
                "--check-catalog",
                status=1,
            )
            self.assertEqual(r["catalog"]["status"], "not-listed")
            self.assertIn(model, r["catalog"]["models"])
        self.assertEqual(
            self.calls.read_text().splitlines(),
            [
                "agy",
                "models",
                "agy",
                "models",
                "cursor-agent",
                "models",
                "cursor-agent",
                "models",
            ],
        )
        before = self.calls.read_bytes()
        for args in (
            ["--agent", "codex", "--model", "gpt-fixture"],
            ["--agent", "agy"],
        ):
            r = self.role(*args, "--check-catalog")
            self.assertEqual(r["catalog"]["status"], "not-applicable")
        self.assertEqual(self.calls.read_bytes(), before)

    def test_catalog_failed_and_missing(self):
        self.stub(self.bin, "agy", "gemini-fixture\\tTitle\\n", status=3)
        args = ("--agent", "agy", "--model", "gemini-fixture", "--check-catalog")
        r = self.role(*args, status=1)
        self.assertEqual(r["catalog"]["status"], "probe-failed")
        self.assertEqual(r["reason"], "catalog-probe-failed")
        self.stub(self.bin, "agy", delay=21)
        r = self.role(*args, status=1)
        self.assertEqual(r["catalog"]["status"], "probe-failed")
        (self.bin / "agy").unlink()
        r = self.role(*args, status=1)
        self.assertEqual(r["catalog"]["status"], "unavailable")
        self.assertEqual(
            self.calls.read_text().splitlines(), ["agy", "models", "agy", "models"]
        )

    def test_version_and_invalid_args(self):
        version = self.proc("version", "--json")
        self.assertEqual(version.returncode, 0, version.stderr)
        a = self.get()
        self.assertEqual(a["build"], json.loads(version.stdout))
        self.assertEqual(a, self.get())
        for args in (("--agent", "codex"), ("--role", "unknown")):
            p = self.proc("route-status", "--json", *args)
            self.assertNotEqual(p.returncode, 0)
            self.assertEqual(p.stdout, b"")
        self.no_calls()


if __name__ == "__main__":
    unittest.main()
