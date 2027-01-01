"""S-chiron-490-1 pins inclusive metadata limits and byte-exact CLI output."""

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from unittest import TestCase

SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "archive_payload_report.py"
report = runpy.run_path(str(SCRIPT))["report"]


def entry(identity, size):
    return {"id": identity, "category": "other", "logical_bytes": size, "retention": "unknown"}


class TestArchivePayloadLimits(TestCase):
    def test_report_counts_all_10000_entries(self):
        entries = [entry(i, 3) for i in range(10_000)]
        self.assertEqual(report({"entries": entries})["total"], {
            "entries": 10_000,
            "unknown_size_entries": 0,
            "known_logical_bytes": 30_000,
            "logical_bytes": 30_000,
        })

    def test_report_rejects_10001_entries(self):
        entries = [entry(i, 3) for i in range(10_001)]
        with self.assertRaises(ValueError):
            report({"entries": entries})

    def test_report_preserves_maximum_logical_bytes_exactly(self):
        maximum = 2**63 - 1
        total = report({"entries": [entry(0, maximum)]})["total"]
        self.assertEqual(total["logical_bytes"], maximum)
        self.assertEqual(total["known_logical_bytes"], maximum)

    def test_report_rejects_one_byte_above_maximum(self):
        metadata = {"entries": [entry(0, 2**63)]}
        with self.assertRaises(ValueError):
            report(metadata)


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        input=b'{"entries":[]}',
        env={"PATH": os.defpath},
        capture_output=True,
        timeout=10,
    )


def test_cli_unexpected_argument_exits_64_silently():
    result = run_cli("unexpected")
    assert result.returncode == 64
    assert result.stdout == b""
    assert result.stderr == b""


def test_cli_empty_entries_emit_one_sorted_json_record_with_final_newline():
    expected = json.dumps(report({"entries": []}), sort_keys=True).encode("utf-8")
    result = run_cli()
    assert result.returncode == 0
    assert result.stderr == b""
    assert result.stdout == expected + b"\n"
