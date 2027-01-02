"""Report logical archive payload accounting from explicitly supplied metadata only."""

from __future__ import annotations

import json
import sys
from typing import Any

CATEGORIES = (
    "repository-metadata", "versioned-source", "generated-artifact",
    "test-log", "other-evidence", "other",
)
RETENTION = ("retain", "review-needed", "unknown")
MAX_ENTRIES = 10_000
MAX_BYTES = 2**63 - 1
MAX_INPUT = 256 * 1024


def _shape(value: Any, fields: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("invalid payload metadata")
    return value


def _totals(sizes: list[int | None]) -> dict[str, int | None]:
    known = sum(size for size in sizes if size is not None)
    missing = sum(size is None for size in sizes)
    return {
        "entries": len(sizes),
        "unknown_size_entries": missing,
        "known_logical_bytes": known,
        "logical_bytes": None if missing else known,
    }


def report(raw: Any) -> dict[str, Any]:
    """Summarize declared logical sizes; never inspect, archive or delete any path."""
    data = _shape(raw, {"entries"})
    entries = data["entries"]
    if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
        raise ValueError("invalid payload metadata")
    ids: set[int] = set()
    sizes: list[int | None] = []
    by_category: dict[str, list[int | None]] = {name: [] for name in CATEGORIES}
    by_retention: dict[str, list[int | None]] = {name: [] for name in RETENTION}
    matrix: dict[str, dict[str, list[int | None]]] = {
        category: {name: [] for name in RETENTION} for category in CATEGORIES
    }
    for raw_entry in entries:
        entry = _shape(raw_entry, {"id", "category", "logical_bytes", "retention"})
        identity, category, size, retention = (
            entry["id"], entry["category"], entry["logical_bytes"], entry["retention"]
        )
        if type(identity) is not int or not 0 <= identity <= MAX_BYTES or identity in ids:
            raise ValueError("invalid payload identity")
        if not isinstance(category, str) or category not in CATEGORIES:
            raise ValueError("invalid payload category")
        if not isinstance(retention, str) or retention not in RETENTION:
            raise ValueError("invalid retention description")
        if size is not None and (type(size) is not int or not 0 <= size <= MAX_BYTES):
            raise ValueError("invalid payload size")
        ids.add(identity)
        sizes.append(size)
        by_category[category].append(size)
        by_retention[retention].append(size)
        matrix[category][retention].append(size)
    return {
        "schema": "factory-archive-payload/1",
        "coverage": "supplied-logical-payload-metadata-only",
        "total": _totals(sizes),
        "by_category": {name: _totals(values) for name, values in by_category.items()},
        "by_declared_retention": {name: _totals(values) for name, values in by_retention.items()},
        "by_category_and_declared_retention": {
            category: {name: _totals(values) for name, values in rows.items()}
            for category, rows in matrix.items()
        },
        "actual_disk_bytes": None,
        "archive_bytes": None,
        "reclaimable_bytes": None,
    }


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    decoded: dict[str, Any] = {}
    for key, value in pairs:
        if key in decoded:
            raise ValueError("duplicate metadata field")
        decoded[key] = value
    return decoded


def main() -> int:
    if sys.argv[1:]:
        return 64
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError("payload metadata too large")
        print(json.dumps(report(json.loads(raw, object_pairs_hook=_unique_keys)), sort_keys=True))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        print("factory archive payload: metadata unavailable", file=sys.stderr)
        return 65
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
