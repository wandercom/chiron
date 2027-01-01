"""F-chiron-free-budget-ledger-missing-lf-1 regression tests for append and replay."""

import json
from pathlib import Path

import pytest

from harness.lane_budget import BudgetRefused, reserve


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    (tmp_path / "harness.json").write_text('{"budget_usd":1}', encoding="utf-8")
    return tmp_path / "budget-reservations.jsonl"


def reserve_cap(ledger: Path, reservation_id: str, amount: int = 400_000) -> str:
    return reserve(
        metadata_path=ledger.with_name("harness.json"),
        ledger_path=ledger,
        requested=amount,
        run="quilt",
        role="coder",
        generation=1,
        reservation_id=reservation_id,
    )


@pytest.mark.parametrize("ending", [b"", b"\n", b" \t"], ids=["missing-lf", "has-lf", "padded"])
def test_append_preserves_two_separate_replayable_rows(ledger: Path, ending: bytes) -> None:
    """Joining objects, inserting a blank line or rewriting prior bytes breaks the ledger."""
    first = reserve_cap(ledger, "r1")
    initial = ledger.read_bytes()
    assert initial.endswith(b"\n")
    before = initial[:-1] + ending
    ledger.write_bytes(before)

    second = reserve_cap(ledger, "r2")
    after = ledger.read_bytes()
    assert after.endswith(b"\n")
    lines = after[:-1].split(b"\n")
    assert len(lines) == 2
    assert lines[0] == before.removesuffix(b"\n")
    rows = [json.loads(line) for line in lines]
    assert [row["reservation_id"] for row in rows] == ["r1", "r2"]
    assert [row["reserved_max_cost_microusd"] for row in rows] == [400_000, 400_000]
    assert rows[1]["prev_hash"] == rows[0]["hash"]
    assert [first, second] == ["sha256:" + row["hash"] for row in rows]
    for reservation_id, receipt in (("r1", first), ("r2", second)):
        assert reserve_cap(ledger, reservation_id) == receipt
        assert ledger.read_bytes() == after


def test_only_an_accepted_new_cap_can_terminate_the_last_row(ledger: Path) -> None:
    """A replay or refusal must not add an LF, drop a cap or charge twice."""
    reserve_cap(ledger, "r1")
    second = reserve_cap(ledger, "r2")
    before = ledger.read_bytes().removesuffix(b"\n")
    ledger.write_bytes(before)

    assert reserve_cap(ledger, "r2") == second
    assert ledger.read_bytes() == before
    with pytest.raises(BudgetRefused):
        reserve_cap(ledger, "r2", 1)
    assert ledger.read_bytes() == before

    # One dollar less two 400,000 microusd reservations leaves exactly 200,000.
    with pytest.raises(BudgetRefused):
        reserve_cap(ledger, "r3", 200_001)
    assert ledger.read_bytes() == before
    third = reserve_cap(ledger, "r3", 200_000)
    after = ledger.read_bytes()
    assert after.startswith(before + b"\n")
    rows = [json.loads(line) for line in after.splitlines()]
    assert [row["reservation_id"] for row in rows] == ["r1", "r2", "r3"]
    assert rows[-1]["reserved_max_cost_microusd"] == 200_000
    assert reserve_cap(ledger, "r3", 200_000) == third
    assert ledger.read_bytes() == after
    with pytest.raises(BudgetRefused):
        reserve_cap(ledger, "r4", 1)
    assert ledger.read_bytes() == after


@pytest.mark.parametrize("damage", ["partial", "tampered", "joined"])
def test_bad_ledger_blocks_append_and_replay(ledger: Path, damage: str) -> None:
    """Neither a new ID nor an earlier valid ID may bypass a broken final row."""
    reserve_cap(ledger, "r1")
    reserve_cap(ledger, "r2")
    first, last = ledger.read_bytes().splitlines()
    if damage == "joined":
        # The old writer could already have concatenated two complete objects.
        damaged = first + last + b"\n"
    elif damage == "partial":
        damaged = first + b"\n" + last.rstrip()[:-1]
    else:
        row = json.loads(last)
        row["reserved_max_cost_microusd"] = 1
        damaged = first + b"\n" + json.dumps(row).encode()
    ledger.write_bytes(damaged)

    # A new request fits the budget, so a budget refusal cannot mask a bad tail.
    for reservation_id, amount in (("r3", 1), ("r1", 400_000)):
        with pytest.raises((BudgetRefused, json.JSONDecodeError)):
            reserve_cap(ledger, reservation_id, amount)
        assert ledger.read_bytes() == damaged
