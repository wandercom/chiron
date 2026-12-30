"""Exercise the report's wire limit with synthetic keeper records."""

import hashlib
import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

with patch.dict("sys.modules", factory_core=SimpleNamespace(__version__="1")):
    from harness import run_report


class ReportSize(unittest.TestCase):
    def report(self, source):
        keeper = run_report.KEEPER
        records = {
            "harness.json": json.dumps({
                "schema_version": "factory-harness/3", "run_id": "harness",
                "repository": f"/sample/{keeper.REPOS}/work",
            }),
            f"{keeper.CLONES}/work.json": json.dumps({"source": source}, ensure_ascii=False),
        }
        with (
            patch.object(Path, "iterdir", return_value=[Path("harness")]),
            patch.object(run_report, "_names", return_value=[]),
            patch.object(run_report, "_contents", side_effect=lambda root, name: records.get(name)),
            patch.object(run_report, "__version__", "1"),
        ):
            now = datetime(2030, 1, 1, microsecond=1, tzinfo=UTC)
            message = run_report.message(["/sample/runs"], lambda: now)
        line = (json.dumps(message) + "\n").encode()
        self.assertLessEqual(len(line), 16 * 1024 * 1024)
        body = json.loads(line)
        identifier = body.pop("id")
        encoded = json.dumps(body, sort_keys=True).encode()
        self.assertEqual(identifier, hashlib.sha256(encoded).hexdigest())
        row, = body["runs"]
        return row

    def test_oversized_repository(self):
        row = self.report("界" * 2_800_000)
        self.assertEqual(row["run"], "harness")
        self.assertEqual(row["why"], "too large")
        self.assertIsNone(row.get("repo"))

    def test_ordinary_repository(self):
        self.assertEqual(self.report("orchard")["repo"], "orchard")

    def test_only_largest_repository_needs_to_go(self):
        rows = [{"run": "first", "repo": "界" * 100}, {"run": "second", "repo": "orchard"}]
        first, second = run_report._fitted(rows, 160)
        self.assertIsNone(first["repo"])
        self.assertEqual(second["repo"], "orchard")
        self.assertLessEqual(len(json.dumps([first, second])), 160)

    def test_keep_warning_after_unfit_run_name(self):
        rows = [{"run": "x" * 200}, {"run": "small"}]
        self.assertEqual(run_report._fitted(rows, 100),
                         [{"run": "small", "seats": None, "why": "too large"}])

    def test_warning_rows_fit_with_all_repository_names(self):
        row = {"run": "harness", "repo": "orchard-app", "seats": [], "why": "missing: TASK.md"}
        rows = [row] * 215_089 + [{**row, "run": "h"}]
        now = datetime(2030, 1, 1, microsecond=1, tzinfo=UTC)
        with patch.object(run_report, "scan", return_value=rows), patch.object(run_report, "__version__", "1"):
            message = run_report.message([], lambda: now)
        self.assertEqual(len(message["runs"]), len(rows))
        self.assertEqual(sum(r["repo"] != "orchard-app" for r in message["runs"]), 0)
        self.assertLessEqual(len((json.dumps(message) + "\n").encode()), 16 * 1024 * 1024)
