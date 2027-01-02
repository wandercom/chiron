"""U-chiron-1320-1: only real string identities contribute to audit frequencies."""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from factory_core.audit import AuditError, frequency_table

PRIMARY = "1" * 64
SECONDARY = "2" * 64
MASS = "uncovered-mass-shipped"
VERDICT = "verdict-overclaim"
Row = dict[str, object]


def row(run_id: object, code: str = MASS, digest: str = PRIMARY) -> Row:
    return {"run_id": run_id, "code": code, "count": 1, "vocab_digest": digest}


@pytest.mark.parametrize("identity", [None, "", " ", "\t\n", 0, 7, 1.5, False, True, [], {}, ["x"]])
def test_invalid_identity_cannot_be_counted_or_skipped(identity: object) -> None:
    with pytest.raises(AuditError, match="malformed row"):
        frequency_table([row(identity)])


def test_missing_identity_cannot_default_to_a_run() -> None:
    incomplete = row("x")
    del incomplete["run_id"]
    with pytest.raises(AuditError, match="malformed row"):
        frequency_table([row("valid"), incomplete])


def run_cli(directory: Path, rows: list[Row]) -> subprocess.CompletedProcess[str]:
    source = directory / "maps.json"
    payload = json.dumps(rows)
    source.write_text(payload, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-B", "-m", "factory_runtime.cli", "audit-table", "--rows", source.name],
        cwd=directory,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert list(directory.iterdir()) == [source]
    assert source.read_text(encoding="utf-8") == payload
    return result


@pytest.mark.parametrize(
    "rows",
    [
        [row(None)],
        [row("prior"), row("")],
        [row("None"), row("prior", VERDICT, SECONDARY), row(None)],
        [row("prior"), row(" \t"), row("later")],
        [row("7"), row(7)],
    ],
    ids=["null-alone", "empty", "null-after-valid", "blank-between-valid", "number-after-string"],
)
def test_cli_refuses_without_partial_table(tmp_path: Path, rows: list[Row]) -> None:
    result = run_cli(tmp_path, rows)
    assert result.returncode == 1, result
    assert result.stdout == ""
    assert "malformed row" in result.stderr
    assert "Traceback" not in result.stderr
    assert "firings" not in result.stderr


def assert_summary(rows: list[Row], table: object) -> None:
    """Compare every group independently of display order, retaining duplicate outputs."""
    expected = []
    for digest, code in {(r["vocab_digest"], r["code"]) for r in rows}:
        group = [r for r in rows if r["vocab_digest"] == digest]
        runs = len({r["run_id"] for r in group})
        fired = len({r["run_id"] for r in group if r["code"] == code})
        expected.append(
            {
                "vocab_digest": digest,
                "code": code,
                "runs_observed": runs,
                "firings": fired,
                "label": f"{code} — {fired} firings across {runs} runs",
            }
        )
    assert isinstance(table, (list, tuple))
    assert len(table) == len(expected)
    for entry in expected:
        assert entry in table


def test_cli_retries_count_once_per_vocabulary(tmp_path: Path) -> None:
    """Literal 'None' is a valid ID even though JSON null is not."""
    rows = [row("None"), row("None"), row("None", MASS, SECONDARY), row("0", VERDICT)]
    result = run_cli(tmp_path, rows)
    assert result.returncode == 0, result.stderr
    assert_summary(rows, json.loads(result.stdout)["table"])


@pytest.mark.parametrize("seed", range(10))
def test_edits_and_retries_preserve_distinct_runs(seed: int) -> None:
    """Catch stale counts, cross-group leakage and accepted malformed insertions."""
    rng = random.Random(seed)
    rows = [row("a"), row("a", VERDICT), row("a", MASS, SECONDARY), row("b", VERDICT)]
    accepted = []
    for step in range(50):
        index = rng.randrange(len(rows))
        action = step % 5
        if action == 0:
            code = rng.choice((MASS, VERDICT))
            digest = rng.choice((PRIMARY, SECONDARY))
            rows.append(row(rng.choice("abcd"), code, digest))
        elif action == 1:
            rows.append(rows[index].copy())
        elif action == 2:
            rng.shuffle(rows)
        elif action == 3:
            rows[index] = {**rows[index], "run_id": f"edited-{step}"}
        else:
            invalid = row((None, " ", 3, False, "\t")[step // 5 % 5])
            batch = [*rows[:index], invalid, *rows[index:]]
            try:
                frequency_table(batch)
            except AuditError as error:
                assert "malformed row" in str(error)
            else:
                accepted.append((step, invalid))
            continue
        assert_summary(rows, frequency_table([r.copy() for r in rows]))
    assert not accepted
