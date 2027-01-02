"""S-chiron-451-1: empty findings cannot compensate for missing inspection."""

from typing import Any

from factory_core.arch_diff import compare


def _snapshot(partial: bool) -> dict[str, Any]:
    return {
        "findings": [],
        "scope": {
            "status": "partial" if partial else "conclusive",
            "partial": [{"path": "src/item.ts", "reason": "unparseable"}] if partial else [],
        },
    }


def _comparison(*, base_partial: bool, head_partial: bool) -> dict[str, Any]:
    snapshots = {"base": _snapshot(base_partial), "head": _snapshot(head_partial)}
    inventories = {"base": {"src/item.ts": "a" * 40}, "head": {"src/item.ts": "b" * 40}}
    return compare(snapshots, inventories, rules=[], policy_only=False)


def _static_inspection(report: dict[str, Any]) -> str:
    (entry,) = [row for row in report["coverage_map"] if row["signal"] == "forbidden_dependency"]
    return entry["evidence"]["static_inspection"]


def test_base_only_partial() -> None:
    """A complete head must not hide a gap in the base."""
    report = _comparison(base_partial=True, head_partial=False)
    assert _static_inspection(report) == "partial"


def test_head_only_partial() -> None:
    """A complete base must not hide a gap in the head."""
    report = _comparison(base_partial=False, head_partial=True)
    assert _static_inspection(report) == "partial"


def test_complete_snapshots() -> None:
    """Always reporting partial would understate complete inspection."""
    report = _comparison(base_partial=False, head_partial=False)
    assert _static_inspection(report) == "available"


def test_partial_files_warning() -> None:
    """Removing or rewording the missing-evidence warning breaks the contract."""
    report = _comparison(base_partial=True, head_partial=False)
    assert "Partial files cannot establish absence of violations." in report["limitations"]
