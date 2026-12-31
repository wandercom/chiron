"""U-chiron-2439-1: a free inbox cannot extend the shared delivery budget.

The ticket supplies the deadline and retry expectations. Validator input A2
requires one wake event per undelivered notice, even across repeated attempts.
"""

import json
from pathlib import Path
from random import Random

import pytest

from harness import validator_input


@pytest.mark.parametrize("seed", range(10))
def test_expired_delivery_preserves_posting_order(tmp_path: Path, seed: int) -> None:
    """Starting even the first notice at zero or replaying it on retry fails this test."""
    rng = Random(seed)
    ids = rng.sample(list("abcdefgh"), rng.randint(4, 8))
    stages = [ids]
    if seed % 2 == 0:
        split = rng.randrange(1, len(ids) - 1)
        stages = [ids[:split], ids[split:]]
    if seed == 0:
        stages = [["a"], ["d", "b", "c"]]

    delivered: list[str] = []
    before = b""
    for pending in stages:
        for key in pending:
            assert validator_input.post(tmp_path, key, "lane-status", "host", _body(key))
        _assert_expired(tmp_path, delivered, pending, before)
        for key in rng.sample(pending, len(pending)):
            assert validator_input.post(tmp_path, key, "lane-status", "host", "Replacement") is False
        _assert_expired(tmp_path, delivered, pending, before)

        assert validator_input.deliver(tmp_path, wait_s=2) == []
        delivered.extend(pending)
        after = _inbox(tmp_path)
        rows = [json.loads(line) for line in after.splitlines()]
        assert len(rows) == len(delivered)
        for key, row in zip(delivered, rows, strict=True):
            assert _body(key) in row["text"]
            assert "Replacement" not in row["text"]
            assert validator_input.status(tmp_path, key) == "delivered"

        assert validator_input.deliver(tmp_path, wait_s=2) == []
        assert _inbox(tmp_path) == after
        before = after
        for key in delivered:
            assert validator_input.status(tmp_path, key) == "delivered"
        _assert_wakes(tmp_path, len(delivered))


def _body(key: str) -> str:
    return "Pinwheel" if key == "a" else f"Tile [{key}]"


def _inbox(root: Path) -> bytes:
    path = root / "validator" / "inbox.jsonl"
    return path.read_bytes() if path.exists() else b""


def _assert_expired(root: Path, delivered: list[str], pending: list[str], before: bytes) -> None:
    remaining = validator_input.deliver(root, wait_s=0)
    assert remaining == pending
    assert _inbox(root) == before
    for key in pending:
        assert validator_input.status(root, key) == "owed"
    for key in delivered:
        assert validator_input.status(root, key) == "delivered"
    _assert_wakes(root, len(delivered) + len(pending))


def _assert_wakes(root: Path, count: int) -> None:
    events = [json.loads(line) for line in (root / "events.jsonl").read_bytes().splitlines()]
    wakes = [event for event in events if event["kind"] == "validator-input-undelivered"]
    assert len(wakes) == count
    assert all(event["wake"] is True for event in wakes)
