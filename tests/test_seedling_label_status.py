"""U-chiron-3174-1 regression tests for inventory label imports.

The stored string determines the status, interval and blocker text. Each retry
or reopening adds one occurrence, and only PROVED and EXCUSED occurrences leave
the blocking list. The ticket's saved proof, retry and reopening can split
across two intervals even when the overall counts are correct.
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
    WAIVED = " excused "
    LISTED = " dEcLaReD "
    PENDING = " partial "
    PROVED = "unlisted"


class MisleadingLabel(str, Enum):  # noqa: UP042 - A display label cannot grant a proof.
    UNKNOWN = "unlisted"

    def __str__(self) -> str:
        return "PROVED"


class Interval(str, Enum):  # noqa: UP042 - The display name differs from the saved interval.
    FIRST = "interval-0"
    PADDED = "  interval-0\t"


class BlockerText(str, Enum):  # noqa: UP042 - Exercise the same distinction in evidence.
    SOURCE = "tray reader"
    DETAIL = "  Label needs another check.  "


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        pytest.param(LabelState.DONE, ("PROVED", 1, 0, True), id="proved-enum"),
        pytest.param("PROVED", ("PROVED", 1, 0, True), id="plain-string"),
        pytest.param(LabelState.CHECKED, ("PROVED", 1, 0, True), id="padded-enum"),
        pytest.param(LabelState.WAIVED, ("EXCUSED", 1, 0, True), id="excused-enum"),
        pytest.param(LabelState.LISTED, ("DECLARED", 0, 1, False), id="declared-enum"),
        pytest.param("unlisted", ("GAP", 0, 1, False), id="unknown-string"),
        pytest.param("LabelState.DONE", ("GAP", 0, 1, False), id="literal-display-name"),
        pytest.param(LabelState.PROVED, ("GAP", 0, 1, False), id="misleading-member-name"),
        pytest.param(MisleadingLabel.UNKNOWN, ("GAP", 0, 1, False), id="false-proof-display"),
    ],
)
def test_single_label_status(status: str, expected: tuple[str, int, int, bool]) -> None:
    """Using the display name loses a proof or grants one to an unknown value."""
    normalized, _, _, ready = expected
    raw = {"id": "tray-1", "status": status}
    for path, inventory in import_paths([raw]):
        (row,) = inventory.rows
        summary = inventory.summary()
        result = launch_ready(inventory)
        actual = (str(row.status), summary["complete"], summary["open"], result.ready)
        assert actual == expected, path
        assert result.ready is row.complete is ready, path
        assert summary["by_status"] == {normalized: 1}, path
        assert result.complete == summary["complete"], path
        assert summary["total"] == result.total == 1, path
        assert result.blocking == (() if ready else (row,)), path
        assert saved_rows(inventory)[0]["status"] == normalized, path
    assert InventoryRow.from_dict(raw).status == normalized


def test_saved_proof_retry_and_reopening_share_one_interval() -> None:
    """A status-only fix can still split the retry from the saved proof."""
    proof = {"id": "tray-1", "dimension": "interval-0", "status": "PROVED"}
    (saved_proof,) = saved_rows(Inventory.from_dicts([proof]))
    retry = {**proof, "dimension": Interval.FIRST}
    reopening = {**retry, "status": "PARTIAL"}
    history = [
        ("tray-1", "interval-0", "PROVED"),
        ("tray-1", "interval-0", "PROVED"),
        ("tray-1", "interval-0", "PARTIAL"),
    ]

    for path, inventory in import_paths([saved_proof, retry, reopening]):
        assert inventory.dimensions() == ("interval-0",), path
        interval = inventory.dimension_summary("interval-0")
        assert (interval.total, interval.complete, interval.open) == (3, 2, 1), path
        check_occurrences(inventory, history, path)


def test_blocker_retains_source_and_detail() -> None:
    """The reopening must keep its own text even when the same ID had a proof."""
    proof = {
        "id": "tray-1",
        "dimension": "interval-0",
        "status": "PROVED",
        "source": "shelf scan",
        "detail": "Label checked.",
    }
    reopening = {
        **proof,
        "status": "PARTIAL",
        "source": BlockerText.SOURCE,
        "detail": BlockerText.DETAIL,
    }
    expected = ("tray reader", "  Label needs another check.  ")
    for path, inventory in import_paths([proof, reopening]):
        result = launch_ready(inventory)
        (blocker,) = result.blocking
        assert (blocker.source, blocker.detail) == expected, path
        (record,) = json.loads(json.dumps(result.to_dict()))["blocking"]
        assert (record["source"], record["detail"]) == expected, path


@pytest.mark.parametrize("dimension", ["  interval-0\t", Interval.PADDED], ids=["plain", "enum"])
def test_import_trims_the_dimension_and_preserves_the_id(dimension: str) -> None:
    """Padding must not create a second interval or alter the tray identifier."""
    raw = {"id": "Tray-01", "dimension": dimension, "status": "PROVED"}
    row = InventoryRow.from_dict(raw)
    assert (row.id, row.dimension) == ("Tray-01", "interval-0")
    assert Inventory.from_dicts([raw]).dimensions() == ("interval-0",)


@pytest.mark.parametrize("seed", range(10))
def test_staged_and_batch_imports_count_each_occurrence(seed: int) -> None:
    """Dropping a retry or replacing a proof on reopening changes the history."""
    batch = []
    saved: list[dict[str, str]] = []
    history: list[Occurrence] = []
    for raw, expected in label_actions(seed):
        batch.append(raw)
        history.append((raw["id"], raw["dimension"].strip(), expected))
        for path, inventory in import_paths(batch):
            check_occurrences(inventory, history, path)

        staged = Inventory.from_dicts([*saved, raw.copy()])
        check_occurrences(staged, history, "staged")
        saved = saved_rows(staged)
        check_occurrences(Inventory.from_dicts(saved), history, "staged reload")


def import_paths(raws: list[dict[str, str]]) -> tuple[tuple[str, Inventory], ...]:
    direct = Inventory(rows=tuple(InventoryRow(**raw) for raw in raws))
    before = Inventory.from_dicts(json.loads(json.dumps(raws)))
    imported = Inventory.from_dicts([raw.copy() for raw in raws])
    return (
        ("direct", direct),
        ("JSON before import", before),
        ("mapping", imported),
        ("JSON after import", Inventory.from_dicts(saved_rows(imported))),
    )


def saved_rows(inventory: Inventory) -> list[dict[str, str]]:
    return json.loads(json.dumps([row.to_dict() for row in inventory.rows]))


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
                "dimension": rng.choice((Interval.FIRST, "interval-1", "interval-2")),
                "status": status,
            }
        history.append((raw, expected))
    return history


def check_occurrences(inventory: Inventory, history: list[Occurrence], path: str) -> None:
    rows = [(row.id, row.dimension, str(row.status)) for row in inventory.rows]
    assert rows == history, f"{path} at occurrence {len(history)}"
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
    assert inventory.open_rows() == result.blocking
    assert result.blocking_by_dimension == Counter(dim for _, dim, _ in blocking)


def check_counts(counts: dict, statuses: list[str]) -> None:
    by_status = Counter(statuses)
    complete = by_status["PROVED"] + by_status["EXCUSED"]
    assert counts["by_status"] == by_status
    assert counts["total"] == len(statuses)
    assert counts["complete"] == complete
    assert counts["open"] == len(statuses) - complete
