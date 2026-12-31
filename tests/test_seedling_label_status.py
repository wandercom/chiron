"""U-chiron-3174-1 regression tests for inventory label imports.

The stored string determines the status. Each retry or reopening adds one
occurrence, and only PROVED and EXCUSED occurrences leave the blocking list.
The expected labels below come from the ticket and the status contract.
"""

import json
from collections import Counter
from enum import Enum
from random import Random

import pytest

from factory_core.completeness import Inventory, InventoryRow, launch_ready

type Occurrence = tuple[str, str, str]


class LabelState(str, Enum):  # noqa: UP042 - StrEnum would hide the display-name bug.
    DONE = "PROVED"
    CHECKED = " pRoVeD\t"
    PENDING = " partial "
    PROVED = "unlisted"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        pytest.param(LabelState.DONE, ("PROVED", 1, 0, True), id="proved-enum"),
        pytest.param("PROVED", ("PROVED", 1, 0, True), id="plain-string"),
        pytest.param(LabelState.CHECKED, ("PROVED", 1, 0, True), id="padded-enum"),
        pytest.param("unlisted", ("GAP", 0, 1, False), id="unknown-string"),
        pytest.param("LabelState.DONE", ("GAP", 0, 1, False), id="literal-display-name"),
        pytest.param(LabelState.PROVED, ("GAP", 0, 1, False), id="misleading-member-name"),
    ],
)
def test_single_label_status(status: str, expected: tuple[str, int, int, bool]) -> None:
    """Using the display name loses a proof or grants one to an unknown value."""
    normalized, _, _, ready = expected
    raw = {"id": "tray-1", "status": status}
    direct = Inventory(rows=(InventoryRow(**raw),))
    before = Inventory.from_dicts(json.loads(json.dumps([raw])))
    imported = Inventory.from_dicts([raw])
    saved = json.loads(json.dumps([row.to_dict() for row in imported.rows]))
    reloaded = Inventory.from_dicts(saved)

    for path, inventory in (
        ("direct", direct),
        ("JSON before import", before),
        ("mapping", imported),
        ("JSON after import", reloaded),
    ):
        (row,) = inventory.rows
        summary = inventory.summary()
        result = launch_ready(inventory)
        actual = (str(row.status), summary["complete"], summary["open"], result.ready)
        assert actual == expected, path
        assert summary["total"] == result.total == 1, path
        assert result.blocking == (() if ready else (row,)), path
    assert saved[0]["status"] == normalized
    assert InventoryRow.from_dict(raw).status == normalized


@pytest.mark.parametrize("seed", range(10))
def test_staged_and_batch_imports_count_each_occurrence(seed: int) -> None:
    """Dropping a retry or replacing a proof on reopening changes the history."""
    batch = []
    saved: list[dict[str, str]] = []
    history: list[Occurrence] = []
    for raw, expected in label_actions(seed):
        batch.append(raw)
        history.append((raw["id"], raw["dimension"], expected))
        direct = Inventory(rows=tuple(InventoryRow(**item) for item in batch))
        before = Inventory.from_dicts(json.loads(json.dumps(batch)))
        imported = Inventory.from_dicts([item.copy() for item in batch])
        staged = Inventory.from_dicts([*saved, raw.copy()])
        saved = json.loads(json.dumps([row.to_dict() for row in staged.rows]))
        reloaded = Inventory.from_dicts(saved)

        check_occurrences(direct, history)
        check_occurrences(before, history)
        check_occurrences(imported, history)
        check_occurrences(staged, history)
        check_occurrences(reloaded, history)


def label_actions(seed: int) -> list[tuple[dict[str, str], str]]:
    """Start each run with a proof, exact retry and reopening in the same interval."""
    rng = Random(seed)
    actions = ("prove", "retry", "reopen", "record")
    records = (
        (" proved ", "PROVED"),
        ("EXCUSED", "EXCUSED"),
        ("DECLARED", "DECLARED"),
        ("GAP", "GAP"),
        ("unlisted", "GAP"),
    )
    history: list[tuple[dict[str, str], str]] = []
    for step in range(50):
        action = actions[step] if step < len(actions) else rng.choice(actions)
        if action == "retry":
            previous, expected = rng.choice(history)
            raw = previous.copy()
        elif action == "reopen":
            proofs = [row for row, status in history if status == "PROVED"]
            raw = {**rng.choice(proofs), "status": LabelState.PENDING}
            expected = "PARTIAL"
        else:
            status, expected = (
                (LabelState.DONE, "PROVED") if action == "prove" else rng.choice(records)
            )
            raw = {
                "id": f"tray-{rng.randrange(5)}",
                "dimension": f"interval-{rng.randrange(3)}",
                "status": status,
            }
        history.append((raw, expected))
    return history


def check_occurrences(inventory: Inventory, history: list[Occurrence]) -> None:
    assert [(row.id, row.dimension, str(row.status)) for row in inventory.rows] == history
    summary = inventory.summary()
    check_counts(summary, [status for _, _, status in history])
    intervals = summary["by_dimension"]
    assert set(intervals) == {dimension for _, dimension, _ in history}
    for interval, counts in intervals.items():
        check_counts(counts, [status for _, dim, status in history if dim == interval])

    blocking = [item for item in history if item[2] not in {"PROVED", "EXCUSED"}]
    result = launch_ready(inventory)
    assert result.total == len(history)
    assert result.complete == len(history) - len(blocking)
    assert result.ready is (not blocking)
    assert [(row.id, row.dimension, row.status) for row in result.blocking] == blocking
    assert result.blocking_by_dimension == Counter(dim for _, dim, _ in blocking)


def check_counts(counts: dict, statuses: list[str]) -> None:
    by_status = Counter(statuses)
    complete = by_status["PROVED"] + by_status["EXCUSED"]
    assert counts["by_status"] == by_status
    assert counts["total"] == len(statuses)
    assert counts["complete"] == complete
    assert counts["open"] == len(statuses) - complete
