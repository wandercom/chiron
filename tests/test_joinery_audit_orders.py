"""Only non-empty string digests identify audit vocabularies."""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from factory_core.audit import AuditError, frequency_table

Row = dict[str, object]


def row(run: str, digest: object, code: str = "uncoded-pass") -> Row:
    return {"run_id": run, "code": code, "count": 1, "vocab_digest": digest}


@pytest.fixture(
    params=[
        [row("rail", None)],
        [row("rail", 7)],
        [row("rail", "")],
        [{"run_id": "rail", "code": "uncoded-pass", "count": 1}],
        [row("first", "None"), row("rail", None)],
        [row("rail", True)],
        [row("rail", ["a"])],
        [row("rail", {"key": "a"})],
    ],
    ids=["null", "number", "empty", "omitted", "late-null", "boolean", "array", "object"],
)
def malformed_rows(request: pytest.FixtureRequest) -> list[Row]:
    return request.param


def test_bad_digest_refuses_whole_table(malformed_rows: list[Row]) -> None:
    with pytest.raises(AuditError, match="malformed row"):
        frequency_table(malformed_rows)


def run_cli(directory: Path, rows: list[Row]) -> subprocess.CompletedProcess[str]:
    source = directory / "rows.json"
    payload = json.dumps(rows).encode()
    source.write_bytes(payload)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "factory_runtime.cli", "audit-table", "--rows", source.name],
        cwd=directory,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert list(directory.iterdir()) == [source]
    assert source.read_bytes() == payload
    return result


def test_cli_refuses_without_partial_table(tmp_path: Path, malformed_rows: list[Row]) -> None:
    result = run_cli(tmp_path, malformed_rows)
    assert result.returncode == 1, result
    assert result.stdout == ""
    assert "audit-table: refusing to count a malformed row" in result.stderr
    assert "Traceback" not in result.stderr
    assert "firings" not in result.stderr
    assert '"table"' not in result.stderr


def test_cli_accepts_literal_digest_strings(tmp_path: Path) -> None:
    result = run_cli(tmp_path, [row("rail", "None"), row("rail", "7")])
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["table"] == [
        {
            "vocab_digest": digest,
            "code": "uncoded-pass",
            "firings": 1,
            "runs_observed": 1,
            "label": "uncoded-pass — 1 firings across 1 runs",
        }
        for digest in ("7", "None")
    ]


@pytest.mark.parametrize("seed", range(10))
def test_order_and_descriptions_preserve_hand_tally(seed: int) -> None:
    rows = [
        row("rail", "b"),
        row("rail", "a"),
        row("rail", "a"),
        row("rail", "a", "verdict-overclaim"),
        row("road", "a"),
    ]
    rows[1]["description"] = ""
    rows[2]["description"] = "x" * 8192
    random.Random(seed).shuffle(rows)
    assert frequency_table(rows) == (
        {
            "vocab_digest": "a",
            "code": "verdict-overclaim",
            "firings": 1,
            "runs_observed": 2,
            "label": "verdict-overclaim — 1 firings across 2 runs",
        },
        {
            "vocab_digest": "a",
            "code": "uncoded-pass",
            "firings": 2,
            "runs_observed": 2,
            "label": "uncoded-pass — 2 firings across 2 runs",
        },
        {
            "vocab_digest": "b",
            "code": "uncoded-pass",
            "firings": 1,
            "runs_observed": 1,
            "label": "uncoded-pass — 1 firings across 1 runs",
        },
    )
