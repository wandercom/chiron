"""Read a compact index of retained Validator evidence; never grant acceptance or resume a seat."""

from __future__ import annotations

import datetime as dt
import errno
import hashlib
import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

_RUN_SCHEMA = "factory-harness/3"
_RUN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA = re.compile(r"[0-9a-f]{40}")
_ATTEMPT = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_MAX_RECORD = 128 * 1024
_MAX_JOURNAL = 4 * 1024 * 1024
# Match the retained readers in harness/orchestrator_channel.py and harness/lane_dialogue.py
# without importing the source-only harness into the distributed CLI.
_SOURCE_LIMITS = {
    "orchestrator/reports.jsonl": 128 * 1024 * 1024,
    "dialogue/journal.jsonl": 8 * 1024 * 1024,
}
_HASH_CHUNK = 64 * 1024
_MAX_ATTEMPTS = 64
_MAX_VALIDATION_ENTRIES = 256
_SOURCES = (
    "lifecycle-terminal.json",
    "validator-mode.json",
    "validator/inbox.jsonl",
    "validator/notices.jsonl",
    "orchestrator/reports.jsonl",
    "orchestrator/OUTSTANDING-WORK.md",
    "dialogue/journal.jsonl",
)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_Stamp = tuple[int, int, int, int, int, int]


def _stamp(info: os.stat_result) -> _Stamp:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _path_problem(
    parent: int | None, name: str | Path, label: str, error: OSError,
) -> ValueError:
    if error.errno == errno.ENOENT:
        return ValueError(f"missing retained {label}")
    if error.errno in {errno.ELOOP, errno.ENOTDIR}:
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except OSError:
            pass
        else:
            if stat.S_ISLNK(info.st_mode):
                return ValueError(f"retained {label} is a symlink; refusing to follow it")
    return ValueError(f"cannot read retained {label}: {error.strerror or type(error).__name__}")


@contextmanager
def _dir(parent: int, name: str, *, label: str | None = None) -> Iterator[int]:
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        raise
    except OSError as error:
        raise _path_problem(parent, name, label or name, error) from error
    try:
        yield fd
    finally:
        os.close(fd)


def _bytes(
    parent: int, name: str, limit: int, *, missing_ok: bool = False,
    stamps: dict[str, _Stamp] | None = None, entry: str = "", label: str | None = None,
) -> bytes | None:
    subject = label or name
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except FileNotFoundError as error:
        if missing_ok:
            return None
        raise _path_problem(parent, name, subject, error) from error
    except OSError as error:
        raise _path_problem(parent, name, subject, error) from error
    with os.fdopen(fd, "rb") as stream:
        a = os.fstat(stream.fileno())
        if not stat.S_ISREG(a.st_mode) or a.st_size > limit:
            raise ValueError(f"{subject} must be a bounded regular retained file")
        data = stream.read(limit + 1)
        b = os.fstat(stream.fileno())
    if len(data) != a.st_size or _stamp(a) != _stamp(b):
        raise ValueError(f"{subject} changed while reading; retry or use native resume")
    if stamps is not None:
        stamps[entry] = _stamp(b)
    return data


def _doc(data: bytes | None) -> dict[str, Any]:
    result = json.loads(data if data is not None else b"null")
    if not isinstance(result, dict):
        raise ValueError("expected an object in the retained Factory record")
    return result


def _source(
    parent: int, name: str, limit: int, *, label: str, stamp_only: bool,
) -> tuple[str | None, _Stamp]:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except FileNotFoundError:
        raise
    except OSError as error:
        raise _path_problem(parent, name, label, error) from error
    with os.fdopen(fd, "rb", buffering=0) as stream:
        info = os.fstat(stream.fileno())
        before = _stamp(info)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError(f"{label} must be a bounded regular retained file")
        if stamp_only:
            return None, before
        digest = hashlib.sha256()
        remaining = info.st_size
        last = b""
        while remaining:
            data = stream.read(min(_HASH_CHUNK, remaining))
            if not data:
                raise ValueError(f"{label} changed while reading; retry or use native resume")
            digest.update(data)
            last = data[-1:]
            remaining -= len(data)
        if stream.read(1) or _stamp(os.fstat(stream.fileno())) != before:
            raise ValueError(f"{label} changed while reading; retry or use native resume")
        if last and name.endswith(".jsonl") and last != b"\n":
            raise ValueError(f"incomplete retained {label}; read the native evidence instead")
        return "sha256:" + digest.hexdigest(), before


def _refs(root: int, *, stamp_only: bool = False) -> tuple[
    dict[str, str | None], dict[str, _Stamp | None]
]:
    refs: dict[str, str | None] = {}
    stamps: dict[str, _Stamp | None] = {}
    for path in _SOURCES:
        directory, _, name = path.rpartition("/")
        try:
            if not directory:
                refs[path], stamps[path] = _source(
                    root, name, _MAX_RECORD, label=path, stamp_only=stamp_only,
                )
            else:
                limit = _SOURCE_LIMITS.get(path, _MAX_JOURNAL)
                with _dir(root, directory, label=f"{directory} directory for {path}") as parent:
                    refs[path], stamps[path] = _source(
                        parent, name, limit, label=path, stamp_only=stamp_only,
                    )
        except FileNotFoundError:
            refs[path], stamps[path] = None, None
        except OSError as exc:
            raise ValueError(f"cannot read retained {path}: {exc.strerror}") from exc
    return refs, stamps


def _attempts(
    root: int, run: str, candidate: str, stamps: dict[str, _Stamp], *, stamps_only: bool = False,
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    try:
        os.stat("validation", dir_fd=root, follow_symlinks=False)
    except FileNotFoundError:
        return []
    with _dir(root, "validation") as parent:
        with os.scandir(parent) as entries:
            count = 0
            for i, entry in enumerate(entries):
                if i >= _MAX_VALIDATION_ENTRIES:
                    raise ValueError("too many validation directory entries; use the full record")
                if not _ATTEMPT.fullmatch(entry.name):
                    continue
                count += 1
                if count > _MAX_ATTEMPTS:
                    raise ValueError("too many validation attempts; use the full retained record")
                report = f"validation/{entry.name}"
                result_path = f"{report}/result.json"
                with _dir(parent, entry.name, label=report) as attempt:
                    if stamps_only:
                        try:
                            info = os.stat("result.json", dir_fd=attempt, follow_symlinks=False)
                        except OSError as error:
                            problem = _path_problem(attempt, "result.json", result_path, error)
                            raise problem from error
                        stamps[entry.name] = _stamp(info)
                        continue
                    raw = _bytes(attempt, "result.json", _MAX_RECORD, missing_ok=True,
                                 stamps=stamps, entry=entry.name, label=result_path)
                if raw is None:
                    raise ValueError(f"validation is incomplete: missing {result_path}")
                record = _doc(raw)
                if record.get("run") != run:
                    raise ValueError("retained validation names another run")
                materialized = record.get("candidate", {})
                if not isinstance(materialized, dict):
                    raise ValueError(f"invalid retained validation candidate in {result_path}")
                head = materialized.get("commit", record.get("requested_commit"))
                if head != candidate:
                    continue
                if record.get("acceptance") != "not-evaluated":
                    raise ValueError("unrecognized retained validation receipt")
                status, code = record.get("status"), record.get("exit_code")
                if not isinstance(status, str) or status not in {
                    "tests-passed", "tests-failed", "tests-timed-out",
                    "validation-failed", "validation-unavailable",
                    "command-not-found", "command-not-executable",
                } or type(code) is not int or (status == "tests-passed") != (code == 0):
                    raise ValueError("invalid retained validation outcome")
                finished = record.get("finished_at")
                try:
                    stamp = (
                        dt.datetime.fromisoformat(finished) if isinstance(finished, str) else None
                    )
                except ValueError:
                    stamp = None
                if stamp is None or stamp.tzinfo is None:
                    raise ValueError("retained validation has no completion time")
                found.append({
                    "result": f"{report}/result.json",
                    "output": f"{report}/output.log",
                    "receipt_digest": _digest(raw),
                    "materialized": bool(materialized),
                    "status": status,
                    "exit_code": code,
                    "finished_at": stamp.astimezone(dt.UTC).isoformat(),
                })
    return sorted(found, key=lambda record: (record["finished_at"], record["result"]))


def validator_context(
    runs: Path, run: str, candidate: str, *, expected_digest: str | None = None,
) -> dict[str, Any]:
    """Index exact-head mechanical results while pointing back to undecided raw evidence."""
    if not _SHA.fullmatch(candidate):
        raise ValueError("validator-context requires an exact 40-character candidate SHA")
    if expected_digest is not None and not _DIGEST.fullmatch(expected_digest):
        raise ValueError("invalid expected context digest")
    if not _RUN_NAME.fullmatch(run):
        raise ValueError("invalid run name")
    path = runs.resolve() / run
    try:
        root = os.open(path, _DIR_FLAGS)
    except OSError as error:
        raise _path_problem(None, path, f"run root {run}", error) from error
    try:
        meta_raw = _bytes(root, "harness.json", _MAX_RECORD)
        meta = _doc(meta_raw)
        task = _bytes(root, "TASK.md", _MAX_RECORD, missing_ok=True)
        if task is None:
            raise ValueError("validator-context requires a retained TASK.md")
        task_digest = _digest(task)
        base = meta.get("resolved_commit")
        if (
            meta.get("schema_version") != _RUN_SCHEMA or meta.get("run_id") != run
            or meta.get("task_digest") != task_digest
            or not isinstance(base, str) or not _SHA.fullmatch(base)
        ):
            raise ValueError("invalid retained task identity")
        tracked = _bytes(root, "lifecycle-pr.json", _MAX_RECORD, missing_ok=True)
        if tracked is None:
            raise ValueError("validator-context requires a retained tracked PR")
        if _doc(tracked).get("head") != candidate:
            raise ValueError("candidate does not match the retained tracked PR head")
        # The second snapshot detects movement while collecting. It is not a lock on GitHub
        # or later evidence and does not turn a digest into an authorization.
        refs, source_stamps = _refs(root)
        stamps: dict[str, _Stamp] = {}
        checked_stamps: dict[str, _Stamp] = {}
        attempts = _attempts(root, run, candidate, stamps)
        if not attempts:
            raise ValueError("no retained validation for this candidate; read the full evidence")
        _attempts(root, run, candidate, checked_stamps, stamps_only=True)
        if (
            checked_stamps != stamps or _refs(root, stamp_only=True)[1] != source_stamps
            or _bytes(root, "harness.json", _MAX_RECORD) != meta_raw
            or _bytes(root, "TASK.md", _MAX_RECORD) != task
            or _bytes(root, "lifecycle-pr.json", _MAX_RECORD) != tracked
        ):
            raise ValueError("retained evidence advanced; refresh the context before using it")
    finally:
        os.close(root)
    packet = {
        "schema": "factory-validator-context/1",
        "role": "validator",
        "run": run,
        "task": {"path": "TASK.md", "digest": task_digest, "base_commit": base},
        "tracked_candidate": candidate,
        "tracked_pr_digest": _digest(tracked),
        "validation": attempts,
        "raw_context": refs,
        "acceptance": "not-evaluated",
        "note": "Evidence index only. Verify the current PR head and read the raw task, "
        "inbox, dialogue and review before judging. Missing means not observed, not approved. "
        "Output log paths are pointers, not digests.",
    }
    digest = _digest(json.dumps(packet, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    if expected_digest is not None and digest != expected_digest:
        raise ValueError("retained context changed; read current evidence rather than reusing it")
    return {**packet, "digest": digest}
