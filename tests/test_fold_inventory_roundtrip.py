"""Inventory round trips preserve opaque case IDs and count every occurrence."""

import json
from collections import Counter
from enum import Enum
from random import Random

import pytest

from factory_core.completeness import Inventory, InventoryRow, launch_ready

Case = tuple[str, str, str]  # ID, package dimension, normalized status


@pytest.mark.parametrize("case_id", ["wing ", "wing", " wing", " wing ", "\twing\n", "  "])
def test_partial_blocker_preserves_exact_id(case_id: str) -> None:
    raw = InventoryRow(case_id, "pond/fold", "PARTIAL").to_dict()
    assert raw["id"] == case_id
    inventory = Inventory.from_dicts([raw])
    assert_inventory(inventory, [(case_id, "pond/fold", "PARTIAL")])


def test_distinct_gap_ids_do_not_collapse() -> None:
    cases = [("tip", "pond/fold", "GAP"), ("tip ", "pond/fold", "GAP")]
    inventory = Inventory.from_dicts([InventoryRow(*case).to_dict() for case in cases])
    assert_inventory(inventory, cases)


@pytest.mark.parametrize("via_json", [False, True], ids=["dict", "json"])
def test_enum_id_remains_distinct_from_its_display_name(via_json: bool) -> None:
    class Case(str, Enum):
        TIP = "tip "

    raws = [
        {"id": case_id, "dimension": "pond/fold", "status": " gap "}
        for case_id in (Case.TIP, "Case.TIP")
    ]
    if via_json:
        raws = json.loads(json.dumps(raws))
    inventory = Inventory.from_dicts(raws)
    blockers = launch_ready(inventory).to_dict()["blocking"]
    assert [row["id"] for row in blockers] == ["tip ", "Case.TIP"]
    assert_inventory(inventory, [("tip ", "pond/fold", "GAP"), ("Case.TIP", "pond/fold", "GAP")])


@pytest.mark.parametrize(("raw_id", "expected"), [(0, "0"), (False, "False"), (None, "None")])
def test_non_string_ids_keep_their_text_conversion(raw_id: object, expected: str) -> None:
    inventory = Inventory.from_dicts([{"id": raw_id, "dimension": "pond/fold", "status": "GAP"}])
    assert_inventory(inventory, [(expected, "pond/fold", "GAP")])


@pytest.mark.parametrize("case_id", ["tip", " tip "])
def test_repeated_runs_count_each_occurrence_in_its_package(case_id: str) -> None:
    cases = [
        (case_id, "pond/fold", "GAP"),
        (case_id, "reed/fold", "PARTIAL"),
        (case_id, "pond/fold", "GAP"),
    ]
    inventory = Inventory.from_dicts([InventoryRow(*case).to_dict() for case in cases])
    assert_inventory(inventory, cases)
    for run in range(1, 4):
        inventory = Inventory.from_dicts([row.to_dict() for row in inventory.rows])
        assert_inventory(inventory, cases, run)


def test_intentional_skip_counts_as_complete_without_blocking() -> None:
    inventory = Inventory.from_dicts([
        {"id": "leaf", "dimension": "pond/fold", "status": " excused "},
        {"id": "bud", "dimension": "reed/fold", "status": "pRoVeD"},
    ])
    assert_inventory(inventory, [("leaf", "pond/fold", "EXCUSED"), ("bud", "reed/fold", "PROVED")])


@pytest.mark.parametrize("seed", range(10))
def test_counts_and_identities_after_each_action(seed: int) -> None:
    rng = Random(seed)
    cases: list[Case] = []
    inventory = Inventory()
    failures: list[str] = []
    for step in range(50):
        raws = [row.to_dict() for row in inventory.rows]
        action = rng.choice(("add", "add", "repeat", "reverse", "reload")) if cases else "add"
        if action == "add":
            case_id = rng.choice(("tip", "tip ", " tip", " wing ", "fin\t", "a  b", ""))
            dimension = rng.choice(("pond/fold", "reed/fold"))
            status, expected = rng.choice((
                ("gap", "GAP"), (" Partial ", "PARTIAL"), ("DECLARED", "DECLARED"),
                ("proved", "PROVED"), ("EXCUSED", "EXCUSED"), ("unknown", "GAP"),
            ))
            cases.append((case_id, dimension, expected))
            raws.append({"id": case_id, "dimension": dimension, "status": status})
        elif action == "repeat":
            repeated = rng.choice(cases)
            cases.append(repeated)
            raws.append(InventoryRow(*repeated).to_dict())
        elif action == "reverse":
            cases.reverse()
            raws.reverse()
        inventory = Inventory.from_dicts(raws)
        try:
            assert_inventory(inventory, cases, step)
        except AssertionError as error:
            failures.append(f"step {step} ({action}): {error}")
    if failures:
        pytest.fail(f"{len(failures)} of 50 actions failed. First failure at {failures[0]}")


def assert_inventory(inventory: Inventory, cases: list[Case], step: int = 0) -> None:
    blocking = [case for case in cases if case[2] not in ("PROVED", "EXCUSED")]
    summary = inventory.summary()
    verdict = launch_ready(inventory).to_dict()
    for report in (summary, verdict):
        assert report["total"] == len(cases), step
        assert report["complete"] == len(cases) - len(blocking), step
        assert report["open"] == len(blocking), step
    assert verdict["ready"] is (not blocking), step
    assert Counter(summary["by_status"]) == Counter(case[2] for case in cases), step
    for dimension in {case[1] for case in cases}:
        counts = Counter(status for _, dim, status in cases if dim == dimension)
        package = summary["by_dimension"][dimension]
        assert package["total"] == counts.total(), step
        assert package["complete"] == counts["PROVED"] + counts["EXCUSED"], step
        assert Counter(package["by_status"]) == counts, step
    visible = Counter((row["id"], row["dimension"], row["status"]) for row in verdict["blocking"])
    assert visible == Counter(blocking), step
    loaded = Counter((row.id, row.dimension, row.status) for row in inventory.rows)
    assert loaded == Counter(cases), step
