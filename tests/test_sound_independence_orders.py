"""U-chiron-1588-1: only string IDs can back an isolated strongest-tier claim."""

from dataclasses import replace
from random import Random
from typing import Any

import pytest

from factory_core.evidence import EvidenceIntegrity
from factory_core.independence import (
    AgentIdentity,
    IndependenceRecord,
    StructuralModeRecord,
    verify_independence,
)
from factory_core.manifest import digest_obj


def _isolated() -> dict[str, Any]:
    mode = StructuralModeRecord(mode="isolated", decision_package_note="Separate contexts.")
    body = mode.authority_body()
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    return IndependenceRecord(
        agents=(
            AgentIdentity("coder", "family-a", "1", "directive-a"),
            AgentIdentity("tester", "family-b", "1", "directive-b"),
            AgentIdentity("validator", "family-c", "1", "directive-c"),
        ),
        shared_context=False,
        channel_open=False,
        structural_mode=replace(mode, mutation_evidence=evidence),
        claimed_tier="strongest",
        mechanism_ids=("wave",),
    ).to_dict()


def _check(record: IndependenceRecord, expected_ids: tuple[str, ...]) -> None:
    report = verify_independence(record)
    assert report.claimed_tier == "strongest"
    assert report.derived_tier == ("strongest" if expected_ids else "stronger")
    assert report.satisfied is bool(expected_ids)
    expected_issues = () if expected_ids else ("independence-tier-overclaimed:strongest:stronger",)
    assert report.integrity_issues == expected_issues
    assert record.mechanism_ids == expected_ids
    restored = IndependenceRecord.from_dict(record.to_dict())
    assert restored.mechanism_ids == expected_ids
    assert verify_independence(restored).to_dict() == report.to_dict()


def test_null_cannot_back_strongest() -> None:
    raw = _isolated()
    raw["mechanism_ids"] = [None]
    _check(IndependenceRecord.from_dict(raw), ())


def test_valid_mechanism_supports_strongest() -> None:
    _check(IndependenceRecord.from_dict(_isolated()), ("wave",))


def test_omitted_mechanisms_expose_overclaim() -> None:
    raw = _isolated()
    del raw["mechanism_ids"]
    _check(IndependenceRecord.from_dict(raw), ())


def test_shared_label_cannot_transfer_backing_between_catalogs() -> None:
    left = {"sample": IndependenceRecord.from_dict(_isolated())}
    right = {"sample": IndependenceRecord.from_dict(_isolated())}
    before = verify_independence(right["sample"]).to_dict()
    left["sample"] = IndependenceRecord.from_dict({**_isolated(), "mechanism_ids": []})
    _check(left["sample"], ())
    _check(right["sample"], ("wave",))
    assert verify_independence(right["sample"]).to_dict() == before


@pytest.mark.parametrize("seed", range(10))
def test_edits_and_retries_cannot_reuse_stale_evidence(seed: int) -> None:
    rng = Random(seed)
    # Filtering after conversion would also discard a genuine "none" identifier.
    mixed: list[object] = ["none", "pulse"]
    for value in (None, True, 0, 1.5, {"id": "wave"}, None):
        mixed.insert(rng.randrange(len(mixed) + 1), value)
    edits: list[tuple[list[object], tuple[str, ...]]] = [
        ([None], ()),
        ([None, None], ()),
        (mixed, ("none", "pulse")),
        ([], ()),
        ([False, 7, {}, ["wave"]], ()),
        ([None, " Wave ", 3, "Pulse", None], ("wave", "pulse")),
        (["None"], ("none",)),
    ]
    rng.shuffle(edits)
    catalogs = [{"sample": IndependenceRecord.from_dict(_isolated())} for _ in range(2)]
    expected: list[tuple[str, ...]] = [("wave",), ("wave",)]
    for values, ids in edits:
        target = rng.randrange(2)
        raw = _isolated()
        raw["mechanism_ids"] = values
        expected[target] = ids
        for _ in range(2):
            catalogs[target]["sample"] = IndependenceRecord.from_dict(raw)
            for catalog, wanted in zip(catalogs, expected, strict=True):
                _check(catalog["sample"], wanted)

    for index in range(2):
        catalogs[index]["sample"] = IndependenceRecord.from_dict(_isolated())
        expected[index] = ("wave",)
        for catalog, wanted in zip(catalogs, expected, strict=True):
            _check(catalog["sample"], wanted)
