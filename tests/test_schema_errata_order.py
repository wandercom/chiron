"""Regression for U-chiron-3766-1.

The ticket gives the mode diagnostic verbatim. The runner-projection/1 schema
requires both the document headings and the file fields. Walking the files in
their current order gives the expected report without sorting diagnostic paths.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factory_runtime.schema import DocumentValidationError, validate_document

DIGEST = "sha256:" + "0" * 64


def _projection(count: int = 11) -> dict[str, Any]:
    return {
        "schema_version": "factory-runner-projection/1",
        "run_id": "glider",
        "generation": 1,
        "role": "tester",
        "target_state_digest": DIGEST,
        "resolved_commit": "1" * 40,
        "resolved_tree": "2" * 40,
        "projection_manifest_digest": DIGEST,
        "projection_receipt_digest": DIGEST,
        "files": [
            {
                "relative_path": f"rib-{i}.txt",
                "mode": 420,
                "content_digest": DIGEST,
                "content_base64": "",
            }
            for i in range(count)
        ],
    }


def _mode_error(index: int, value: str = "42O") -> str:
    return f"files/{index}/mode: {value!r} is not of type 'integer'"


def _report(*issues: str, schema: str = "runner-projection") -> str:
    return f"{schema} validation failed:\n  " + "\n  ".join(issues)


def _diagnostics(document: dict[str, Any], schema: str = "runner-projection") -> str | None:
    # Unsorted JSON also detects in-place reordering of nested object members.
    original = json.dumps(document)
    try:
        result = validate_document(schema, document)
    except DocumentValidationError as error:
        assert type(error) is DocumentValidationError
        report = str(error)
    else:
        assert result is None
        report = None
    assert document == json.loads(original)
    assert json.dumps(document) == original
    return report


@pytest.mark.parametrize("last", [9, 10])
def test_mode_errors_stay_in_row_order_across_ten(last: int) -> None:
    """Removing a valid row before the last defect must never reverse the two errors."""
    document = _projection()
    rows = document["files"]
    rows[2]["mode"] = rows[10]["mode"] = "42O"
    if last == 9:
        del rows[9]
    assert _diagnostics(document) == _report(_mode_error(2), _mode_error(last))


@pytest.mark.parametrize(
    "headings,columns",
    [
        (("run_id", "role"), ("relative_path", "mode")),
        (("role", "run_id"), ("mode", "relative_path")),
    ],
    ids=["forward", "backward"],
)
def test_missing_headings_at_the_same_path_use_message_order(
    headings: tuple[str, str], columns: tuple[str, str]
) -> None:
    """Schema declaration order would put run_id before role and relative_path before mode."""
    document = _projection()
    row = document["files"][2]
    del document[headings[0]], row[columns[0]]
    assert _diagnostics(document) == _report(
        f"<root>: '{headings[0]}' is a required property",
        f"files/2: '{columns[0]}' is a required property",
    )

    del document[headings[1]], row[columns[1]]
    row["content_base64"] = 7
    assert _diagnostics(document) == _report(
        "<root>: 'role' is a required property",
        "<root>: 'run_id' is a required property",
        "files/2: 'mode' is a required property",
        "files/2: 'relative_path' is a required property",
        "files/2/content_base64: 7 is not of type 'string'",
    )


def test_equivalent_member_orders_preserve_every_diagnostic() -> None:
    """A traversal-order report would put generation first or lose the within-row ordering."""
    document = _projection(101)
    document["generation"] = "one"
    rows = document["files"]
    rows[2].update(relative_path=5, mode="42O", content_base64=8)
    rows[10]["relative_path"] = 3
    rows[99]["mode"] = "420"
    rows[100]["mode"] = "001"
    reordered = dict(reversed(document.items()))
    reordered["files"] = [dict(reversed(row.items())) for row in rows]
    expected = _report(
        "files/2/content_base64: 8 is not of type 'string'",
        _mode_error(2),
        "files/2/relative_path: 5 is not of type 'string'",
        "files/10/relative_path: 3 is not of type 'string'",
        _mode_error(99, "420"),
        _mode_error(100, "001"),
        "generation: 'one' is not of type 'integer'",
    )
    assert _diagnostics(document) == _diagnostics(reordered) == expected


def test_each_index_of_a_nested_array_is_numeric() -> None:
    """Sorting only the first index still reverses errors inside supersedes."""
    document = {
        "artifact_id": "glider",
        "phase": "architecture",
        "version": "2",
        "source_digest": DIGEST,
        "human_ratifier": "review",
        "validator_ratifier": "validation",
        "items": [
            {
                "item_id": f"rib-{i}",
                "canonical_statement": "Each rib supports the wing.",
                "supersedes": list(range(11, 0, -1)),
            }
            for i in range(11)
        ],
    }
    # phase-artifact requires an object for each reference, so all 121 integers fail.
    issues = [
        f"items/{i}/supersedes/{j}: {11 - j} is not of type 'object'"
        for i in range(11)
        for j in range(11)
    ]
    assert _diagnostics(document, "phase-artifact") == _report(*issues, schema="phase-artifact")


def test_digit_strings_in_an_object_remain_text() -> None:
    """resource-record/1 allows arbitrary evidence names. Parsing '2' as an index reverses them."""
    document = {
        "schema_version": "factory-resource-record/1",
        "record_id": "entry-1",
        "run_id": "glider",
        "generation": 1,
        "resource_id": "wing",
        "resource_type": "branch",
        "identifier": "span",
        "creator_action": "assemble",
        "ownership": "run-owned",
        "baseline": {},
        "disposition": {},
        "status": "planned",
        "evidence_digests": {"2": 1, "10": 2},
        "actor": "tester",
        "created_at": 1,
    }
    assert _diagnostics(document, "resource-record") == _report(
        "evidence_digests/10: 2 is not of type 'string'",
        "evidence_digests/2: 1 is not of type 'string'",
        schema="resource-record",
    )


@pytest.mark.parametrize("seed", range(10))
def test_report_follows_each_edit_and_move(seed: int) -> None:
    """Stale positions, missing errors and sorting row numbers as text all break the walk."""
    rng = random.Random(seed)
    document = _projection(24)
    rows = document["files"]
    rows[0]["mode"], rows[-1]["mode"] = 0, 4095
    assert _diagnostics(document) is None
    reports = []
    expected = []
    for step in range(50):
        index = rng.randrange(len(rows))
        action = rng.choice(("damage", "omit", "repair", "move", "shuffle"))
        if action == "damage":
            rows[index]["mode"] = f"bad-{step}"
        elif action == "omit":
            rows[index].pop("mode", None)
        elif action == "repair":
            rows[index]["mode"] = 420
        elif action == "move":
            rows.insert(rng.randrange(len(rows)), rows.pop(index))
        else:
            rng.shuffle(rows)

        issues = []
        for position, row in enumerate(rows):
            if "mode" not in row:
                issues.append(f"files/{position}: 'mode' is a required property")
            elif isinstance(row["mode"], str):
                issues.append(_mode_error(position, row["mode"]))
        expected.append(_report(*issues) if issues else None)
        reports.append(_diagnostics(document))
    assert reports == expected, f"{seed=}"


@pytest.mark.parametrize("valid", [True, False], ids=["valid", "invalid"])
def test_validate_document_cli_reports_without_writes(tmp_path: Path, valid: bool) -> None:
    """A wrong exit, misplaced output or modified input breaks the command contract."""
    document = _projection()
    if not valid:
        document["files"][2]["mode"] = document["files"][10]["mode"] = "42O"
    path = tmp_path / "projection.json"
    original = json.dumps(document).encode()
    path.write_bytes(original)
    original_mtime = path.stat().st_mtime_ns
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-P",
            "-m",
            "factory_runtime.cli",
            "validate-document",
            "--schema",
            "runner-projection",
            "--input",
            str(path),
        ],
        cwd=tmp_path,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == original
    assert path.stat().st_mtime_ns == original_mtime
    if valid:
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        response = json.loads(result.stdout)
        assert response["valid"] is True
        assert response["schema"] == "runner-projection"
        assert response["input"] == str(path)
        canonical = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
        assert response["digest"] == "sha256:" + hashlib.sha256(canonical).hexdigest()
    else:
        assert result.returncode == 2, result.stderr
        assert result.stdout == ""
        expected = _report(_mode_error(2), _mode_error(10))
        assert result.stderr == f"factory: refused: {expected}\n"
