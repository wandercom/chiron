"""Compare a saved test observation with independently supplied current evidence."""

import re
from dataclasses import dataclass, fields
from typing import Literal


@dataclass(frozen=True)
class BaseReceipt:
    base: str
    head: str
    tested_tree: str
    command: str
    count: int
    exit_code: int


def _complete(record: BaseReceipt) -> bool:
    ids = (record.base, record.head, record.tested_tree)
    return (
        all(
            type(oid) is str
            and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid)
            and oid.strip("0")
            for oid in ids
        )
        and len(record.base) == len(record.head) == len(record.tested_tree)
        and type(record.command) is str
        and bool(record.command.strip())
        and type(record.count) is int
        and record.count >= 0
        and type(record.exit_code) is int
    )


def freshness(saved: object, current: BaseReceipt) -> Literal["fresh", "stale", "unknown"]:
    """Compare a decoded JSON object to current facts. Freshness says nothing about success."""
    if type(saved) is not dict or type(current) is not BaseReceipt:
        return "unknown"
    if any(type(key) is not str for key in saved):
        return "unknown"
    expected = {field.name for field in fields(BaseReceipt)}
    if saved.keys() != expected or vars(current).keys() != expected:
        return "unknown"
    recorded = BaseReceipt(**saved)
    if not _complete(recorded) or not _complete(current):
        return "unknown"
    return "fresh" if recorded == current else "stale"
