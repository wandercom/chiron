"""Check only a caller-selected local receipt. Its digest carries no scanner authority."""

import json
import os
import re
import stat
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from factory_core.manifest import digest_obj
from factory_core.refactor_policy import document
from factory_runtime.state_admission import read_stable_regular_bytes

_MAX_BYTES = 8192
_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", re.ASCII)
_FIELDS = {"schema", "status", "evaluated_at", "requested_count", "entries", "manifest_sha256"}
_HASHES = {"source_sha256", "metadata_sha256", "span_sha256"}
_ENTRY = {"evidence_id", "node_id", "start_byte", "end_byte"} | _HASHES


@contextmanager
def _external_parent(repo: Path, directory: Path) -> Iterator[int]:
    """Reject every route through the checkout, including links that lead back out."""
    root = repo.lstat()
    if not stat.S_ISDIR(root.st_mode):
        raise ValueError
    # Resolving the whole path first would hide intermediate repository directories.
    # Bound link expansion and hold only the current directory between steps.
    pending = deque(directory.absolute().parts)
    budget = 256
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
    parent = None
    try:
        while pending:
            if len(pending) > budget:
                raise ValueError
            budget -= 1
            part = pending.popleft()
            info = os.stat(part, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                target = Path(os.readlink(part, dir_fd=parent))
                pending.extendleft(reversed(target.parts))
                continue
            if not stat.S_ISDIR(info.st_mode) or os.path.samestat(root, info):
                raise ValueError
            previous = parent
            parent = os.open(part, flags, dir_fd=previous)
            if previous is not None:
                os.close(previous)
            if not os.path.samestat(info, os.fstat(parent)):
                raise ValueError
        if parent is None:
            raise ValueError
        yield parent
    finally:
        if parent is not None:
            os.close(parent)


def _read(repo: Path, name: str) -> bytes:
    """Bind the stable reader to an external directory and its single-link regular file."""
    if len(name) > 4096:
        raise ValueError
    path = Path(name)
    with _external_parent(repo, path.parent) as parent_fd:
        info = os.lstat(name)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not 0 < info.st_size <= _MAX_BYTES + 1
        ):
            raise ValueError
        data = read_stable_regular_bytes(
            path.name, label="receipt", max_bytes=_MAX_BYTES + 1, dir_fd=parent_fd, expected=info
        )
    after = os.lstat(name)
    if (
        not os.path.samestat(info, after)
        or after.st_nlink != 1
        or info.st_ctime_ns != after.st_ctime_ns
    ):
        raise ValueError
    return data.removesuffix(b"\n")


def _frame(raw: bytes) -> dict[str, Any]:
    if len(raw) > _MAX_BYTES or not raw.isascii():
        raise ValueError
    # Limit recursion before decoding. Quoted delimiters are ordinary node ID data.
    quoted = escaped = False
    depth = 0
    for char in raw.decode("ascii"):
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char in "[{":
            depth += 1
            if depth > 3:  # manifest, entries array, entry
                raise ValueError
        elif not quoted and char in "]}":
            depth -= 1
    frame = document(raw)  # Reject duplicate keys at every level.
    wire = json.dumps(
        frame, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    if frame.keys() != _FIELDS or raw != wire.encode("utf-8"):
        raise ValueError
    return frame


def _utc(value: object) -> datetime:
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        raise ValueError
    return datetime.fromisoformat(value)


def _one(values: list[str] | None) -> str:
    if not values or len(values) != 1 or not values[0]:
        raise ValueError
    return values[0]


def _matches(entry: Any, expected: str) -> bool:
    if not isinstance(entry, dict) or entry.keys() != _ENTRY:
        return False
    start, end, node = entry["start_byte"], entry["end_byte"], entry["node_id"]
    return (
        entry["evidence_id"] == expected
        and isinstance(node, str)
        and bool(node.encode("utf-8"))  # Exclude empty strings and lone surrogate escapes.
        and type(start) is int
        and type(end) is int
        and 0 <= start < end
        and all(isinstance(entry[k], str) and _SHA256.fullmatch(entry[k]) for k in _HASHES)
    )


def _capture(repo: Path, options: dict[str, list[str]]) -> str:
    selected = options.get("--kindex-evidence-id", [])
    if (
        not 1 <= len(selected) <= 12
        or not all(_UUID.fullmatch(value) for value in selected)
        or len(set(selected)) != len(selected)
    ):
        raise ValueError
    window = None
    if "--kindex-as-of" in options or "--kindex-max-age-seconds" in options:
        as_of = _utc(_one(options.get("--kindex-as-of")))
        age = _one(options.get("--kindex-max-age-seconds"))
        if not re.fullmatch(r"[0-9]{1,5}", age) or int(age) > 86400:
            raise ValueError
        window = timedelta(seconds=int(age))

    frame = _frame(_read(repo, _one(options.get("--kindex-manifest"))))
    entries = frame["entries"]
    if (
        frame["schema"] != "kindex.selected_evidence_manifest/1"
        or frame["status"] != "complete"
        or type(frame["requested_count"]) is not int
        or frame["requested_count"] != len(selected)
        or not isinstance(entries, list)
        or len(entries) != len(selected)
        or not all(_matches(row, uid) for row, uid in zip(entries, sorted(selected), strict=True))
    ):
        raise ValueError
    evaluated = _utc(frame["evaluated_at"])
    # Only the producer timestamp must round-trip in native UTC form.
    if frame["evaluated_at"] != evaluated.isoformat().replace("+00:00", "Z"):
        raise ValueError
    if window is not None and not timedelta(0) <= as_of - evaluated <= window:
        raise ValueError
    claimed = frame.pop("manifest_sha256")
    digest = digest_obj(frame).removeprefix("sha256:")
    if claimed != digest:
        raise ValueError
    return digest


def kindex_context(repo: Path, options: dict[str, list[str]]) -> dict[str, str]:
    """Collapse every unavailable, incomplete or invalid observation to a single public shape."""
    try:
        digest = _capture(repo, options)
    except (OSError, ValueError, RuntimeError, TypeError, LookupError, OverflowError, MemoryError):
        return {"status": "unknown"}
    return {"status": "captured", "manifest_sha256": digest}
