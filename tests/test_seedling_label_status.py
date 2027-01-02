"""U-chiron-3174-1 regression tests for inventory label imports.

An enum's stored string determines status. Each retry and reopening counts
separately, so a later proof cannot clear an earlier unfinished occurrence.
Only PROVED and EXCUSED occurrences count toward completion.
"""

import json
from collections import Counter
from enum import Enum
from random import Random

import pytest

from factory_core.completeness import Inventory, InventoryRow, launch_ready

type Action = tuple[dict[str, str], str]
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
    PENDING = "PARTIAL"

    def __str__(self) -> str:
        return "PROVED"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        pytest.param(LabelState.DONE, ("PROVED", 1, 0, True), id="proved-enum"),
        pytest.param("PROVED", ("PROVED", 1, 0, True), id="plain-string"),
        pytest.param(" pRoVeD\t", ("PROVED", 1, 0, True), id="padded-string"),
        pytest.param(LabelState.CHECKED, ("PROVED", 1, 0, True), id="padded-enum"),
        pytest.param(LabelState.WAIVED, ("EXCUSED", 1, 0, True), id="excused-enum"),
        pytest.param(LabelState.LISTED, ("DECLARED", 0, 1, False), id="declared-enum"),
        pytest.param(LabelState.PENDING, ("PARTIAL", 0, 1, False), id="partial-enum"),
        pytest.param("unlisted", ("GAP", 0, 1, False), id="unknown-string"),
        pytest.param(" \t ", ("GAP", 0, 1, False), id="blank-string"),
        pytest.param("LabelState.DONE", ("GAP", 0, 1, False), id="literal-display-name"),
        pytest.param(LabelState.PROVED, ("GAP", 0, 1, False), id="misleading-member-name"),
        pytest.param(MisleadingLabel.UNKNOWN, ("GAP", 0, 1, False), id="false-proof-display"),
        pytest.param(MisleadingLabel.PENDING, ("PARTIAL", 0, 1, False), id="unfinished-as-proof"),
    ],
)
def test_single_label_status(status: str, expected: tuple[str, int, int, bool]) -> None:
    """Display text can hide a proof or grant one to an unfinished row."""
    normalized, _, _, ready = expected
    raw = {"id": "tray-1", "status": status}
    for path, inventory in import_paths([raw]):
        (row,) = inventory.rows
        summary = inventory.summary()
        result = launch_ready(inventory)
        actual = (str(row.status), summary["complete"], summary["open"], result.ready)
        assert actual == expected, path
        assert row.status == normalized, path
        assert result.ready is row.complete is ready, path
        assert summary["by_status"] == {normalized: 1}, path
        assert result.complete == summary["complete"], path
        assert summary["total"] == result.total == 1, path
        assert result.blocking == (() if ready else (row,)), path
        assert saved_rows(inventory)[0]["status"] == normalized, path
    imported = InventoryRow.from_dict(raw)
    assert str(imported.status) == imported.status == normalized


def test_saved_proof_retry_and_reopening_share_one_interval() -> None:
    """Only the reopening blocks, with its own evidence even after a JSON reload."""
    proof = {
        "id": "Tray-01",
        "dimension": "interval-0",
        "status": "PROVED",
        "source": "shelf scan",
        "detail": "Label checked.",
    }
    padded = {**proof, "dimension": "  interval-0\t"}
    row = InventoryRow.from_dict(padded)
    assert (row.id, row.dimension) == ("Tray-01", "interval-0")
    first = Inventory.from_dicts([padded])
    assert first.dimensions() == ("interval-0",)
    (saved_proof,) = saved_rows(first)
    retry = {**proof, "status": LabelState.DONE}
    reopening = {
        **proof,
        "status": LabelState.PENDING,
        "source": "tray reader",
        "detail": "  Label needs another check.  ",
    }
    history = [
        ("Tray-01", "interval-0", "PROVED"),
        ("Tray-01", "interval-0", "PROVED"),
        ("Tray-01", "interval-0", "PARTIAL"),
    ]
    for path, inventory in import_paths([saved_proof, retry, reopening]):
        check_occurrences(inventory, history, path)
        for row in inventory.rows[:2]:
            assert (row.source, row.detail) == (proof["source"], proof["detail"]), path
        result = launch_ready(inventory)
        (blocker,) = result.blocking
        expected = ("tray reader", "  Label needs another check.  ")
        assert (blocker.source, blocker.detail) == expected, path
        (record,) = json.loads(json.dumps(result.to_dict()))["blocking"]
        assert (record["id"], record["dimension"], record["status"]) == history[-1], path
        assert (record["source"], record["detail"]) == expected, path


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("json_first", [False, True], ids=["mapping", "json-first"])
def test_staged_and_batch_imports_count_each_occurrence(seed: int, json_first: bool) -> None:
    """Dropping a retry or replacing a proof on reopening changes the history."""
    direct: list[InventoryRow] = []
    batch: list[dict[str, str]] = []
    saved: list[dict[str, str]] = []
    history: list[Occurrence] = []
    for raw, expected in label_actions(seed):
        history.append((raw["id"], raw["dimension"], expected))
        direct.append(InventoryRow(**raw))
        check_occurrences(Inventory(rows=tuple(direct)), history, "direct")

        # JSON before import gives the same history as plain strings, including on retries.
        if json_first:
            raw = json.loads(json.dumps(raw))
        batch.append(raw)
        for path, inventory in batch_and_reload(batch):
            check_occurrences(inventory, history, path)

        staged = Inventory.from_dicts([*saved, raw.copy()])
        check_occurrences(staged, history, "staged")
        saved = saved_rows(staged)
        assert [record["status"] for record in saved] == [status for _, _, status in history]
        check_occurrences(Inventory.from_dicts(saved), history, "staged reload")


def import_paths(raws: list[dict[str, str]]) -> tuple[tuple[str, Inventory], ...]:
    direct = Inventory(rows=tuple(InventoryRow(**raw) for raw in raws))
    before = Inventory.from_dicts(json.loads(json.dumps(raws)))
    return (
        ("direct", direct),
        ("JSON before import", before),
        *batch_and_reload(raws),
    )


def batch_and_reload(raws: list[dict[str, str]]) -> tuple[tuple[str, Inventory], ...]:
    batch = Inventory.from_dicts([raw.copy() for raw in raws])
    reloaded = Inventory.from_dicts(saved_rows(batch))
    return (("batch", batch), ("JSON after import", reloaded))


def saved_rows(inventory: Inventory) -> list[dict[str, str]]:
    return json.loads(json.dumps([row.to_dict() for row in inventory.rows]))


def label_actions(seed: int) -> list[Action]:
    """Pair each input with its expected status independently of the importer."""
    rng = Random(seed)
    proof = {"id": f"tray-{rng.randrange(5)}", "dimension": "interval-0", "status": LabelState.DONE}
    reopened = {**proof, "status": LabelState.PENDING}
    # Start ready across two intervals, then reopen one and retry it without erasing history.
    history: list[Action] = [
        (proof, "PROVED"),
        (proof.copy(), "PROVED"),
        ({**proof, "dimension": "interval-1", "status": LabelState.WAIVED}, "EXCUSED"),
        (reopened, "PARTIAL"),
        (reopened.copy(), "PARTIAL"),
        ({**proof, "status": "PROVED"}, "PROVED"),
        ({**proof, "dimension": "interval-1", "status": LabelState.LISTED}, "DECLARED"),
        ({**proof, "dimension": "interval-2", "status": MisleadingLabel.UNKNOWN}, "GAP"),
    ]
    records = (
        (" proved ", "PROVED"),
        (LabelState.CHECKED, "PROVED"),
        ("EXCUSED", "EXCUSED"),
        (LabelState.WAIVED, "EXCUSED"),
        ("DECLARED", "DECLARED"),
        ("GAP", "GAP"),
        ("unlisted", "GAP"),
        (MisleadingLabel.UNKNOWN, "GAP"),
        (MisleadingLabel.PENDING, "PARTIAL"),
    )
    while len(history) < 50:
        action = rng.choice(("prove", "retry", "reopen", "record"))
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


def check_occurrences(inventory: Inventory, history: list[Occurrence], path: str) -> None:
    case = f"{path} at occurrence {len(history)}"
    rows = [(row.id, row.dimension, str(row.status)) for row in inventory.rows]
    assert rows == history, case
    summary = inventory.summary()
    check_counts(summary, [status for _, _, status in history], case)
    intervals = summary["by_dimension"]
    dimensions = {dim for _, dim, _ in history}
    assert set(intervals) == dimensions, case
    assert sorted(inventory.dimensions()) == sorted(dimensions), case
    for name, counts in intervals.items():
        statuses = [status for _, dim, status in history if dim == name]
        check_counts(counts, statuses, f"{case} in {name}")
        interval = inventory.dimension_summary(name)
        assert interval.dimension == name, case
        assert interval.by_status == counts["by_status"], case
        assert interval.total == counts["total"], case
        assert interval.complete == counts["complete"], case
        assert interval.open == counts["open"], case

    blocking = [item for item in history if item[2] not in {"PROVED", "EXCUSED"}]
    result = launch_ready(inventory)
    assert result.total == len(history), case
    assert result.complete == len(history) - len(blocking), case
    assert result.ready is (not blocking), case
    assert [(row.id, row.dimension, row.status) for row in result.blocking] == blocking, case
    assert inventory.open_rows() == result.blocking, case
    assert result.blocking_by_dimension == Counter(dim for _, dim, _ in blocking), case

    report = result.to_dict()
    assert report["ready"] is result.ready, case
    assert report["total"] == result.total, case
    assert report["complete"] == result.complete, case
    assert report["open"] == len(blocking), case
    assert report["blocking_by_dimension"] == result.blocking_by_dimension, case
    assert [(r["id"], r["dimension"], r["status"]) for r in report["blocking"]] == blocking, case


def check_counts(counts: dict, statuses: list[str], case: str) -> None:
    by_status = Counter(statuses)
    complete = by_status["PROVED"] + by_status["EXCUSED"]
    assert counts["by_status"] == by_status, case
    assert counts["total"] == len(statuses), case
    assert counts["complete"] == complete, case
    assert counts["open"] == len(statuses) - complete, case
