"""Independent actual CLI catalog / literal argument controls in a synthetic source clone."""

import json
import os
import subprocess
import unittest

from tests import test_independent_route_status as prior


class RoutePostready(unittest.TestCase):
    setUp = prior.RouteStatus.setUp
    tearDown = prior.RouteStatus.tearDown
    stub = prior.RouteStatus.stub
    snapshot = prior.RouteStatus.snapshot
    proc = prior.RouteStatus.proc
    get = prior.RouteStatus.get
    no_calls = prior.RouteStatus.no_calls

    def direct(self, *args):
        root = self.fixture_source
        env = {
            **self.env,
            "PYTHONSAFEPATH": "1",
            "PYTHONPATH": os.pathsep.join(
                str(p) for p in (root / "harness/trusted_startup", root / "harness", root)
            ),
        }
        return subprocess.run(
            [prior.PYTHON, str(root / "harness/route_status.py"), *args],
            cwd=root,
            env=env,
            capture_output=True,
            check=False,
            timeout=15,
        )

    def typed(self, p):
        self.assertNotIn(prior.SENTINEL.encode(), p.stdout + p.stderr)
        self.assertNotIn(b"Traceback", p.stdout + p.stderr)
        report = json.loads(p.stdout)
        self.assertEqual(report["schema"], "factory-native-route/1")
        self.assertEqual(report["effects"], prior.EFFECTS)
        self.assertEqual(len(report["routes"]), 1)
        return report

    def test_exact_catalog_model_with_spaces_and_parentheses(self):
        exact = "gemini-fixture (Preview)"
        self.stub(self.bin, "agy", exact + "\\tSynthetic title\\ngemini-other\\tSafe title\\n")
        # Public startup resolver and exact native catalog verification both accept the
        # same synthetic literal; run the existing functions against the mapped clone.
        startup = subprocess.run(
            [
                prior.PYTHON,
                str(self.fixture_source / "harness/model_settings.py"),
                "coder",
                "--agent",
                "agy",
                "--model",
                exact,
            ],
            cwd=self.fixture_source,
            env=self.env,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(startup.returncode, 0, startup.stderr)
        self.assertEqual(startup.stdout.split(b"\0"), [b"agy", exact.encode(), b"", b""])
        env = {
            **self.env,
            "PYTHONPATH": os.pathsep.join(
                str(p)
                for p in (
                    self.fixture_source / "harness/trusted_startup",
                    self.fixture_source / "harness",
                    self.fixture_source,
                )
            ),
        }
        startup_probe = subprocess.run(
            [
                prior.PYTHON,
                "-c",
                (
                    "import os,sys,pathlib,lane_agent; "
                    "lane_agent.verify_native_catalog('agy',sys.argv[1],sys.argv[2],"
                    "environ=os.environ,cwd=pathlib.Path.cwd())"
                ),
                exact,
                str(self.bin / "agy"),
            ],
            cwd=self.fixture_source,
            env=env,
            capture_output=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(startup_probe.returncode, 0, startup_probe.stderr)
        self.assertEqual(self.calls.read_text().splitlines(), ["agy", "models"])
        self.calls.unlink()
        for role in ("coder", "orchestrator"):
            for model, expect in [
                (exact, "listed"),
                ("gemini-fixture(Preview)", "not-listed"),
                ("gemini-fixture (Preview )", "not-listed"),
            ]:
                with self.subTest(role=role, model=model):
                    self.stub(
                        self.bin, "agy", exact + "\\tSynthetic title\\ngemini-other\\tSafe title\\n"
                    )
                    before = self.calls.read_text().splitlines() if self.calls.exists() else []
                    p = self.proc(
                        "route-status",
                        "--json",
                        f"--role={role}",
                        "--agent=agy",
                        f"--model={model}",
                        "--check-catalog",
                    )
                    r = self.typed(p)["routes"][0]
                    self.assertEqual(r["catalog"]["status"], expect)
                    self.assertEqual(p.returncode == 0, expect == "listed")
                    self.assertEqual(
                        r["routing"], "compatible" if expect == "listed" else "refused"
                    )
                    self.assertEqual(r["selection"]["model"]["redacted"], True)
                    self.assertIsNone(r["selection"]["model"]["value"])
                    self.assertNotIn(exact.encode(), p.stdout + p.stderr)
                    self.assertIn("gemini-other", r["catalog"]["models"])
                    self.assertEqual(
                        self.calls.read_text().splitlines(), before + ["agy", "models"]
                    )

    def test_option_like_and_empty_values_are_literal_outer_inner_parity(self):
        cases = [
            ("coder", ("--agent=codex", "--model=--bogus")),
            ("coder", ("--agent=codex", "--model=--check-catalog")),
            ("coder", ("--agent=--check-catalog",)),
            ("tester", ("--agent=codex", "--effort=--check-catalog")),
            ("orchestrator", ("--agent=agy", "--model=--check-catalog")),
            ("coder", ("--agent=codex", "--model=", "--effort=")),
            ("orchestrator", ("--agent=agy", "--model=", "--effort=")),
            ("coder", ("--agent=codex", "--model=gpt-fixture", "--effort=high")),
        ]
        for role, opts in cases:
            with self.subTest(role=role, opts=opts):
                self.cfg.write_text(
                    f'[roles.{role}]\nagent="codex"\nmodel="gpt-config"\neffort="high"\n'
                )
                before = self.snapshot()
                args = (f"--role={role}", *opts)
                internal = self.direct(*args)
                expected = self.typed(internal)
                outer = self.proc("route-status", "--json", *args)
                actual = self.typed(outer)
                self.assertEqual(outer.returncode, internal.returncode)
                self.assertEqual(actual, expected)
                self.assertEqual(self.snapshot(), before)
                self.no_calls()

    def test_fixture_managed_policy_absent_compatible_conflicting(self):
        self.stub(self.bin, "agy", "gemini-fixture\\tTitle\\n")
        args = ("--role=coder", "--agent=agy", "--model=gemini-fixture", "--check-catalog")
        for settings, expected in (
            (None, "listed"),
            ({"userSettings": {"enableAdc": False}}, "listed"),
            ({"userSettings": {"enableAdc": True}}, "probe-failed"),
        ):
            with self.subTest(settings=settings):
                if settings is None:
                    self.fixture_policy.unlink(missing_ok=True)
                else:
                    self.fixture_policy.write_text(json.dumps(settings))
                before = self.fixture_policy.read_bytes() if self.fixture_policy.exists() else None
                count = len(self.calls.read_text().splitlines()) if self.calls.exists() else 0
                result = self.typed(self.proc("route-status", "--json", *args))["routes"][0]
                self.assertEqual(result["catalog"]["status"], expected)
                after = self.fixture_policy.read_bytes() if self.fixture_policy.exists() else None
                self.assertEqual(after, before)
                lines = self.calls.read_text().splitlines() if self.calls.exists() else []
                self.assertEqual(
                    lines[count:], [] if expected == "probe-failed" else ["agy", "models"]
                )


if __name__ == "__main__":
    unittest.main()
