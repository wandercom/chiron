"""Regression tests for inventory reload (R-chiron-356-1).

Each recorded occurrence contributes once, even on a repeated run. Only
PROVED and EXCUSED leave the blocking list. The input history supplies the
expected text and counts independently of either serialization path.
"""

import json
from collections import Counter
from random import Random

import pytest

from factory_core.completeness import Inventory, InventoryRow, launch_ready

pytestmark = pytest.mark.parametrize("transport", ["dict", "json"])
POND = "pond/fold"
LAKE = "lake/fold"
type Occurrence = tuple[str, str, str]


class Tag(str):
    def __str__(self) -> str:
        return "Case.TIP"


def reload_rows(rows, transport):
    raw = [row.to_dict() for row in rows]
    if transport == "json":
        raw = json.loads(json.dumps(raw))
    return Inventory.from_dicts(raw)


def check_inventory(inventory: Inventory, history: list[Occurrence]) -> None:
    blocking = [item for item in history if item[2] not in {"PROVED", "EXCUSED"}]
    report = launch_ready(inventory).to_dict()
    summary = inventory.summary()
    for counts in (summary, report):
        assert counts["total"] == len(history)
        assert counts["open"] == len(blocking)
        assert counts["complete"] == len(history) - len(blocking)
    assert report["ready"] is (bool(history) and not blocking)
    assert report["blocking_by_dimension"] == Counter(dim for _, dim, _ in blocking)
    assert summary["by_status"] == Counter(status for _, _, status in history)
    assert set(summary["by_dimension"]) == {dim for _, dim, _ in history}
    for dimension, counts in summary["by_dimension"].items():
        statuses = Counter(status for _, dim, status in history if dim == dimension)
        complete = statuses["PROVED"] + statuses["EXCUSED"]
        assert counts["by_status"] == statuses
        assert counts["total"] == statuses.total()
        assert counts["complete"] == complete
        assert counts["open"] == statuses.total() - complete
    assert [(r["id"], r["dimension"], r["status"]) for r in report["blocking"]] == blocking
    assert [(r.id, r.dimension, r.status) for r in inventory.rows] == history


@pytest.mark.parametrize("case_id", ["wing ", "wing", " wing", "\twing\n", " "])
def test_partial_id_survives_record_and_reload(transport, case_id):
    """Trimming either edge or discarding a blank ID changes the visible blocker."""
    row = InventoryRow(case_id, POND, "PARTIAL")
    check_inventory(reload_rows([row], transport), [(case_id, POND, "PARTIAL")])


def test_gap_ids_do_not_collapse(transport):
    """Two counted gaps must still identify two distinct cases."""
    history = [("tip", POND, "GAP"), ("tip ", POND, "GAP")]
    check_inventory(reload_rows([InventoryRow(*item) for item in history], transport), history)


def test_subclass_text_survives_display_name_collision(transport):
    """Converting the tag by display name would show Case.TIP twice."""
    rows = [InventoryRow(Tag("tip "), POND, "GAP"), InventoryRow("Case.TIP", POND, "GAP")]
    inventory = reload_rows(rows, transport)
    check_inventory(inventory, [("tip ", POND, "GAP"), ("Case.TIP", POND, "GAP")])
    assert [str(row.id) for row in inventory.rows] == ["tip ", "Case.TIP"]


def test_other_fields_still_normalize(transport):
    """Preserving IDs must not disable numeric conversion or field normalization."""
    raw = [{"id": 42, "dimension": " pond/fold ", "status": " partial "}]
    if transport == "json":
        raw = json.loads(json.dumps(raw))
    check_inventory(Inventory.from_dicts(raw), [("42", POND, "PARTIAL")])


def test_packages_skip_and_repeated_run(transport):
    """An intentional skip completes only its occurrence. Reruns count again."""
    skip = ("tip ", LAKE, "EXCUSED")
    gap = ("tip ", POND, "GAP")
    batch = [InventoryRow(*skip), InventoryRow(*gap)]
    check_inventory(reload_rows([batch[0]], transport), [skip])
    first = reload_rows(batch, transport)
    check_inventory(first, [skip, gap])
    repeated = reload_rows([*first.rows, *batch], transport)
    check_inventory(repeated, [skip, gap, skip, gap])


@pytest.mark.parametrize("seed", range(10))
def test_each_action_preserves_occurrences(transport, seed):
    """Catch lost duplicates, changed IDs and stale readiness after each action."""
    rng = Random(seed)
    history: list[Occurrence] = []
    inventory = Inventory()
    for _ in range(50):
        action = rng.choice(["record", "record", "skip", "repeat", "reload"])
        rows = list(inventory.rows)
        if action == "repeat" and history:
            index = rng.randrange(len(history))
            history.append(history[index])
            rows.append(rows[index])
        elif action != "reload":
            case_id = rng.choice(["wing", "wing ", " tip", "tip", "tip ", "\tseed\u00a0"])
            dimension = rng.choice([POND, LAKE])
            status = "EXCUSED" if action == "skip" else rng.choice(
                ["GAP", "PARTIAL", "DECLARED", "PROVED"]
            )
            history.append((case_id, dimension, status))
            rows.append(InventoryRow(case_id, dimension, status))
        inventory = reload_rows(rows, transport)
        check_inventory(inventory, history)
