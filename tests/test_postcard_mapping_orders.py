"""U-chiron-3706-1 regression for read-only handoffs to validate_document.

The ticket supplies the two independent defects and their order. Check both
representations against that expectation so they cannot agree on a wrong answer.
"""

import hashlib
import json
import os
import subprocess
import sys
from collections import UserDict
from collections.abc import Callable, Mapping, MutableMapping
from copy import deepcopy
from pathlib import Path
from random import Random
from types import MappingProxyType
from typing import Any, cast

import pytest

from factory_runtime.schema import DocumentValidationError, load_schema, validate_document

PHASE = "phase-artifact"
BAD_VERSION = "  version: 0 is not of type 'string'"
Action = str | tuple[str, str | int] | tuple[str, int, str]


def _postcard(item_count: int = 1) -> dict[str, Any]:
    return {
        "artifact_id": "tray",
        "phase": "architecture",
        "version": "1",
        "source_digest": "sha256:" + "0" * 64,
        "human_ratifier": "paper",
        "validator_ratifier": "ink",
        "items": [
            {"item_id": str(7 + i), "canonical_statement": "Pine cones", "supersedes": []}
            for i in range(item_count)
        ],
    }


def _diagnostics(name: str, document: Mapping[str, Any]) -> list[str]:
    # A shallow dictionary copy still shares the caller's item list.
    before = deepcopy(list(document.items()))
    try:
        result = validate_document(name, document)
    except DocumentValidationError as failure:
        header, *errors = str(failure).split("\n")
        assert header == f"{name} validation failed:"
        assert errors
    else:
        assert result is None
        errors = []
    assert list(document.items()) == before
    return errors


@pytest.mark.parametrize("as_dict", [False, True], ids=["live-view", "dict-copy"])
def test_live_view_reports_both_defects_in_field_order(as_dict: bool) -> None:
    """The first validation after both edits must not stop at <root> or the first error."""
    record = _postcard()
    view = MappingProxyType(record)
    items = record["items"]
    item = items[0]
    item["canonical_statement"] = ""
    record["version"] = 0

    document = dict(view) if as_dict else view
    expected = ["  items/0/canonical_statement: '' should be non-empty", BAD_VERSION]
    assert _diagnostics(PHASE, document) == expected
    # Replacing either object with an equal copy would detach later edits.
    assert document["items"] is items
    assert items[0] is item

    # Both documents share the item. Only the live view sees the new version.
    item["canonical_statement"] = "Pine cones"
    record["version"] = "1"
    assert _diagnostics(PHASE, document) == ([BAD_VERSION] if as_dict else [])


def _actions(seed: int) -> list[Action]:
    # Reach both individual faults, simultaneous faults, and full repair in every run.
    opening: list[Action] = [
        "handoff",
        "load",
        "edit caption",
        ("canonical_statement", 0, ""),
        ("version", 0),
        "handoff",
        "retry",
        "copy",
        # Repeat the edit on a one-item record or introduce a second bad item.
        ("canonical_statement", -1, ""),
        ("canonical_statement", 0, "Pine cones"),
        ("canonical_statement", -1, "Pine cones"),
        ("version", "1"),
        "retry",
    ]
    return opening + Random(seed).choices(opening, k=50 - len(opening))


def _captions(schema: Mapping[str, Any]) -> tuple[str, str | None]:
    return schema["title"], schema["properties"]["version"].get("title")


def _expected_errors(record: dict[str, Any]) -> list[str]:
    # Each blank statement has its own location, before the version per the ticket.
    errors = [
        f"  items/{i}/canonical_statement: '' should be non-empty"
        for i, item in enumerate(record["items"])
        if item["canonical_statement"] == ""
    ]
    if record["version"] == 0:
        errors.append(BAD_VERSION)
    return errors


@pytest.mark.parametrize("seed", range(10))
def test_postcard_mapping_orders(seed: int) -> None:
    """Catch leaked schema edits, stale results on retries, and missing or reordered errors."""
    record = _postcard(item_count=1 + seed % 2)
    original = load_schema(PHASE)
    captions = _captions(original)
    history = []

    for step, action in enumerate(_actions(seed), start=1):
        match action:
            case "load":
                local = cast(MutableMapping[str, Any], load_schema(PHASE))
                assert _captions(local) == captions
            case "edit caption":
                edited = (f"Postcard {seed}/{step}", f"Print number {step}")
                local["title"], local["properties"]["version"]["title"] = edited
                assert _captions(original) == captions
                assert _captions(load_schema(PHASE)) == captions
                assert _captions(local) == edited
            case "handoff":
                view = MappingProxyType(record)
            case ("canonical_statement", index, statement):
                record["items"][index]["canonical_statement"] = statement
            case ("version", version):
                record["version"] = version
            case "copy":
                # Caller insertion order must not become diagnostic order.
                record = dict(reversed(record.items()))
                view = MappingProxyType(record)
            case "retry":
                _, _, previous, _ = history[-1]
                assert _diagnostics(PHASE, view) == previous, (step, action)
            case _:
                raise ValueError(f"Unknown postcard action {action!r}")

        expected = _expected_errors(record)
        handoff = _diagnostics(PHASE, view)
        copied = _diagnostics(PHASE, dict(view))
        assert copied == expected, (step, action)
        history.append((step, action, handoff, copied))

    # Exercise all 50 steps on the unfixed base and identify the first divergence.
    for step, action, handoff, copied in history:
        assert handoff == copied, (step, action)


def test_empty_view_reports_missing_fields() -> None:
    """An empty mapping still needs a diagnostic for every missing field."""
    empty: dict[str, Any] = {}
    copied = _diagnostics(PHASE, empty)
    # The phase-artifact schema requires every field of the ticket's example.
    missing = [f"  <root>: {key!r} is a required property" for key in _postcard()]
    assert sorted(copied) == sorted(missing)
    assert _diagnostics(PHASE, MappingProxyType(empty)) == copied


def test_empty_strings_keep_their_own_constraint_errors() -> None:
    """A blanket rewrite for empty strings would hide enum and digest failures."""
    record = _postcard()
    record["version"] = record["phase"] = record["source_digest"] = ""
    errors = _diagnostics(PHASE, record)
    # The phase enum and digest pattern constrain these fields. Only version has minLength.
    assert len(errors) == 3, errors
    phase, digest, version = errors
    assert phase.startswith("  phase: ") and "architecture" in phase
    assert digest.startswith("  source_digest: ") and "sha256:" in digest
    assert version == "  version: '' should be non-empty"
    assert _diagnostics(PHASE, MappingProxyType(record)) == errors


@pytest.mark.parametrize("wrap", [dict, MappingProxyType])
def test_normalization_stops_at_the_top_level(
    wrap: Callable[[dict[str, Any]], Mapping[str, Any]],
) -> None:
    """Recursively converting nested views would silently relax the item object check."""
    record = _postcard()
    item = MappingProxyType(record["items"][0])
    record["items"][0] = item
    record["version"] = 0
    document = wrap(record)

    with pytest.raises(DocumentValidationError) as failure:
        validate_document(PHASE, document)
    lines = str(failure.value).splitlines()
    assert len(lines) == 3, lines
    header, detail, version = lines
    assert header == f"{PHASE} validation failed:"
    assert detail.startswith("  items/0: ")
    assert detail.endswith("is not of type 'object'")
    assert version == BAD_VERSION
    assert document["items"][0] is item


@pytest.mark.parametrize("wrap", [dict, MappingProxyType, UserDict])
def test_other_mapping_uses_the_requested_schema(
    wrap: Callable[[dict[str, str]], Mapping[str, str]],
) -> None:
    """A proxy-only fix or a hard-coded phase schema would reject this role contract."""
    role = {
        "schema_version": "factory-role-contract/1",
        "compiler_version": "factory-role-contract-compiler/1",
        "role": "tester",
        "source_digest": "sha256:" + "1" * 64,
        "instructions_digest": "sha256:" + "2" * 64,
        "instructions": "Sort the postcards.",
    }
    document = wrap(role)
    assert _diagnostics("role-contract", document) == []
    wrong_schema = _diagnostics(PHASE, document)
    assert "  <root>: 'artifact_id' is a required property" in wrong_schema
    assert wrong_schema == _diagnostics(PHASE, role)

    role["instructions"] = ""
    assert _diagnostics("role-contract", wrap(role)) == ["  instructions: '' should be non-empty"]


@pytest.mark.parametrize("document", [list(_postcard().items()), None, 0, "tray"])
def test_non_objects_still_fail_at_the_root(document: Any) -> None:
    """Unconditional conversion would accept the list of pairs or crash on a scalar."""
    before = deepcopy(document)
    with pytest.raises(DocumentValidationError) as failure:
        validate_document(PHASE, document)
    assert document == before
    lines = str(failure.value).splitlines()
    assert len(lines) == 2, lines
    header, detail = lines
    assert header == f"{PHASE} validation failed:"
    assert detail.startswith("  <root>: ")
    assert detail.endswith("is not of type 'object'")


def _run_cli(path: Path, record: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    contents = (json.dumps(record, indent=2) + "\n").encode()
    path.write_bytes(contents)
    # A same-byte rewrite must be visible even on filesystems with coarse timestamps.
    os.utime(path, (0, 0))
    before = path.stat()
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-P",
            "-m",
            "factory_runtime.cli",
            "validate-document",
            "--schema",
            PHASE,
            "--input",
            str(path),
        ],
        cwd=path.parent,
        env={
            "PATH": os.defpath,
            "HOME": str(path.parent),
            "TMPDIR": str(path.parent),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == contents
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    return result


def test_cli_accepts_and_identifies_the_unchanged_postcard(tmp_path: Path) -> None:
    """Exit zero alone would miss a bogus success receipt or an edited input file."""
    path = tmp_path / "postcard.json"
    record = _postcard()
    result = _run_cli(path, record)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    receipt = json.loads(result.stdout)
    assert receipt["valid"] is True
    assert receipt["schema"] == PHASE
    assert receipt["input"] == str(path)
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    assert receipt["digest"] == "sha256:" + hashlib.sha256(canonical).hexdigest()


def test_cli_refuses_both_mistakes_without_writing_files(tmp_path: Path) -> None:
    """A parse error or a partial diagnostic must not pass as the requested refusal."""
    record = _postcard()
    record["items"][0]["canonical_statement"] = ""
    record["version"] = 0
    result = _run_cli(tmp_path / "postcard.json", record)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        f"factory: refused: {PHASE} validation failed:",
        "  items/0/canonical_statement: '' should be non-empty",
        BAD_VERSION,
    ]
