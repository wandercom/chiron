"""Regression for U-chiron-3976-1. Blank digests invalidate the entire audit table."""

import json
import os
import random
import subprocess
import sys
from operator import itemgetter
from pathlib import Path

import pytest

from factory_core.audit import AuditError, frequency_table

Row = dict[str, object]
VERDICT = "verdict-overclaim"
MASS = "uncovered-mass-shipped"
INVALID_DIGESTS = (" ", "    ", "\t", "\t\t", "\n", " \t\r\n ", "\v\f", "\u00a0\u2003", "", None)


def _row(run: str, digest: object, code: str = VERDICT) -> Row:
    return {"run_id": run, "code": code, "count": 1, "vocab_digest": digest}


def _summary(digest: str, code: str, firings: int, runs: int) -> Row:
    return {
        "vocab_digest": digest,
        "code": code,
        "firings": firings,
        "runs_observed": runs,
        "label": f"{code} — {firings} firings across {runs} runs",
    }


# A truthy non-string also has to reach the typed refusal without a string operation failing.
@pytest.mark.parametrize("digest", [*INVALID_DIGESTS, 7], ids=repr)
def test_malformed_digest_raises_with_the_original_row(digest: object) -> None:
    """A single space must raise the same typed refusal as an empty or non-string digest."""
    row = _row("q7", digest)
    message = f"refusing to count a malformed row: {row!r}"
    with pytest.raises(AuditError) as error:
        frequency_table([row])
    assert str(error.value) == message


@pytest.mark.parametrize("seed", range(10))
def test_digest_sequences(seed: int) -> None:
    """Ten rounds of five actions catch skipped rows, merged digests and stale retries."""
    rng = random.Random(seed)
    accepted = []
    for index, digest in enumerate(INVALID_DIGESTS):
        verdicts = 2 + index % 4
        padded = rng.choice((" v", "v ", " v ", "\tv\n", "\u00a0v\u2003"))
        rows = [_row(f"q{i}", "v") for i in range(verdicts)]
        rows.extend([_row("q0", "v", MASS), _row("extra", "v", MASS), _row("q0", padded)])

        # The codes share q0, so only "extra" adds a run. The padded digest sees q0 alone.
        expected = [
            _summary("v", VERDICT, verdicts, verdicts + 1),
            _summary("v", MASS, 2, verdicts + 1),
            _summary(padded, VERDICT, 1, 1),
        ]
        table = frequency_table(rows)
        assert isinstance(table, tuple)
        key = itemgetter("vocab_digest", "code")
        assert sorted(table, key=key) == sorted(expected, key=key)

        rows.append(rng.choice(rows).copy())
        assert frequency_table(rows) == table
        rng.shuffle(rows)
        assert frequency_table(rows) == table

        # At most ten slots, so each invalid digest visits every position across ten seeds.
        slot = (seed + index) % (len(rows) + 1)
        bad = {**rng.choice(rows), "vocab_digest": digest}
        message = f"refusing to count a malformed row: {bad!r}"
        batch = rows.copy()
        batch.insert(slot, bad)
        try:
            frequency_table(batch)
        except AuditError as error:
            assert str(error) == message
        else:
            # Finish all 50 actions even on a base that accepts whitespace.
            accepted.append((slot, digest))

        assert frequency_table(rows) == table
    assert not accepted, f"seed {seed} accepted invalid digests at (slot, digest) {accepted!r}"


def _audit_table(directory: Path, rows: list[Row]) -> subprocess.CompletedProcess[str]:
    source = directory / "rows.json"
    payload = json.dumps(rows).encode()
    source.write_bytes(payload)
    modified = source.stat().st_mtime_ns
    cli = [sys.executable, "-B", "-P", "-m", "factory_runtime.cli"]
    result = subprocess.run(
        [*cli, "audit-table", "--rows", source.name],
        cwd=directory,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        capture_output=True,
        encoding="utf-8",
        timeout=5,
    )
    assert list(directory.iterdir()) == [source]
    assert source.read_bytes() == payload
    assert source.stat().st_mtime_ns == modified
    return result


@pytest.mark.parametrize(
    ("digest", "slot"),
    [(" ", 0), ("\t", 1), (" \t\n", 2), ("", 1)],
    ids=["first-space", "middle-tab", "last-mixed", "empty-control"],
)
def test_cli_refuses_without_partial_table(tmp_path: Path, digest: str, slot: int) -> None:
    """An invalid row must fail visibly even after the CLI has read valid counts."""
    rows = [_row("q1", "v"), _row("q2", "v")]
    bad = _row("q7", digest)
    rows.insert(slot, bad)
    result = _audit_table(tmp_path, rows)
    assert result.returncode == 1, result
    assert result.stdout == ""
    assert f"refusing to count a malformed row: {bad!r}" in result.stderr
    assert "Traceback" not in result.stderr
    assert "firings" not in result.stderr
    assert '"table"' not in result.stderr


def test_cli_preserves_digest_spelling_and_counts(tmp_path: Path) -> None:
    """Trimming a valid digest or counting the duplicate twice changes the JSON tally."""
    rows = [_row("q7", "v"), _row("q7", " v "), _row("q8", "v"), _row("q7", "v")]
    result = _audit_table(tmp_path, rows)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert json.loads(result.stdout)["table"] == [
        _summary(" v ", VERDICT, 1, 1),
        _summary("v", VERDICT, 2, 2),
    ]
