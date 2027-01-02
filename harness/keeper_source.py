"""Serialize lease decisions beside the work file so independent homes share one owner."""

import fcntl
import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from harness import keeper_settings as defaults


def now() -> datetime:
    return datetime.now(UTC)


def stamp(time: datetime) -> str:
    """Display UTC seconds without rounding the clock used for lease decisions."""
    return time.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Refused(Exception):
    def __init__(self, reason: str, detail: dict | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail or {}


CAUSES = {
    "missing-file", "claims-unreadable", "service-unreachable",
    "another-serves-ledger", "unknown-account", "cannot-check",
}


class SourceUnavailable(Exception):
    """Only known operational codes can reach the event stream."""

    def __init__(self, message: str = "", *, cause: str = "invalid-file") -> None:
        super().__init__(message or cause)
        self.cause = cause if cause in CAUSES else "invalid-file"


def run_name(name: str) -> str:
    """Shorten a long name the same way everywhere. Its digest keeps two of them apart."""
    if len(name) <= defaults.MAX_WORKSTREAM_LENGTH:
        return name
    digest = hashlib.sha256(name.encode(errors="surrogatepass")).hexdigest()[
        : defaults.NAME_DIGEST_LENGTH
    ]
    return f"{name[: defaults.MAX_WORKSTREAM_LENGTH - len(digest) - 1]}-{digest}"


@dataclass(frozen=True)
class Task:
    id: str
    workstream: str
    title: str
    repo: Path
    goal: str
    approval: Mapping[str, str] | None
    specification_file: str
    specification_sha256: str
    handover_dir: Path
    handover_order: tuple[str, ...]
    completion: str | None = None
    # A digest of the terms as offered, so a claim can be refused if they moved since.
    revision: str | None = None
    # The name as given, where the run needs a shorter one. It is no part of the terms.
    full_name: str | None = field(default=None, repr=False)
    # Which revision of a ticket this is, where the source revises tickets.
    request: int | None = field(default=None, repr=False)
    # The receipt of that revision: the commit and the document that were approved.
    prepared: Mapping[str, Any] | None = field(default=None, repr=False)

    def named(self) -> "Task":
        """The same task under a name that every tool behind a run can carry."""
        name = run_name(self.workstream)
        if name == self.workstream:
            return self
        return replace(self, workstream=name, full_name=self.workstream)

    def packed(self) -> dict:
        """The whole offer as JSON, so work claimed from it can start after a restart."""
        paths = dict(repo=str(self.repo), handover_dir=str(self.handover_dir))
        return {**asdict(self), **paths}

    @classmethod
    def unpacked(cls, row: dict) -> "Task":
        return cls(
            **{
                **row,
                "repo": Path(row["repo"]),
                "handover_dir": Path(row["handover_dir"]),
                "handover_order": tuple(row["handover_order"]),
            }
        )


class WorkSource(Protocol):
    # Whether finishing takes receipts for the exact commit.
    receipts: bool
    # Which ledger this is, so that no task of another one is taken for this one's.
    identity: str

    def ready(self) -> list[Task]: ...
    def holder(self, task_id: str) -> str | None: ...
    def claim(
        self,
        task_id: str,
        worker: str,
        *,
        branch: str,
        lease_seconds: int,
        revision: str | None = None,
        keep: str | None = None,
    ) -> None: ...
    def beat(
        self,
        task_id: str,
        worker: str,
        *,
        note: str,
        waiting: bool = False,
        keep: str | None = None,
    ) -> int | None:
        """Renew a claim. Once kept for a run, it goes to nobody else until its worker has
        verified that this run stopped. An ended lease does not show that.

        The answer is the ticket's newer revision, if one waits for this claim to end."""
        ...

    def silent(self) -> list[dict[str, str]]:
        """Tasks kept by a worker whose lease ended: task, holder, run and since when."""
        ...

    def break_glass(self, task_id: str, *, run: str, by: str, why: str) -> None:
        """Give up a silent worker's claim although its run may still be going."""
        ...

    def release(
        self, task_id: str, worker: str, *, note: str, branch: str, stopped: str | None = None
    ) -> None:
        """Hand a task back. A kept claim needs the name of its run, verified as stopped."""
        ...

    def draft(self, task_id: str, worker: str, *, commit: str, link: str | None) -> None:
        """Say which commit the holder's work stands at. Saying it again changes nothing."""
        ...

    def done(
        self, task_id: str, worker: str, *, evidence: str, stopped: str | None = None,
        commit: str | None = None,
    ) -> None: ...


@contextmanager
def locked(path: Path, flags: int = fcntl.LOCK_EX) -> Iterator[None]:
    with path.open("a") as handle:
        fcntl.flock(handle, flags)
        yield


def save(path: Path, data: dict) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(json.dumps(data).encode())
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(handle.name, path)


def read(path: Path, default: dict | None = None) -> dict:
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        if default is None:
            raise
        return default


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise SourceUnavailable(cause="invalid-file")
    return value


def _strings(values: object) -> tuple[str, ...]:
    if not isinstance(values, list):
        raise SourceUnavailable(cause="invalid-file")
    return tuple(_text(v) for v in values)


def _task(row: dict, completion: str | None) -> tuple[Task, tuple[str, ...]]:
    spec = row["specification"]
    folder = row["handover"]
    approval = row.get("approval")
    if approval is not None and (
        not isinstance(approval, dict) or not all(isinstance(v, str) for v in approval.values())
    ):
        raise SourceUnavailable(cause="invalid-file")
    task = Task(
        _text(row["id"]),
        _text(row["workstream"]),
        _text(row["title"]),
        Path(_text(row["repo"])),
        _text(row["goal"]),
        approval,
        _text(spec["file"]),
        _text(spec["sha256"]),
        Path(_text(folder["dir"])),
        _strings(folder["order"]),
        _text(row["completion"]) if "completion" in row else completion,
    )
    after = _strings(row.get("after", []))
    revision = hashlib.sha256(repr((task, after)).encode()).hexdigest()
    return replace(task, revision=revision), after


class FileSource:
    receipts = False

    def __init__(self, path: Path, *, clock: Callable[[], datetime] = now) -> None:
        self.path = path.resolve()
        self.clock = clock
        self.records = self.path.with_name(self.path.name + defaults.CLAIMS_SUFFIX)
        self.identity = str(self.path)

    def _rows(self) -> dict[str, tuple[Task, tuple[str, ...]]]:
        """Decode every row before offering any work, including rows behind dependencies."""
        try:
            doc = read(self.path)
            if (
                not isinstance(doc, dict)
                or doc.get("schema") != "factory-keeper-tasks/1"
                or not isinstance(doc.get("tasks"), list)
            ):
                raise SourceUnavailable(cause="invalid-file")
            completion = _text(doc["completion"]) if "completion" in doc else None
            rows = {}
            for row in doc["tasks"]:
                task, after = _task(row, completion)
                if task.id in rows:
                    raise SourceUnavailable(cause="invalid-file")
                rows[task.id] = task, after
            return rows
        except FileNotFoundError as exc:
            raise SourceUnavailable(cause="missing-file") from exc
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            raise SourceUnavailable(cause="invalid-file") from exc

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[tuple[dict, dict, float]]:
        try:
            lock = self.records.with_suffix(defaults.CLAIMS_SUFFIX + ".lock")
            with locked(lock):
                rows = self._rows()
                # Once there was a claims file, a missing one is a loss and not an empty ledger.
                if not lock.stat().st_size:
                    if write and not self.records.exists():
                        save(self.records, {})
                    if self.records.exists():
                        lock.write_text("the claims file exists\n")
                records = read(self.records, None if lock.stat().st_size else {})
                if not isinstance(records, dict) or any(
                    not isinstance(record, dict) for record in records.values()
                ):
                    raise SourceUnavailable(cause="claims-unreadable")
                for record in records.values():
                    if isinstance(record.get("keep"), bool):  # From before runs had names.
                        record["keep"] = defaults.UNNAMED if record["keep"] else None
                yield rows, records, self.clock().timestamp()
                if write:
                    save(self.records, records)
        except FileNotFoundError as exc:
            # The tasks directory itself may have disappeared before lock acquisition.
            cause = "claims-unreadable" if self.path.exists() else "missing-file"
            raise SourceUnavailable(cause=cause) from exc
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            raise SourceUnavailable(cause="claims-unreadable") from exc

    @staticmethod
    def _check(rows, records, key):
        if key not in rows:
            raise Refused("unknown-task")
        if records.get(key, {}).get("evidence"):
            raise Refused("already-done")
        _, dependencies = rows[key]
        if any(not records.get(dep, {}).get("evidence") for dep in dependencies):
            raise Refused("waits-on-dependency")

    @staticmethod
    def _leased(record, time):
        return record.get("waiting") or record.get("keep") or record.get("until", 0) > time

    @staticmethod
    def _silent(record, time):
        return bool(record.get("keep") and not record.get("evidence") and record["until"] <= time)

    def silent(self) -> list[dict[str, str]]:
        with self._transaction(write=False) as (_, records, time):
            return [
                dict(
                    task=key,
                    holder=record["worker"],
                    run=record["keep"],
                    since=stamp(datetime.fromtimestamp(record["until"], UTC)),
                )
                for key, record in records.items()
                if self._silent(record, time)
            ]

    @staticmethod
    def _verified(record, stopped):
        """Accept the end of a claim only with a verified stop of the very run it is kept for."""
        kept = record.get("keep")
        if stopped and not kept:
            raise Refused("nothing-kept")
        if stopped != kept:
            raise Refused("stop-not-verified", {"run": kept})

    def break_glass(self, task_id: str, *, run: str, by: str, why: str) -> None:
        with self._transaction() as (rows, records, time):
            if task_id not in rows:
                raise Refused("unknown-task")
            record = records.get(task_id, {})
            if not record.get("keep"):
                raise Refused("nothing-kept")
            if not self._silent(record, time):
                raise Refused("held-by", {"holder": record["worker"]})
            self._verified(record, run)
            entry = dict(run=run, worker=record["worker"], by=by, why=why, may_overlap=True)
            entry["at"] = stamp(datetime.fromtimestamp(time, UTC))
            glass = [*record.get("break_glass", []), entry]
            records[task_id] = dict(note=why, branch=record["branch"], break_glass=glass)

    def holder(self, task_id: str) -> str | None:
        """Read ownership without turning a liveness check into a lease refresh."""
        with self._transaction(write=False) as (rows, records, time):
            if task_id not in rows:
                raise Refused("unknown-task")
            record = records.get(task_id, {})
            if record.get("evidence") or not self._leased(record, time):
                return None
            return record["worker"]

    def ready(self) -> list[Task]:
        with self._transaction(write=False) as (rows, records, time):
            result = []
            for key, (task, _) in rows.items():
                try:
                    self._check(rows, records, key)
                except Refused:
                    continue
                if not self._leased(records.get(key, {}), time):
                    result.append(task)
            return result

    def claim(
        self,
        task_id: str,
        worker: str,
        *,
        branch: str,
        lease_seconds: int,
        revision: str | None = None,
        keep: str | None = None,
    ) -> None:
        with self._transaction() as (rows, records, time):
            self._check(rows, records, task_id)
            if revision and revision != rows[task_id][0].revision:
                raise Refused("offer-changed")
            record = records.get(task_id, {})
            if record.get("keep") and record["worker"] == worker:
                self._verified(record, keep or record["keep"])
                record.update(waiting=False, lease=lease_seconds, until=time + lease_seconds)
                return
            if self._leased(record, time) and record["worker"] != worker:
                raise Refused("held-by", {"holder": record["worker"]})
            records[task_id] = dict(
                worker=worker,
                branch=branch,
                note="",
                lease=lease_seconds,
                until=time + lease_seconds,
                keep=keep,
                break_glass=record.get("break_glass", []),
            )

    @contextmanager
    def _owned(self, key, worker, *, leaving=False):
        with self._transaction() as (rows, records, time):
            record = records.get(key, {})
            # Work can be handed back whatever became of the task's row since it was claimed.
            if not leaving or record.get("evidence"):
                self._check(rows, records, key)
            if record.get("worker") != worker:
                if record.get("worker"):
                    raise Refused("held-by", {"holder": record["worker"]})
                raise Refused("not-holder")
            yield record, time

    def beat(
        self,
        task_id: str,
        worker: str,
        *,
        note: str,
        waiting: bool = False,
        keep: str | None = None,
    ) -> None:
        with self._owned(task_id, worker) as (record, time):
            if not self._leased(record, time):
                raise Refused("not-holder")
            if keep and record.get("keep"):
                self._verified(record, keep)
            record.update(note=note, waiting=waiting, until=time + record["lease"])
            record["keep"] = keep or record.get("keep")

    def release(
        self, task_id: str, worker: str, *, note: str, branch: str, stopped: str | None = None
    ) -> None:
        with self._owned(task_id, worker, leaving=True) as (record, _):
            self._verified(record, stopped)
            glass = record.get("break_glass", [])
            record.clear()
            record.update(note=note, branch=branch, stopped=stopped, break_glass=glass)

    def draft(self, task_id: str, worker: str, *, commit: str, link: str | None) -> None:
        """The file keeps no receipts. The run's record names its pull request."""

    def done(
        self, task_id: str, worker: str, *, evidence: str, stopped: str | None = None,
        commit: str | None = None,
    ) -> None:
        with self._owned(task_id, worker) as (record, time):
            self._verified(record, stopped)
            self._require_current_lease(record, time)
            record.update(evidence=evidence)

    def _require_current_lease(self, record: dict, time: float) -> None:
        """The claims file can still name the worker after its lease lapses."""
        if not self._leased(record, time):
            raise Refused("not-holder")
