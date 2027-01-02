"""Independent P0 public CLI contract; synthetic JSON, no real config or provider."""

import copy
import hashlib
import json
import os
import pty
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
SOURCE = next(p for p in HERE.parents if (p / "factory_runtime").is_dir())
FIXTURES = json.loads(HERE.with_name("fixtures.json").read_text())
OBSERVATIONS = json.loads(HERE.with_name("cli-observations.json").read_text())
MAX = 262144
ERROR = b'{"error":"invalid-pholus-fixture"}\n'
MARKER = "PHOLUS_SYNTHETIC_INPUT_MUST_NOT_LEAK"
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
    ).encode("utf-8")


class PholusCLIIndependent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pholus-cli-test-")
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / "home"
        self.cwd = self.root / "cwd"
        self.bin = self.root / "bin"
        for path in (self.home, self.cwd, self.bin):
            path.mkdir()
        self.marker = self.root / "provider-called"
        for name in (
            "factory",
            "agy",
            "claude",
            "codex",
            "cursor-agent",
            "ollama",
            "curl",
        ):
            script = self.bin / name
            script.write_text(f"#!/bin/sh\ntouch '{self.marker}'\nexit 97\n")
            script.chmod(0o700)
        (self.home / "unrequested.json").write_text(MARKER)
        (self.cwd / "pholus-input.json").write_bytes(encoded(FIXTURES["base"]))
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "PYTHONPATH": str(SOURCE),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUTF8": "1",
            "FACTORY_CONFIG": str(self.home / "unrequested.json"),
        }
        self.file = self.root / (MARKER + ".json")

    def tearDown(self):
        self.tmp.cleanup()

    def snapshot(self):
        result = {}
        for p in sorted(self.root.rglob("*")):
            s = p.lstat()
            value = None
            if stat.S_ISREG(s.st_mode):
                value = hashlib.sha256(p.read_bytes()).hexdigest()
            elif stat.S_ISLNK(s.st_mode):
                value = os.readlink(p)
            result[str(p.relative_to(self.root))] = (
                s.st_mode,
                s.st_ino,
                s.st_size,
                value,
            )
        return result

    def command(self, *args):
        return [sys.executable, "-B", "-m", "factory_runtime.cli", "pholus-spec", *args]

    def invoke(self, *args, data=b"", tty=None):
        before = self.snapshot()
        if tty is None:
            p = subprocess.run(
                self.command(*args),
                input=data,
                env=self.env,
                cwd=self.cwd,
                capture_output=True,
                timeout=10,
                check=False,
            )
        else:
            p = subprocess.run(
                self.command(*args),
                stdin=tty,
                env=self.env,
                cwd=self.cwd,
                capture_output=True,
                timeout=10,
                check=False,
            )
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.marker.exists())
        self.assertNotIn(b"Traceback", p.stdout + p.stderr)
        return p

    def run_transport(self, operation, raw, transport):
        if transport == "file":
            self.file.write_bytes(raw)
            return self.invoke(
                operation, "--fixture", str(self.file), data=b"ignored stdin"
            )
        return self.invoke(operation, "--stdin", data=raw)

    def fixed_error(self, p):
        self.assertEqual(p.returncode, 2, (p.stdout, p.stderr))
        self.assertEqual(p.stdout, b"")
        self.assertEqual(p.stderr, ERROR)
        self.assertNotIn(MARKER.encode(), p.stderr)

    def result(self, p, expected, status=0):
        self.assertEqual(p.returncode, status, (p.stdout, p.stderr))
        self.assertEqual(p.stderr, b"")
        self.assertEqual(p.stdout, encoded(expected))
        return json.loads(p.stdout)

    def compile_both(self, packet, expected_disposition, status=0):
        from factory_runtime.pholus_spec import compile_spec

        expected = compile_spec(copy.deepcopy(packet))
        self.assertEqual(expected["scoped_report"]["disposition"], expected_disposition)
        self.assertEqual(expected["effects"], EFFECTS)
        for transport in ("file", "stdin"):
            with self.subTest(transport=transport, disposition=expected_disposition):
                self.result(
                    self.run_transport("compile", encoded(packet), transport),
                    expected,
                    status,
                )
        return expected

    def test_01_compile_pure_parity_held_unknown_conflict_hypothesis(self):
        for name, disposition in (
            ("base", "supported-candidate"),
            ("contradiction", "held-conflict"),
            ("wrong_owner", "held-unknown"),
            ("observations_only", "hypothesis-only"),
        ):
            with self.subTest(name=name):
                r = self.compile_both(FIXTURES[name], disposition)["scoped_report"]
                if name == "base":
                    self.assertEqual(
                        [(c["term"], c["value"]) for c in r["clauses"]],
                        [
                            ("date-kind", "civil-date"),
                            ("comparison-basis", "stay-local-civil-date"),
                        ],
                    )
                    self.assertEqual(r["test_intents"], [OBSERVATIONS["intent"]])
                    self.assertIsNotNone(r["candidate"])
                else:
                    self.assertIsNone(r["candidate"])
                    self.assertEqual(r["test_intents"], [])

    def test_02_unrelated_and_permutation_preserve_exact_identity(self):
        base = self.compile_both(FIXTURES["base"], "supported-candidate")
        other = self.compile_both(FIXTURES["unrelated"], "supported-candidate")
        self.assertEqual(base["scoped_report"], other["scoped_report"])
        self.assertNotEqual(base["excluded"], other["excluded"])
        duplicate = self.compile_both(
            FIXTURES["reordered_duplicate"], "supported-candidate"
        )
        self.assertEqual(base, duplicate)

    def test_02b_unicode_canonical_output_without_ascii_escaping(self):
        packet = copy.deepcopy(FIXTURES["unrelated"])
        item = next(e for e in packet["evidence"] if e["ref"] == "U@1#1")
        item["source"] = "É"
        item["ref"] = "É@1#1"
        auth = next(a for a in packet["authorities"] if a["id"] == "AU")
        auth["applies_to"] = ["É@1#1"]
        out = self.compile_both(packet, "supported-candidate")
        self.assertIn({"ref": "É@1#1", "reason": "scope-mismatch"}, out["excluded"])
        self.assertIn("É".encode(), encoded(out))

    def test_03_domain_invalid_input_is_exact_public_stdout_exit_two(self):
        self.compile_both({}, "invalid-input", 2)
        self.compile_both(FIXTURES["divergent_immutable"], "invalid-input", 2)

    def test_04_evaluate_both_transports_literal_dispositions(self):
        from factory_runtime.pholus_spec import evaluate_test_intent

        intent = OBSERVATIONS["intent"]
        for name, case in OBSERVATIONS["cases"].items():
            with self.subTest(name=name):
                observed = case["observed"]
                expected = evaluate_test_intent(
                    copy.deepcopy(intent), copy.deepcopy(observed)
                )
                self.assertEqual(expected["disposition"], case["disposition"])
                for field in ("violations", "unknown"):
                    if field in case:
                        self.assertEqual(expected[field], case[field])
                packet = {"intent": intent, "observed": observed}
                status = 2 if case["disposition"] == "invalid-input" else 0
                for transport in ("file", "stdin"):
                    with self.subTest(transport=transport):
                        self.result(
                            self.run_transport("evaluate", encoded(packet), transport),
                            expected,
                            status,
                        )

    def test_05_invalid_domain_values_versus_malformed_envelope(self):
        from factory_runtime.pholus_spec import evaluate_test_intent

        for packet in ({"intent": {}, "observed": {}}, {"intent": 1, "observed": []}):
            expected = evaluate_test_intent(packet["intent"], packet["observed"])
            self.assertEqual(expected["disposition"], "invalid-input")
            for transport in ("file", "stdin"):
                with self.subTest(packet=packet, transport=transport):
                    self.result(
                        self.run_transport("evaluate", encoded(packet), transport),
                        expected,
                        2,
                    )
        for packet in (
            {},
            {"intent": {}},
            {"intent": {}, "observed": {}, "extra": MARKER},
        ):
            for transport in ("file", "stdin"):
                with self.subTest(packet=packet, transport=transport):
                    self.fixed_error(
                        self.run_transport("evaluate", encoded(packet), transport)
                    )

    def test_05b_independently_observed_deep_parser_boundary(self):
        from factory_runtime.pholus_spec import compile_spec

        # Previously the 5000-level case was presumed to overflow the parser.
        # CPython 3.12 on the test host really admits it; retain it as an
        # explicit domain-invalid control when the independent stdlib parser
        # and encoder admit it, not as a false transport-admission failure.
        raw = b'{"x":' + b"[" * 5000 + b"0" + b"]" * 5000 + b"}"
        try:
            packet = json.loads(raw)
            encoded(packet)
        except RecursionError:
            for transport in ("file", "stdin"):
                self.fixed_error(self.run_transport("compile", raw, transport))
        else:
            expected = compile_spec(packet)
            self.assertEqual(expected["scoped_report"]["disposition"], "invalid-input")
            for transport in ("file", "stdin"):
                self.result(self.run_transport("compile", raw, transport), expected, 2)

    def test_06_strict_json_and_utf8_both_transports(self):
        malformed = {
            "empty": b"",
            "duplicate-top": b'{"schema":"x","schema":"y"}',
            "duplicate-deep": b'{"nested":{"a":1,"a":2}}',
            "duplicate-escaped": b'{"nested":{"a":1,"\\u0061":2}}',
            "nan": b'{"x":NaN}',
            "infinity": b'{"x":Infinity}',
            "negative-infinity": b'{"x":-Infinity}',
            "float-overflow": b'{"x":1e400}',
            "invalid-utf8": b'{"x":"\xff"}',
            "lone-surrogate": b'{"x":"\\ud800"}',
            "deep-recursion": b'{"x":' + b"[" * 50000 + b"0" + b"]" * 50000 + b"}",
            "trailing-json": b'{"x":1} {"y":2}',
            "truncated": b'{"x":',
            "redacted-malformed": ('{"x":"' + MARKER + '"').encode(),
            "non-object-array": b"[]",
            "non-object-null": b"null",
            "non-object-number": b"42",
        }
        for name, raw in malformed.items():
            for transport in ("file", "stdin"):
                with self.subTest(name=name, transport=transport):
                    self.fixed_error(self.run_transport("compile", raw, transport))

    def test_07_exact_size_boundary_no_truncation(self):
        from factory_runtime.pholus_spec import compile_spec

        raw = encoded(FIXTURES["base"])
        bounded = raw + b" " * (MAX - len(raw))
        self.assertEqual(len(bounded), MAX)
        expected = compile_spec(FIXTURES["base"])
        for transport in ("file", "stdin"):
            with self.subTest(transport=transport):
                self.result(self.run_transport("compile", bounded, transport), expected)
                self.fixed_error(
                    self.run_transport("compile", bounded + b" ", transport)
                )

    def test_08_file_custody_regular_missing_symlink_fifo_directory(self):
        self.file.write_bytes(encoded(FIXTURES["base"]))
        symlink = self.root / "link.json"
        symlink.symlink_to(self.file)
        fifo = self.root / "fifo.json"
        os.mkfifo(fifo)
        for path in (self.root / "absent.json", symlink, fifo, self.home):
            with self.subTest(kind=path.name):
                self.fixed_error(self.invoke("compile", "--fixture", str(path)))

    def test_09_exact_selector_and_command_syntax_no_implicit_read(self):
        fifo = self.root / "no-read-fifo"
        os.mkfifo(fifo)
        raw = encoded(FIXTURES["base"])
        bad = (
            (),
            ("compile",),
            ("evaluate",),
            ("missing", "--stdin"),
            ("comp", "--stdin"),
            ("compile", "--std"),
            ("compile", "--fixture"),
            ("compile", "--stdin", "--stdin"),
            ("compile", "--fixture", str(fifo), "--fixture", str(fifo)),
            ("compile", "--stdin", "--fixture", str(fifo)),
            ("compile", "--fixture", str(fifo), "--stdin"),
            ("compile", "--fixture", str(fifo), "--unexpected"),
            ("evaluate", "--stdin", "extra"),
        )
        for args in bad:
            with self.subTest(args=args):
                p = self.invoke(*args, data=raw)
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(p.stdout, b"")
                self.assertNotIn(MARKER.encode(), p.stderr)
                self.assertNotEqual(p.stderr, ERROR)  # syntax, not packet admission

    def test_10_help_and_tty_refusal_never_prompt(self):
        fifo = self.root / "help-no-read"
        os.mkfifo(fifo)
        for args in (
            ("--help",),
            ("compile", "--help"),
            ("evaluate", "--help"),
            ("compile", "--fixture", str(fifo), "--help"),
        ):
            with self.subTest(args=args):
                p = self.invoke(*args, data=b"not-json")
                self.assertEqual(p.returncode, 0)
                self.assertIn(b"usage:", p.stdout.lower())
                self.assertEqual(p.stderr, b"")
        master, slave = pty.openpty()
        try:
            self.fixed_error(self.invoke("compile", "--stdin", tty=slave))
        finally:
            os.close(master)
            os.close(slave)


if __name__ == "__main__":
    unittest.main()
