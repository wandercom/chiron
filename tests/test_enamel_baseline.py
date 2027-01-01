"""U-chiron-2562-1 regression for immutable JSON baselines in offline resource histories.

The ticket and the resource-record schema supply the oracle. JSON distinguishes
Booleans from numbers even where Python's equality on containers does not.
"""

from __future__ import annotations

import json
import random
import shutil
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from factory_core.build_plan import BuildPlan, BuildStep, OracleLink
from factory_core.manifest import Ledger, LedgerEntry
from factory_core.provenance import IntentBackreference
from factory_runtime.resources import ResourceLedger, ResourceLedgerError

Baseline = dict[str, Any]
RUN_ID = "enamel"


def _open(run: Path) -> ResourceLedger:
    return ResourceLedger(run, RUN_ID, clock=lambda: 100)


def _append(
    ledger: ResourceLedger, status: str, baseline: Baseline, resource_id: str = "ground"
) -> str:
    return ledger.append(
        generation=1,
        resource_id=resource_id,
        resource_type="source-worktree",
        identifier=f"/offline/{resource_id}",
        creator_action="prepare",
        ownership="run-owned",
        baseline=baseline,
        disposition={},
        status=status,
        evidence_digests={},
        actor="fixture",
    )


def _planned_ledger(run: Path, original: Baseline, interleaved: bool) -> ResourceLedger:
    ledger = _open(run)
    _append(ledger, "planned", deepcopy(original))
    if interleaved:
        # A different resource at the head must not hide ground's baseline on reopening.
        _append(ledger, "planned", {"tint": False}, "accent")
        return _open(run)
    return ledger


def _baseline(seed: int, leaf: bool | int | float) -> Baseline:
    if seed == 0:
        return {"matte": leaf}
    if seed == 1:
        return {"finish": {"matte": leaf}}
    rng = random.Random(seed)
    layers: list[Any] = [None, {"matte": False}, 1]
    layers.insert(rng.randrange(4), leaf if seed < 4 else {"matte": leaf, "weight": 0})
    if seed < 4:
        return {"layers": layers}
    return {"batch": rng.randrange(100), "finish": {"coats": [True, layers], "gloss": False}}


@pytest.fixture(params=[*range(10), "boolean-flip", "array-swap"])
def change(request: pytest.FixtureRequest) -> tuple[Baseline, Baseline]:
    seed = request.param
    if seed == "boolean-flip":
        # An ordinary change exercises refusal and retry even on the unfixed ledger.
        return {"matte": True}, {"matte": False}
    if seed == "array-swap":
        # Even the same collection of types and values must stay at the same array positions.
        return {"coats": [True, 1]}, {"coats": [1, True]}
    before, after = (
        (True, 1),
        (False, 0),
        (True, 1),
        (False, 0),
        (True, 1),
        (False, 0),
        (1, True),
        (0, False),
        (True, 1.0),
        (False, -0.0),
    )[seed]
    return _baseline(seed, before), _baseline(seed, after)


def _stored_events(data: bytes) -> list[dict[str, Any]]:
    return [json.loads(line)["payload"]["resource"] for line in data.splitlines()]


def _assert_events(
    records: list[dict[str, Any]], expected: list[tuple[str, str, Baseline]]
) -> None:
    assert [(row["record_id"], row["status"]) for row in records] == [
        (record_id, status) for record_id, status, _ in expected
    ]
    for row, (record_id, _, baseline) in zip(records, expected, strict=True):
        assert row["resource_id"] == record_id.partition(".")[0]
        assert json.dumps(row["baseline"], sort_keys=True) == json.dumps(baseline, sort_keys=True)


@pytest.mark.parametrize("interleaved", [False, True], ids=["adjacent", "interleaved"])
def test_append_refuses_change_without_consuming_an_event(
    tmp_path: Path, change: tuple[Baseline, Baseline], interleaved: bool
) -> None:
    """Catch a silent substitution, a partial write or a skipped number on retry."""
    original, changed = change
    run = tmp_path / RUN_ID
    path = run / "resources.jsonl"
    ledger = _planned_ledger(run, original, interleaved)
    head = ledger.head()
    before = path.read_bytes()
    planned = [("ground.1", "planned", original)]
    if interleaved:
        planned.append(("accent.1", "planned", {"tint": False}))
    initial = ledger.records()
    _assert_events(initial, planned)
    history = json.dumps(initial, sort_keys=True)
    assert head == json.loads(before.splitlines()[-1])["entry_hash"]

    with pytest.raises(ResourceLedgerError, match="baseline"):
        _append(ledger, "active", changed)

    assert path.read_bytes() == before
    copy = shutil.copytree(run, tmp_path / "copy" / RUN_ID)
    for reader in (ledger, _open(run), _open(copy)):
        assert reader.head() == head
        assert json.dumps(reader.records(), sort_keys=True) == history
    assert path.read_bytes() == before

    next_head = _append(ledger, "active", deepcopy(original))
    assert next_head != head
    reopened = _open(run)
    assert reopened.head() == next_head
    expected = [*planned, ("ground.2", "active", original)]
    _assert_events(reopened.records(), expected)
    after = path.read_bytes()
    assert after.startswith(before)
    _assert_events(_stored_events(after), expected)
    assert (copy / "resources.jsonl").read_bytes() == before


def _existing_history(
    run: Path, original: Baseline, active: Baseline, *, interleaved: bool
) -> None:
    """Write legacy events through the public manifest API, independent of append validation."""
    ledger = _planned_ledger(run, original, interleaved)
    chain = Ledger(str(run / "resources.jsonl"))
    for planned in ledger.records():
        resource_id = planned["resource_id"]
        event = {**planned, "record_id": f"{resource_id}.2", "status": "active"}
        if resource_id == "ground":
            event["baseline"] = active
        chain.append(
            LedgerEntry(
                capability_id=RUN_ID,
                actor="fixture",
                created_at="100",
                from_state="planned",
                to_state="active",
                payload={"resource": event},
            )
        )
    intact, detail = chain.verify_chain()
    assert intact, detail


@pytest.mark.parametrize("interleaved", [False, True], ids=["adjacent", "interleaved"])
def test_reopen_refuses_the_offending_entry(
    tmp_path: Path, change: tuple[Baseline, Baseline], interleaved: bool
) -> None:
    """Catch a reader that trusts a valid chain, hides the bad event or repairs it on read."""
    run = tmp_path / RUN_ID
    _existing_history(run, *change, interleaved=interleaved)
    # The second ground event follows one or two plans in the zero-based manifest.
    position = 2 if interleaved else 1
    before = (run / "resources.jsonl").read_bytes()
    events = _stored_events(before)
    _assert_events(
        [events[0], events[position]],
        [("ground.1", "planned", change[0]), ("ground.2", "active", change[1])],
    )
    copy = shutil.copytree(run, tmp_path / "copy" / RUN_ID)
    for folder in (run, copy):
        reader = _open(folder)
        for read in (reader.records, reader.records, reader.latest):
            with pytest.raises(ResourceLedgerError, match="baseline") as error:
                read()
            message = str(error.value)
            assert f"entry {position}" in message or "ground.2" in message
            assert (folder / "resources.jsonl").read_bytes() == before


def test_reopen_accepts_reordered_keys_on_disk(tmp_path: Path) -> None:
    """Catch a reader comparing object insertion order even if the writer sorts keys."""
    original = {"layers": [{"gloss": False, "weight": 0}], "matte": True}
    reordered = {"matte": True, "layers": [{"weight": 0, "gloss": False}]}
    run = tmp_path / RUN_ID
    _existing_history(run, original, deepcopy(original), interleaved=False)
    path = run / "resources.jsonl"
    first, second = (json.loads(line) for line in path.read_bytes().splitlines())
    first["payload"]["resource"]["baseline"] = original
    second["payload"]["resource"]["baseline"] = reordered
    path.write_text(f"{json.dumps(first)}\n{json.dumps(second)}\n", encoding="utf-8")
    intact, detail = Ledger(str(path)).verify_chain()
    assert intact, detail

    before = path.read_bytes()
    reader = _open(run)
    _assert_events(
        reader.records(),
        [("ground.1", "planned", original), ("ground.2", "active", original)],
    )
    assert reader.head() == second["entry_hash"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("seed", range(10))
def test_unchanged_copies_and_reordered_keys_keep_resource_order(tmp_path: Path, seed: int) -> None:
    """Catch order-sensitive comparisons, shared mutable results and global event numbering."""
    run = tmp_path / RUN_ID
    ledger = _open(run)
    original = _baseline(seed, seed % 2 == 0)
    accent = {"coats": [{"gloss": False, "matte": True}, 0, 1, 1.0, -0.0], "shade": "blue"}
    reordered = {"shade": "blue", "coats": [{"matte": True, "gloss": False}, 0, 1, 1.0, -0.0]}
    _append(ledger, "planned", deepcopy(original))
    supplied = deepcopy(accent)
    _append(ledger, "planned", supplied, "accent")
    supplied["coats"][0]["gloss"] = 0
    _append(ledger, "active", deepcopy(original))
    head = _append(ledger, "active", reordered, "accent")

    expected = [
        ("ground.1", "planned", original),
        ("accent.1", "planned", accent),
        ("ground.2", "active", original),
        ("accent.2", "active", accent),
    ]
    before = (run / "resources.jsonl").read_bytes()
    _assert_events(_stored_events(before), expected)
    copy = shutil.copytree(run, tmp_path / "copy" / RUN_ID)
    for reader in (ledger, _open(run), _open(copy)):
        records = reader.records()
        _assert_events(records, expected)
        records[1]["baseline"]["coats"][0]["matte"] = 1
        _assert_events(reader.records(), expected)
        latest = reader.latest()
        assert list(latest) == ["ground", "accent"]
        assert [row["record_id"] for row in latest.values()] == ["ground.2", "accent.2"]
        assert reader.head() == head
    assert (run / "resources.jsonl").read_bytes() == before
    assert (copy / "resources.jsonl").read_bytes() == before


def test_plan_serialization_preserves_mixed_resource_values() -> None:
    """Catch a plan serializer that converts flags to numbers or sorts the resource array."""
    resources = [
        {"resource_id": "ground", "baseline": {"matte": True, "coats": [0, False]}},
        {"resource_id": "accent", "baseline": {"matte": 1, "coats": [False, 0]}},
    ]
    digest = "sha256:" + "a" * 64
    intent = IntentBackreference("spec", digest, "finish", digest)
    oracle = IntentBackreference("checks", digest, "coats", digest)
    step = BuildStep(
        step_id="coat",
        pattern_id="layer",
        pattern_digest=digest,
        configuration={"resources": deepcopy(resources)},
        intent_backreferences=(intent,),
    )
    plan = BuildPlan(
        plan_id="panel",
        version="1",
        run_id=RUN_ID,
        target_digest=digest,
        construction_mode="regenerate",
        max_build_attempts=1,
        build_input_digest=digest,
        pattern_catalog_digest=digest,
        phase_artifact_digests={
            "product-specification": digest,
            "architecture": digest,
            "operational-maturity": digest,
        },
        steps=(step,),
        oracle_links=(OracleLink(intent, oracle),),
    )
    (serialized,) = plan.body()["steps"]
    assert json.dumps(serialized["configuration"], sort_keys=True) == json.dumps(
        {"resources": resources}, sort_keys=True
    )
