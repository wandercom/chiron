"""Regression tests for S-chiron-184-1.

Each test must fail if the CLI accepts the named invalid input, reports the
wrong cause on stderr, or rejects the same evidence before the change.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).resolve().parents[1] / "scripts" / "check_acceptance.py"


class TestAcceptanceInputs(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        home = Path(scratch.name)
        self.repo = home / "repo"
        self.repo.mkdir()
        # Keep Git's signing, hooks and checkout settings independent of the host.
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        harness = self.repo / "harness"
        harness.mkdir()
        for filename, kind in (
            ("refusal_event_kinds.json", "refusal-sample"),
            ("terminal_no_kinds.json", "sample"),
        ):
            registry = {"kinds": {kind: {"class": "signal", "description": "sample"}}}
            (harness / filename).write_text(json.dumps(registry), encoding="utf-8")

        retained = self.repo / "retained.txt"
        retained.write_text("keep\ndrop\n", encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("add", ".")
        self.git("commit", "-qm", "boundary")
        self.git("tag", "-a", "pre", "-m", "boundary")
        self.classifications: dict[str, object] = {"refusal-sample": True, "sample": True}
        self.metric = {
            "metric": "count", "run": "trial", "value": 1,
            "artifact": "UNDERIVED", "justification": "No trace was retained",
        }
        self.baseline = {
            "pre_tag": "pre",
            "pre_tag_commit": self.git("rev-parse", "HEAD"),
            "no_relevant_kinds": self.classifications,
            "excluded_event_kinds": ["blocking_written"],
            "baseline_rows": [self.metric],
        }
        retained.write_text("keep\n", encoding="utf-8")
        (self.repo / "added.txt").write_text("new\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "land changes")
        self.row = {
            "phase": "x", "axis": "1", "kind": "add", "status": "landed",
            "subject": {"path": "added.txt"}, "note": "sample change",
        }

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=True,
            capture_output=True, encoding="utf-8",
        ).stdout.strip()

    def remove_from_head(self, path: str) -> None:
        """Keep the landed tree and the working copy consistent."""
        self.git("rm", "-q", "--", path)
        self.git("commit", "-qm", f"remove {path}")

    def check(self) -> subprocess.CompletedProcess[str]:
        baseline = self.repo / "baseline.json"
        ledger = self.repo / "ledger.jsonl"
        baseline.write_text(json.dumps(self.baseline), encoding="utf-8")
        ledger.write_text(json.dumps(self.row) + "\n", encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(CHECKER), "--repo", str(self.repo),
             "--baseline", str(baseline), "--ledger", str(ledger)],
            cwd=self.repo, env={**self.env, "PYTHONIOENCODING": "utf-8"},
            capture_output=True, encoding="utf-8",
        )

    def assert_valid(self) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_refused(self, diagnostic: str, status: int = 1) -> None:
        result = self.check()
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertIn(diagnostic, result.stderr)

    def test_unregistered_classification(self) -> None:
        self.assert_valid()
        self.classifications["unknown-signal"] = True
        self.assert_refused("kinds classified but not registered anywhere: ['unknown-signal']")

    def test_integer_classification(self) -> None:
        self.assert_valid()
        self.classifications["refusal-sample"] = 1
        self.assert_refused("no_relevant_kinds['refusal-sample'] is not a boolean")

    def test_whitespace_underived_justification(self) -> None:
        self.assert_valid()
        self.metric["justification"] = " \t\n "
        self.assert_refused("UNDERIVED without justification")

    def test_unknown_kind(self) -> None:
        self.assert_valid()
        self.row["kind"] = "invented"
        self.assert_refused("unknown kind 'invented'")

    def test_unknown_status(self) -> None:
        self.assert_valid()
        self.row["status"] = "invented"
        self.assert_refused("unknown status 'invented'")

    def test_missing_partial_delete_path(self) -> None:
        self.row.update(kind="partial delete", subject={"path": "retained.txt"})
        self.assert_valid()
        self.remove_from_head("retained.txt")
        self.assert_refused("retained.txt does not exist — partial delete")

    def test_missing_add_path(self) -> None:
        self.assert_valid()
        self.remove_from_head("added.txt")
        self.assert_refused("added.txt absent at HEAD")

    def assert_empty_override_refused(self, name: str) -> None:
        self.assert_valid()
        self.env[name] = ""
        self.assert_refused(f"ambient override present ({name})", 2)

    def test_empty_removal_ledger(self) -> None:
        self.assert_empty_override_refused("REMOVAL_LEDGER")

    def test_empty_acceptance_baseline(self) -> None:
        self.assert_empty_override_refused("ACCEPTANCE_BASELINE")

    def test_empty_acceptance_pre_tag(self) -> None:
        self.assert_empty_override_refused("ACCEPTANCE_PRE_TAG")
