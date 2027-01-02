"""Advisory suite context is retained, never treated as test execution."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/risk_test_plan_consistency_known.json"


def fixture():
    report = json.loads(FIXTURE.read_text(encoding="utf-8"))
    report["suite_context"] = {
        "basis": "caller-supplied-suite-context",
        "case_credit": 0,
        "verified": False,
        "subject_tree": "a" * 40,
        "receipts": [
            {"id": "fixture-integration", "suite_id": "fixture-integration",
             "tree": "b" * 40, "tree_match": False,
             "window": {"start": "2025-12-30T00:00:00Z",
                        "end": "2025-12-30T00:03:00Z"},
             "result": "unknown", "source": "fixture-ci", "evidence_ref": None},
            {"id": "fixture-unit", "suite_id": "fixture-unit",
             "tree": "a" * 40, "tree_match": True,
             "window": {"start": "2025-12-31T00:00:00Z",
                        "end": "2025-12-31T00:02:00Z"},
             "result": "pass", "source": "fixture-ci",
             "evidence_ref": "fixture-unit-run"},
        ],
    }
    return report


def cli(report):
    with tempfile.TemporaryDirectory() as home:
        return subprocess.run(
            [sys.executable, "-m", "harness.risk_test_plan"],
            cwd=ROOT, input=json.dumps(report), text=True, encoding="utf-8",
            capture_output=True, check=False, timeout=10,
            env={"HOME": home, "PATH": "/usr/bin:/bin",
                 "PYTHONDONTWRITEBYTECODE": "1"},
        )


class SuiteContextTests(unittest.TestCase):
    def test_valid_context_preserved_without_credit_or_priority_changes(self):
        report = fixture()
        legacy = copy.deepcopy(report)
        legacy.pop("suite_context")
        old = cli(legacy)
        supplied = cli(report)
        self.assertEqual(old.returncode, 0, old.stderr)
        self.assertEqual(supplied.returncode, 0, supplied.stderr)
        output = json.loads(supplied.stdout)
        self.assertEqual(output.pop("suite_context"), report["suite_context"])
        self.assertEqual(output, json.loads(old.stdout))
        self.assertEqual((output["authority"], output["effects"]), ("none", 0))
        self.assertNotIn("suite_context", json.loads(old.stdout))

    def test_malformed_context_refused_without_plan(self):
        mutations = {
            "missing-subject": lambda c: c.pop("subject_tree"),
            "missing-receipts": lambda c: c.pop("receipts"),
            "empty-receipts": lambda c: c.update(receipts=[]),
            "verified": lambda c: c.update(verified=True),
            "credit": lambda c: c.update(case_credit=1),
            "boolean-credit": lambda c: c.update(case_credit=False),
            "mismatch": lambda c: c["receipts"][0].update(tree_match=True),
            "nonboolean-match": lambda c: c["receipts"][0].update(tree_match=0),
            "bad-tree": lambda c: c["receipts"][0].update(tree="not-digest"),
            "duplicate-id": lambda c: c["receipts"].append(copy.deepcopy(c["receipts"][0])),
            "bad-result": lambda c: c["receipts"][0].update(result="running"),
            "pass-no-evidence": lambda c: c["receipts"][0].update(result="pass"),
            "fail-no-evidence": lambda c: c["receipts"][0].update(result="fail"),
            "bad-window": lambda c: c["receipts"][0].update(window={
                "start": "2026-01-01T00:00:01Z", "end": "2026-01-01T00:00:00Z"}),
            "extra-context": lambda c: c.update(extra=1),
            "extra-receipt": lambda c: c["receipts"][0].update(extra=1),
            "bad-basis": lambda c: c.update(basis="verified"),
            "bad-subject": lambda c: c.update(subject_tree="A" * 40),
            "malformed-id": lambda c: c["receipts"][0].update(id=""),
            "missing-evidence": lambda c: c["receipts"][0].pop("evidence_ref"),
            "over-bound": lambda c: c.update(receipts=[
                dict(c["receipts"][0], id=f"fixture-{i}") for i in range(33)]),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                report = fixture()
                mutate(report["suite_context"])
                process = cli(report)
                self.assertEqual(process.returncode, 65)
                self.assertEqual(process.stdout, "")
        report = fixture()
        report["suite_context"] = None
        process = cli(report)
        self.assertEqual(process.returncode, 65)
        self.assertEqual(process.stdout, "")


if __name__ == "__main__":
    unittest.main()
