"""Independent P0 temporal handoff and closed-stdin synthetic regressions."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve()
FIXTURES = json.loads(HERE.with_name("fixtures.json").read_text())
OBSERVATIONS = json.loads(HERE.with_name("cli-observations.json").read_text())
CUTOFF = "2026-06-01T00:00:00Z"
BEFORE = "2026-05-31T23:59:59Z"
OLD_END = "2027-01-01T00:00:00Z"
START = "2026-04-01T00:00:00Z"
ERROR = b'{"error":"invalid-pholus-fixture"}\n'
EFFECTS = {"external_calls": 0, "mutations": 0, "grants": 0, "executed_tests": 0}


def encoded(value):
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode()


def expiring_packet(at=None):
    p = copy.deepcopy(FIXTURES["replacement_valid"])
    d = next(e for e in p["evidence"] if e["ref"] == "D@1#2")
    d["interval"]["to"] = CUTOFF
    if at is not None:
        p["manifest"]["evaluation_at"] = at
    return p


def pure(p):
    from factory_runtime.pholus_spec import compile_spec

    before = copy.deepcopy(p)
    with (
        patch("builtins.open", side_effect=AssertionError("unexpected P0 I/O")),
        patch("socket.socket", side_effect=AssertionError("unexpected P0 network")),
        patch("subprocess.Popen", side_effect=AssertionError("unexpected P0 process")),
        patch("os.system", side_effect=AssertionError("unexpected P0 shell")),
    ):
        out = compile_spec(p)
    if p != before:
        raise AssertionError("P0 mutated fixture")
    if out["effects"] != EFFECTS:
        raise AssertionError("P0 claims external effects")
    return out


class PholusTemporalIndependent(unittest.TestCase):
    def test_01_displaced_evidence_expiry_bounds_supported_candidate(self):
        for at in ("2026-05-01T00:00:00Z", BEFORE):
            with self.subTest(at=at):
                r = pure(expiring_packet(at))["scoped_report"]
                self.assertEqual(r["disposition"], "supported-candidate")
                self.assertEqual(
                    {(c["term"], c["value"]) for c in r["clauses"]},
                    {("date-kind", "utc-instant"), ("comparison-basis", "utc-instant")},
                )
                self.assertEqual(
                    r["candidate"]["interval"], {"from": START, "to": CUTOFF}
                )
                self.assertEqual(len(r["superseded"]), 2)
                self.assertEqual(r["test_intents"], [])

    def test_02_exact_boundary_recompile_and_nonexpiring_positive(self):
        r = pure(expiring_packet(CUTOFF))["scoped_report"]
        self.assertEqual(r["disposition"], "held-conflict")
        self.assertIsNone(r["candidate"])
        self.assertIsNone(r["support"])
        self.assertEqual(r["test_intents"], [])
        self.assertTrue(r["conflicts"])
        for at in ("2026-05-01T00:00:00Z", BEFORE, CUTOFF):
            with self.subTest(at=at):
                p = copy.deepcopy(FIXTURES["replacement_valid"])
                p["manifest"]["evaluation_at"] = at
                q = pure(p)["scoped_report"]
                self.assertEqual(q["disposition"], "supported-candidate")
                self.assertEqual(
                    q["candidate"]["interval"], {"from": START, "to": OLD_END}
                )
                self.assertEqual(len(q["superseded"]), 2)
                self.assertEqual(q["test_intents"], [])


def close_standard_input():
    os.close(0)


class PholusClosedStdinIndependent(unittest.TestCase):
    def setUp(self):
        src = next(p for p in HERE.parents if (p / "factory_runtime").is_dir())
        self.tmp = tempfile.TemporaryDirectory(prefix="pholus-closed-stdin-fixture-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        home, self.cwd, bins = (root / name for name in ("home", "cwd", "bin"))
        for p in (home, self.cwd, bins):
            p.mkdir()
        self.marker = root / "unexpected-native-call"
        for name in ("factory", "agy", "codex", "claude", "ollama", "cursor-agent"):
            script = bins / name
            script.write_text(f"#!/bin/sh\ntouch '{self.marker}'\nexit 97\n")
            script.chmod(0o700)
        self.env = {
            "HOME": str(home),
            "PATH": f"{bins}:/usr/bin:/bin",
            "PYTHONPATH": str(src),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
        }

    def run_cli(self, operation, data=None):
        args = [
            sys.executable,
            "-B",
            "-m",
            "factory_runtime.cli",
            "pholus-spec",
            operation,
            "--stdin",
        ]
        if data is None:
            result = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                preexec_fn=close_standard_input,
                env=self.env,
                cwd=self.cwd,
                capture_output=True,
                timeout=10,
                check=False,
            )
        else:
            result = subprocess.run(
                args,
                input=data,
                env=self.env,
                cwd=self.cwd,
                capture_output=True,
                timeout=10,
                check=False,
            )
        self.assertFalse(self.marker.exists())
        return result

    @unittest.skipUnless(os.name == "posix", "closed fd 0 fixture requires POSIX")
    def test_03_closed_fd_zero_both_public_commands_contract_error(self):
        for operation in ("compile", "evaluate"):
            with self.subTest(operation=operation):
                p = self.run_cli(operation)
                self.assertEqual(p.returncode, 2, (p.stdout, p.stderr))
                self.assertEqual(p.stdout, b"")
                self.assertEqual(p.stderr, ERROR)
                self.assertNotIn(b"Traceback", p.stderr)
                self.assertNotIn(b"AttributeError", p.stderr)

    def test_04_normal_stdin_both_commands_exact_public_output(self):
        from factory_runtime.pholus_spec import evaluate_test_intent

        p = copy.deepcopy(FIXTURES["base"])
        compile_expected = pure(p)
        intent = OBSERVATIONS["intent"]
        observed = OBSERVATIONS["cases"]["satisfied"]["observed"]
        evaluate_input = {"intent": intent, "observed": observed}
        evaluate_expected = evaluate_test_intent(intent, observed)
        self.assertEqual(
            compile_expected["scoped_report"]["disposition"], "supported-candidate"
        )
        self.assertEqual(evaluate_expected["disposition"], "satisfied")
        for operation, raw, expected in (
            ("compile", p, compile_expected),
            ("evaluate", evaluate_input, evaluate_expected),
        ):
            with self.subTest(operation=operation):
                reply = self.run_cli(operation, encoded(raw))
                self.assertEqual(reply.returncode, 0)
                self.assertEqual(reply.stdout, encoded(expected))
                self.assertEqual(reply.stderr, b"")


if __name__ == "__main__":
    unittest.main()
