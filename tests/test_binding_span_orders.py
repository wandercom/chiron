"""U-chiron-1686-1: editing a reported location affects only its occurrence."""

from __future__ import annotations

import hashlib
import json
from random import Random
from typing import Any

import pytest

from factory_core.arch_scan import scan
from tests.arch_scan_support import identity, occurrence, specifier_span

BOARDS = "bind/boards.ts"
FOLDS = "bind/folds.ts"
TARGET = "stock/linen.ts"
SHORT = "../stock/linen"
EXPLICIT = "../stock/linen.ts"
COMMIT = "a" * 40
TREE = "b" * 40
RULES = ("no-stock", "no-textiles")


def _source(specs: tuple[str, ...]) -> bytes:
    return "".join(f'import "{spec}";\n' for spec in specs).encode()


def _snapshot(
    sources: dict[str, tuple[str, ...]], rules: tuple[str, ...], seed: int
) -> dict[str, Any]:
    files = {path: _source(specs) for path, specs in sources.items()}
    files[TARGET] = b""
    entries = {}
    contents = {}
    for path, data in files.items():
        oid = hashlib.sha1(data).hexdigest()
        entries[path] = (oid, len(data))
        contents[oid] = data

    policy = {
        "schema": "factory-arch-policy/1",
        "revision": "r1",
        "rules": [
            {
                "id": name,
                "kind": "forbidden-dependency",
                "from": ["bind/"],
                "to": ["stock/"],
                "to_packages": [],
            }
            for name in rules
        ],
    }
    policy["sha256"] = hashlib.sha256(json.dumps(policy).encode()).hexdigest()
    rng = Random(seed)
    inventory = list(entries.items())
    blobs = list(contents.items())
    rng.shuffle(inventory)
    rng.shuffle(blobs)
    return scan(COMMIT, TREE, dict(inventory), iter(blobs), policy)


def _check_findings(
    snapshot: dict[str, Any], sources: dict[str, tuple[str, ...]], rules: tuple[str, ...]
) -> None:
    assert snapshot["scope"]["status"] == "conclusive"
    findings = snapshot["findings"]
    groups = [(rule, path) for rule in sorted(rules) for path in sorted(sources) if sources[path]]
    assert len(findings) == len(groups)
    for finding, (rule, path) in zip(findings, groups, strict=True):
        assert finding["identity"] == identity(
            rule_id=rule, source_path=path, target=f"path:{TARGET}", edge_kind="import"
        )
        data = _source(sources[path])
        assert finding["occurrences"] == [
            occurrence(
                commit=COMMIT,
                tree=TREE,
                blob=hashlib.sha1(data).hexdigest(),
                span=specifier_span(data, spec, occurrence=sources[path][:i].count(spec)),
                specifier=spec,
            )
            for i, spec in enumerate(sources[path])
        ]


def _check_edits(snapshot: dict[str, Any]) -> None:
    # JSON gives each expected location independent storage even on a broken scanner.
    expected = json.loads(json.dumps(snapshot["findings"]))
    for i, finding in enumerate(snapshot["findings"]):
        for j, item in enumerate(finding["occurrences"]):
            span = item["span"]
            original = span["line"]
            span["line"] = 7
            expected[i]["occurrences"][j]["span"]["line"] = 7
            assert snapshot["findings"] == expected, (i, j)
            span["line"] = original
            expected[i]["occurrences"][j]["span"]["line"] = original


@pytest.mark.parametrize(
    ("sources", "rules"),
    [
        pytest.param({BOARDS: (SHORT,), FOLDS: (SHORT,)}, RULES[:1], id="shared-blob"),
        pytest.param({BOARDS: (SHORT,)}, RULES, id="overlapping-rules"),
        pytest.param({BOARDS: (SHORT,), FOLDS: (EXPLICIT,)}, RULES[:1], id="spellings"),
        pytest.param({BOARDS: (SHORT, SHORT), FOLDS: ()}, RULES[:1], id="empty-source"),
    ],
)
def test_edit_one_location(
    sources: dict[str, tuple[str, ...]], rules: tuple[str, ...]
) -> None:
    """A leaked line edit, missing import or spurious empty-file finding fails."""
    snapshot = _snapshot(sources, rules, 0)
    _check_findings(snapshot, sources, rules)
    _check_edits(snapshot)


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4, 5, 6, 7, 8, 32])
def test_grouped_evidence_survives_input_order(seed: int) -> None:
    """Reject reordered or lost evidence and coupling even on later occurrences."""
    repeated = (SHORT, EXPLICIT, SHORT)
    sources = {
        BOARDS: repeated,
        FOLDS: repeated,
        "bind/roll.ts": (EXPLICIT,),
        "bind/empty.ts": (),
    }
    snapshot = _snapshot(sources, RULES, seed)
    _check_findings(snapshot, sources, RULES)
    assert snapshot == _snapshot(sources, RULES, 32 - seed)
    _check_edits(snapshot)
