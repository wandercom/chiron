"""Offline receipt integrity across interrupted writes and missing newlines.

Oracle: U-chiron-2163-1 and docs/HARNESS.md, retained Validator delivery status.
Authority: normative.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

PARSE_ERROR = r"(?i)json|line \d+ column \d+|pars(?:e|ing)"
REPO = Path(__file__).resolve().parents[1]


def _cli(root: Path, command: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-B",
            str(REPO / "harness" / "dash_status.py"),
            command,
            "--root",
            str(root),
            *args,
        ],
        env={"PATH": "/usr/bin:/bin", "HOME": str(root), "PYTHONPATH": str(REPO)},
        capture_output=True,
        encoding="utf-8",
        timeout=5,
    )


def _record(root: Path, summary: str) -> subprocess.CompletedProcess[str]:
    return _cli(
        root,
        "record",
        "--seat",
        "validator",
        "--state",
        "progress",
        "--not-delivered",
        "failed",
        "--summary",
        summary,
    )


class TestReceiptOrders(unittest.TestCase):
    def test_interrupted_history(self) -> None:
        # Claim: unreadable history prevents a receipt and survives repeated reads.
        # Falsifier: record appends behind a partial object or silently repairs it.
        for seed in range(10):
            for summary in _summaries(seed):
                with (
                    self.subTest(seed=seed, length=len(summary)),
                    TemporaryDirectory() as d,
                ):
                    root = Path(d)
                    ledger = _ledger_path(root)
                    retained = _interrupted(seed)
                    if seed >= 8:
                        first = _record(root, "prior")
                        self.assertEqual(first.returncode, 0, first.stderr)
                        complete = ledger.read_bytes()
                        # Exercise both a damaged tail and damage before a valid row.
                        if seed == 8:
                            retained = complete + retained
                        else:
                            retained += b"\n" + complete
                    ledger.write_bytes(retained)
                    result = _record(root, summary)
                    self.assertEqual(result.returncode, 64, result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertRegex(result.stderr, PARSE_ERROR)
                    self.assertEqual(ledger.read_bytes(), retained)
                    for _ in range(2):
                        shown = _cli(root, "show")
                        self.assertEqual(shown.returncode, 64, shown.stderr)
                        self.assertRegex(shown.stderr, PARSE_ERROR)
                        self.assertEqual(ledger.read_bytes(), retained)

    def test_complete_unterminated_history(self) -> None:
        # Claim: a missing newline alone allows one readable, degraded receipt.
        # Falsifier: a joined, blank, duplicate or invisible row after success.
        for seed in range(10):
            for summary in _summaries(seed):
                with (
                    self.subTest(seed=seed, length=len(summary)),
                    TemporaryDirectory() as d,
                ):
                    root = Path(d)
                    ledger = _ledger_path(root)
                    first = _record(root, f"prior {seed}")
                    self.assertEqual(first.returncode, 0, first.stderr)
                    retained = ledger.read_bytes().removesuffix(b"\n")
                    self.assertEqual(json.loads(retained), json.loads(first.stdout))
                    ledger.write_bytes(retained)

                    result = _record(root, summary)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    receipt = json.loads(result.stdout)
                    self.assertEqual(receipt["seat"], "validator")
                    self.assertEqual(receipt["state"], "progress")
                    self.assertEqual(receipt["source"], "agent")
                    self.assertIs(receipt["delivered"], False)
                    self.assertEqual(receipt["reason"], "failed")
                    self.assertEqual(receipt["summary"], summary[:280])

                    stored = ledger.read_bytes()
                    prior, appended, end = stored.split(b"\n")
                    self.assertEqual(prior, retained)
                    self.assertEqual(json.loads(appended), receipt)
                    self.assertEqual(end, b"")
                    for _ in range(2):
                        shown = _cli(root, "show")
                        self.assertEqual(shown.returncode, 0, shown.stderr)
                        status = json.loads(shown.stdout)["validator"]
                        self.assertEqual(status["rows"], 2)
                        self.assertEqual(status["last_agent"], receipt)
                        self.assertIs(status["degraded"], True)
                        self.assertEqual(ledger.read_bytes(), stored)


def _ledger_path(root: Path) -> Path:
    (root / "harness.json").write_text('{"run_id":"patch"}', encoding="utf-8")
    directory = root / "dash-status"
    directory.mkdir(mode=0o700)
    return directory / "validator.jsonl"


def _summaries(seed: int) -> tuple[str, str]:
    return "", "".join(random.Random(seed).choices("雪星月海空山", k=380))


def _interrupted(seed: int) -> bytes:
    # Keep the one-byte reproducer and vary where a longer object was cut.
    return b'{"seat":"validator","state":"progress"}'[: 1 + seed * 4]
