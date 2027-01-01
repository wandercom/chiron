"""U-chiron-3706-1 regression for read-only handoffs to validate_document.

The ticket supplies the two independent defects and their order. Check both
representations against that expectation so they cannot agree on a wrong answer.
"""

from collections import UserDict
from collections.abc import Callable, Mapping, MutableMapping
from copy import deepcopy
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
    with pytest.raises(DocumentValidationError) as failure:
        validate_document(PHASE, document)
    header, detail = str(failure.value).splitlines()
    assert header == f"{PHASE} validation failed:"
    assert detail.startswith("  <root>: ")
    assert detail.endswith("is not of type 'object'")
