"""U-chiron-2436-1 requires one use per exact source, even with incomplete inspection."""

import random
from hashlib import sha256
from typing import Any

import pytest

from factory_core.arch_diff import compare
from factory_core.arch_scan import scan

RULE = {
    "id": "no-husk",
    "kind": "forbidden-dependency",
    "from": ["beds/"],
    "to_packages": ["husk"],
}
POLICY = {"rules": [RULE], "revision": "1", "sha256": "0" * 64}
PEA, BEAN, POD, RYE = ("beds/pea.ts", "beds/bean.ts", "beds/pod.ts", "beds/rye.ts")
IMPORT = b'import "husk";\n'
GAP = b'import "./missing";\n'


def _compare(base: dict[str, bytes], head: dict[str, bytes]) -> dict[str, Any]:
    snapshots = {}
    inventories = {}
    for label, files in (("base", base), ("head", head)):
        inventory = {path: sha256(data).hexdigest() for path, data in files.items()}
        inventories[label] = inventory
        entries = {path: (oid, len(files[path])) for path, oid in inventory.items()}
        blobs = {oid: files[path] for path, oid in inventory.items()}
        snapshots[label] = scan(label, label, entries, blobs.items(), POLICY)
    return compare(snapshots, inventories, [RULE], policy_only=False)


def _check(report: dict[str, Any], *, partial: bool, unmatched: bool, count: int) -> None:
    status = "rename_ambiguous" if unmatched else "new"
    reason = "rename_ambiguous" if unmatched else None
    rows = report["differential"]
    assert len(rows) == 3
    actual = {}
    for row in rows:
        path = row["identity"]["source_path"]
        assert row["identity"] == {
            "source_path": path,
            "rule_id": "no-husk",
            "target": "package:husk",
            "edge_kind": "import",
        }
        assert row["renamed_to"] is None
        actual[path] = (
            row["status"],
            row["base_occurrences"],
            row["head_occurrences"],
            row["renamed_from"],
            row["reason"],
        )
    assert actual == {
        BEAN: ("inherited", 1, 1, None, None),
        POD: ("inherited", 1, 1, PEA, None),
        RYE: (status, 0, count, None, reason),
    }
    assert report["summary"] == {
        "inherited": 2,
        "new": int(not unmatched),
        "rename_ambiguous": int(unmatched),
        "worsened": 0,
        "resolved": 0,
        "coverage_lost": 0,
        "policy_introduced": 0,
        "policy_retired": 0,
    }
    coverage = [
        item["evidence"]["static_inspection"]
        for item in report["coverage_map"]
        if item["signal"] == "forbidden_dependency"
    ]
    assert coverage == ["partial" if partial or unmatched else "available"]


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize(("partial", "unmatched"), [(True, False), (False, False), (True, True)])
def test_exact_move_orders(seed: int, partial: bool, unmatched: bool) -> None:
    """Reusing pea hides rye, while discarding an unreadable third source overstates certainty."""
    rng = random.Random(seed)
    source = IMPORT + (GAP if partial else b"")
    count = 1 if seed == 0 else rng.randint(1, 5)
    extra = IMPORT * count + b"// rye\n"
    base = {PEA: source, BEAN: source}
    if unmatched:
        base["beds/oat.ts"] = b'"unfinished'
    batch = _compare(base, {BEAN: source, POD: source, RYE: extra})
    _check(batch, partial=partial, unmatched=unmatched, count=count)

    staged_base = dict(rng.sample(list(base.items()), len(base)))
    staged_head = staged_base.copy()
    changes = [(PEA, None), (POD, source), (RYE, extra)]
    if unmatched:
        changes.append(("beds/oat.ts", None))
    rng.shuffle(changes)
    for path, data in changes:
        if data is None:
            del staged_head[path]
        else:
            staged_head[path] = data
    assert _compare(staged_base, staged_head) == batch
