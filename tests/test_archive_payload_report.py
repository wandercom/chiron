"""Fabricated metadata-only checks for archive payload accounting."""

import json
import subprocess
import sys
from pathlib import Path

from harness.archive_payload_report import MAX_INPUT, report


def entry(identity, category, size, retention="unknown"):
    return {"id": identity, "category": category, "logical_bytes": size,
            "retention": retention}


def test_large_fixture_accounts_for_every_declared_byte():
    entries = [entry(i, "repository-metadata", 3_200_000_000, "review-needed")
               for i in range(10)]
    entries.extend([
        entry(10, "versioned-source", 20_000_000_000, "review-needed"),
        entry(11, "generated-artifact", 5_000_000_000, "unknown"),
        entry(12, "test-log", 1_000_000_000, "retain"),
        entry(13, "other-evidence", 1_000_000_000, "retain"),
    ])
    actual = report({"entries": entries})
    assert actual["total"]["logical_bytes"] == 59_000_000_000
    assert actual["by_category"]["repository-metadata"]["logical_bytes"] == 32_000_000_000
    assert actual["by_declared_retention"]["review-needed"]["logical_bytes"] == 52_000_000_000
    assert actual["by_category_and_declared_retention"]["test-log"]["retain"]["logical_bytes"] == (
        1_000_000_000
    )
    assert sum(v["logical_bytes"] for v in actual["by_category"].values()) == 59_000_000_000
    assert sum(v["logical_bytes"] for v in actual["by_declared_retention"].values()) == (
        59_000_000_000
    )
    assert all(actual[key] is None for key in
               ("archive_bytes", "actual_disk_bytes", "reclaimable_bytes"))


def test_unknown_sizes_not_zero_and_equal_sizes_not_deduplicated():
    actual = report({"entries": [
        entry(1, "repository-metadata", 12),
        entry(2, "repository-metadata", 12),
        entry(3, "other-evidence", None, "retain"),
        entry(4, "generated-artifact", 0),
    ]})
    assert actual["total"] == {
        "entries": 4, "unknown_size_entries": 1, "known_logical_bytes": 24,
        "logical_bytes": None,
    }
    assert actual["by_category"]["repository-metadata"]["logical_bytes"] == 24
    assert actual["by_category"]["other-evidence"]["logical_bytes"] is None
    assert actual["by_category"]["generated-artifact"]["logical_bytes"] == 0
    assert actual["by_declared_retention"]["retain"]["logical_bytes"] is None
    assert report({"entries": []})["total"]["logical_bytes"] == 0


def test_cli_closed_shape_and_refusal_without_echo():
    input_row = entry(1, "other", 7)
    path = Path(__file__).parents[1] / "harness" / "archive_payload_report.py"
    good = subprocess.run([sys.executable, str(path)], input=json.dumps({"entries": [input_row]}),
                          encoding="utf-8", env={"PYTHONIOENCODING": "utf-8"},
                          capture_output=True, check=True)
    assert json.loads(good.stdout) == report({"entries": [input_row]})
    cases = [
        {"entries": [input_row, input_row]},
        {"entries": [{**input_row, "logical_bytes": True}]},
        {"entries": [{**input_row, "logical_bytes": -1}]},
        {"entries": [{**input_row, "logical_bytes": 2**63}]},
        {"entries": [{**input_row, "id": True}]},
        {"entries": [{**input_row, "category": "synthetic-marker"}]},
        {"entries": [{**input_row, "retention": "exclude"}]},
        {"entries": [{**input_row, "path": "synthetic-marker"}]},
        {"entries": [{**input_row, "retention": {"secret": "synthetic-marker"}}]},
        {"entries": "synthetic-marker"},
    ]
    for raw in cases:
        proc = subprocess.run([sys.executable, str(path)], input=json.dumps(raw),
                              encoding="utf-8", env={"PYTHONIOENCODING": "utf-8"},
                              capture_output=True)
        assert proc.returncode == 65
        assert not proc.stdout
        assert proc.stderr == "factory archive payload: metadata unavailable\n"
    assert MAX_INPUT == 256 * 1024
    sample = json.dumps({"entries": [input_row]})
    assert len(sample.encode("utf-8")) < MAX_INPUT
    padded = sample.ljust(MAX_INPUT)
    at_limit = subprocess.run(
        [sys.executable, str(path)], input=padded, encoding="utf-8",
        env={"PYTHONIOENCODING": "utf-8"}, capture_output=True, check=True,
    )
    assert json.loads(at_limit.stdout) == report({"entries": [input_row]})
    oversized = subprocess.run(
        [sys.executable, str(path)], input=padded + " ", encoding="utf-8",
        env={"PYTHONIOENCODING": "utf-8"}, capture_output=True,
    )
    assert oversized.returncode == 65
    assert not oversized.stdout
    assert oversized.stderr == "factory archive payload: metadata unavailable\n"



def test_cli_refuses_duplicate_json_object_keys_at_all_levels():
    path = Path(__file__).parents[1] / "harness" / "archive_payload_report.py"
    cases = [
        '{"entries":[],"entries":[]}',
        '{"entries":[{"id":1,"id":1,"category":"other","logical_bytes":7,'
        '"retention":"unknown"}]}',
        '{"entries":[{"id":1,"category":"other","logical_bytes":700,'
        '"logical_bytes":7,"retention":"retain"}]}',
        '{"entries":[{"id":1,"category":"other","logical_bytes":7,'
        '"retention":"retain","retention":"review-needed"}]}',
    ]
    for raw in cases:
        proc = subprocess.run([sys.executable, str(path)], input=raw,
                              encoding="utf-8", env={"PYTHONIOENCODING": "utf-8"},
                              capture_output=True)
        assert proc.returncode == 65
        assert not proc.stdout
        assert proc.stderr == "factory archive payload: metadata unavailable\n"
