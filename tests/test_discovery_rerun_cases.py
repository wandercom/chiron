"""F-chiron-209-1. An unreadable inventory supersedes only the matching discovery receipt."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DISCOVERY = Path(__file__).resolve().parents[1] / "harness" / "discovery_check.py"
MODULE = "tests/test_sum.py"
INVENTORY = json.dumps({
    "schema_version": "factory-test-inventory/1",
    "tests": [{"module": MODULE, "name": "test_sum"}],
}).encode()


class DiscoveryRerunTests(unittest.TestCase):
    def test_invalid_stdout_revokes_receipt(self) -> None:
        """A decoding crash must not leave the old success usable."""
        self.check_rerun(b"\xff", b"")

    def test_invalid_stderr_revokes_receipt(self) -> None:
        """Valid JSON on stdout must not hide unreadable stderr."""
        self.check_rerun(INVENTORY, b"\xff")

    def test_multibyte_inventory_under_c_locale(self) -> None:
        """Locale-dependent decoding would reject valid UTF-8 on either stream."""
        self.env.update(LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
        inventory = INVENTORY.replace(b'"test_sum"', '"test_sum[π]"'.encode())
        self.accept_inventory(self.sha, "tester", inventory, "collected ✓".encode())
        self.require_status(self.sha, 0)

    def check_rerun(self, stdout: bytes, stderr: bytes) -> None:
        self.freeze("tester-r2")
        other = self.sha
        neighbors = [self.accept_inventory(other, slot) for slot in ("tester", "tester-r2")]
        self.require_status(other, 0)

        (self.tree / "revision.txt").write_text("second\n", encoding="utf-8")
        self.git("add", "revision.txt")
        candidate = self.commit_candidate()
        neighbors.append(self.accept_inventory(candidate, "tester-r2"))
        receipt = self.accept_inventory(candidate, "tester")
        self.require_status(candidate, 0)
        originals = {path: path.read_bytes() for path in neighbors}

        failed = self.discover(candidate, "tester", stdout, stderr)
        self.assertEqual(failed.returncode, 70, failed.stderr)
        self.assertRegex(failed.stderr, rb"(?i)\butf[-_ ]?8\b")
        self.assertFalse(receipt.exists())
        self.require_status(candidate, 70)
        self.check_neighbors(other, originals)

        self.accept_inventory(candidate, "tester")
        self.require_status(candidate, 0)
        self.check_neighbors(other, originals)

    def check_neighbors(self, other: str, originals: dict[Path, bytes]) -> None:
        for path, original in originals.items():
            self.assertEqual(path.read_bytes(), original, path)
        self.require_status(other, 0)

    def accept_inventory(self, sha: str, slot: str, stdout: bytes = INVENTORY,
                         stderr: bytes = b"") -> Path:
        result = self.discover(sha, slot, stdout, stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        printed = json.loads(result.stdout)
        self.assertEqual(printed["modules"], [MODULE])
        receipt = self.root / "discovery" / f"{slot}-{sha}.json"
        self.assertEqual(json.loads(receipt.read_bytes()), printed)
        return receipt

    def require_status(self, sha: str, expected: int) -> None:
        result = self.cli("require", *self.common, "--candidate-sha", sha)
        self.assertEqual(result.returncode, expected, result.stderr)

    def discover(self, sha: str, slot: str, stdout: bytes,
                 stderr: bytes) -> subprocess.CompletedProcess[bytes]:
        # A real zero-exit command emits exact bytes without editing the committed tree.
        runner = f"import os; os.write(1, {stdout!r}); os.write(2, {stderr!r})"
        return self.cli(*self.common, "--candidate-sha", sha, "--slot", slot,
                        "--tree", str(self.tree), "--pattern", "tests/test_*.py",
                        "--", sys.executable, "-B", "-c", runner)

    def cli(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-B", str(DISCOVERY), *args], cwd=DISCOVERY.parents[1],
            env={**self.env, "PYTHONPATH": str(DISCOVERY.parents[1])},
            capture_output=True, timeout=30,
        )

    def setUp(self) -> None:
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        home = Path(workspace.name).resolve()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home), "PYTHONUTF8": "1"}
        self.tree = home / "candidate"
        module = self.tree / MODULE
        module.parent.mkdir(parents=True)
        module.write_text("def test_sum():\n    assert 1 + 2 == 3\n", encoding="utf-8")
        self.git("init", "--quiet")
        self.git("add", MODULE)
        self.sha = self.commit_candidate()

        self.root = home / "run"
        self.freeze("tester")
        strategy = self.root / "artifacts" / "testing-strategy.md"
        strategy.parent.mkdir()
        strategy.write_text("test-modules: tests/test_*.py\n", encoding="utf-8")
        self.common = ["--root", str(self.root), "--strategy", str(strategy)]

    def freeze(self, slot: str) -> None:
        files = self.root / slot / "files"
        module = files / MODULE
        module.parent.mkdir(parents=True)
        module.write_bytes((self.tree / MODULE).read_bytes())
        journal = self.root / "tmux-lanes" / f"{slot}-launch.jsonl"
        journal.parent.mkdir(exist_ok=True)
        freeze = {"schema_version": "factory-tmux-lane-freeze/1",
                  "export": {"files_directory": str(files)}}
        journal.write_text(json.dumps(freeze) + "\n", encoding="utf-8")

    def commit_candidate(self) -> str:
        self.git("-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
                 "commit", "--quiet", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.tree, env=self.env, check=True,
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
