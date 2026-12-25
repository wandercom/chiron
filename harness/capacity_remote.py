"""Durable remote-job dispatch accounting, separate from allocation and reporting authority."""

from __future__ import annotations

import os
import re
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from harness.capacity_pressure import finite, generation
from harness.capacity_registry import _outside_checkout, _private
from harness.capacity_scope import Lease, digest

_SCHEMA = """
CREATE TABLE pool (
    host TEXT NOT NULL, boot TEXT NOT NULL, units INTEGER NOT NULL,
    timeout REAL NOT NULL, stamp TEXT NOT NULL, instance TEXT NOT NULL
);
CREATE TABLE jobs (
    key TEXT PRIMARY KEY, run TEXT UNIQUE NOT NULL, attempt TEXT UNIQUE NOT NULL,
    scope TEXT UNIQUE NOT NULL, weight INTEGER NOT NULL CHECK(weight>0),
    state TEXT NOT NULL CHECK(state IN ('unknown','queued','running','exited')),
    reason TEXT NOT NULL,
    job_id TEXT UNIQUE, seq INTEGER, receipt_digest TEXT, receipt_state TEXT,
    conflict_seq INTEGER NOT NULL DEFAULT 0 CHECK(conflict_seq>=0),
    exit_code INTEGER, cancel_requested INTEGER NOT NULL DEFAULT 0
        CHECK(cancel_requested IN (0,1))
);
PRAGMA user_version=2;
"""


class RemoteError(ValueError):
    """A journal or assignment cannot be safely used; effect retry is not implied."""


@dataclass(frozen=True)
class Assignment:
    lease: Lease
    weight: int
    work_digest: str

    def __post_init__(self) -> None:
        if (type(self.lease) is not Lease or type(self.weight) is not int
                or self.weight <= 0 or not isinstance(self.work_digest, str)
                or not re.fullmatch("[0-9a-f]{64}", self.work_digest)):
            raise RemoteError("invalid remote assignment")

    @property
    def key(self) -> str:
        return digest("factory-remote-job/1", asdict(self.lease), self.weight, self.work_digest)


@dataclass(frozen=True)
class Receipt:
    key: str
    job_id: str
    seq: int
    state: str
    exit_code: int | None = None

    def __post_init__(self) -> None:
        if (not isinstance(self.key, str) or not re.fullmatch("[0-9a-f]{64}", self.key)
                or not isinstance(self.job_id, str)
                or not re.fullmatch("[A-Za-z0-9_.:-]{1,128}", self.job_id)
                or type(self.seq) is not int or not 0 < self.seq <= 2**63 - 1
                or self.state not in ("queued", "running", "exited")
                or (self.state == "exited" and (
                    type(self.exit_code) is not int or not 0 <= self.exit_code <= 255))
                or (self.state != "exited" and self.exit_code is not None)):
            raise RemoteError("invalid remote receipt")

    @property
    def content_digest(self) -> str:
        return digest("factory-remote-receipt/1", asdict(self))


class Transport(Protocol):
    """Trusted provider adapter; IO deadline enforcement and receipt origin are its duties."""

    def launch(self, assignment: Assignment, key: str, *, timeout_s: float) -> Receipt: ...
    def observe(self, assignment: Assignment, key: str, job_id: str | None, *,
                timeout_s: float) -> Receipt: ...
    def cancel(self, assignment: Assignment, key: str, job_id: str, *,
               timeout_s: float) -> Receipt: ...


@dataclass(frozen=True)
class _Pool:
    host: str
    boot: str
    max_units: int
    timeout_s: float

    def __post_init__(self) -> None:
        if (generation(self.host) != self.host or generation(self.boot) != self.boot
                or type(self.max_units) is not int or not 0 < self.max_units <= 10000
                or not finite(self.timeout_s) or not 0 < self.timeout_s <= 30):
            raise RemoteError("invalid remote pool")


@dataclass(frozen=True)
class RemoteScheduler:
    """One owner-provisioned journal per pool; no provider credentials or grants are stored."""

    path: Path
    _pool: _Pool
    _stamp: str
    _instance: str
    _transport: Transport
    _admission: Callable[[Assignment], bool]

    @classmethod
    def provision(cls, folder: Path, *, host: str, boot: str, max_units: int,
                  timeout_s: float, transport: Transport,
                  admission: Callable[[Assignment], bool]) -> RemoteScheduler:
        pool = _Pool(host, boot, max_units, timeout_s)
        path = folder / "remote-dispatch.sqlite3"
        try:
            _outside_checkout(folder)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                info = os.fstat(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            raise RemoteError("remote journal provision refused") from exc
        stamp = f"{info.st_dev}:{info.st_ino}"
        result = cls(path, pool, stamp, str(uuid.uuid4()), transport, admission)
        with result._connection() as db:
            db.executescript(_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO pool VALUES (?,?,?,?,?,?)", (
                host, boot, max_units, timeout_s, stamp, result._instance,
            ))
            result._verify(db)
            db.commit()
        return result

    @classmethod
    def open(cls, folder: Path, *, host: str, boot: str, max_units: int,
             timeout_s: float, transport: Transport,
             admission: Callable[[Assignment], bool]) -> RemoteScheduler:
        pool = _Pool(host, boot, max_units, timeout_s)
        path = folder / "remote-dispatch.sqlite3"
        try:
            _outside_checkout(folder)
            info = _private(path)
        except OSError as exc:
            raise RemoteError("remote journal open refused") from exc
        candidate = cls(path, pool, f"{info.st_dev}:{info.st_ino}", "", transport, admission)
        with candidate._connection(readonly=True) as db:
            row = db.execute("SELECT instance FROM pool").fetchone()
            if row is None:
                raise RemoteError("missing remote pool")
            result = cls(path, pool, candidate._stamp, generation(row[0]), transport, admission)
            result._verify(db)
        return result

    def _bound(self) -> None:
        info = _private(self.path)
        if self._stamp != f"{info.st_dev}:{info.st_ino}":
            raise RemoteError("remote journal replaced")

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            _outside_checkout(self.path.parent)
            self._bound()
            for suffix in ("-journal", "-wal", "-shm"):
                try:
                    _private(self.path.with_name(self.path.name + suffix))
                except FileNotFoundError:
                    continue
                if suffix != "-journal":
                    raise RemoteError("unsupported remote journal sidecar")
            # SQLite may need to roll back a genuine hot journal before even
            # reading the pool stamp. Keep mode=rw for that engine recovery
            # in the existing checked file; never manipulate its rollback sidecar ourselves.
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                                         isolation_level=None, timeout=0)) as db:
                self._bound()
                db.row_factory = sqlite3.Row
                # Setting synchronous can itself read/recover a hot rollback
                # journal. Set the connection-local fullfsync flag first.
                db.execute("PRAGMA fullfsync=ON")
                fullfsync = db.execute("PRAGMA fullfsync").fetchone()
                if fullfsync is None or len(fullfsync) != 1 or fullfsync[0] != 1:
                    raise RemoteError("remote journal fullfsync unavailable")
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=EXTRA")
                if readonly:
                    db.execute("PRAGMA query_only=ON")
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise RemoteError("unsupported remote journal mode")
                self._bound()
                yield db
        except (OSError, sqlite3.Error) as exc:
            raise RemoteError("remote journal unavailable; reconcile before effect retry") from exc

    def _verify(self, db: sqlite3.Connection) -> None:
        self._bound()
        row = db.execute("SELECT * FROM pool").fetchall()
        expected = (self._pool.host, self._pool.boot, self._pool.max_units,
                    self._pool.timeout_s, self._stamp, self._instance)
        if (db.execute("PRAGMA user_version").fetchone()[0] != 2
                or len(row) != 1 or tuple(row[0]) != expected):
            raise RemoteError("remote pool binding changed")

    @contextmanager
    def _transaction(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        with self._connection(readonly=readonly) as db:
            db.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            self._verify(db)
            yield db
            self._verify(db)
            db.commit()

    def _check(self, assignment: Assignment) -> None:
        if (type(assignment) is not Assignment or assignment.lease.host != self._pool.host
                or assignment.lease.boot != self._pool.boot
                or assignment.weight > self._pool.max_units):
            raise RemoteError("assignment outside remote pool")

    def _allowed(self, assignment: Assignment) -> bool:
        try:
            return self._admission(assignment) is True
        except Exception:
            return False

    def _used(self, db: sqlite3.Connection) -> int:
        return int(db.execute(
            "SELECT COALESCE(SUM(weight),0) FROM jobs WHERE state!='exited'"
        ).fetchone()[0])

    def _row(self, db: sqlite3.Connection, assignment: Assignment) -> sqlite3.Row | None:
        row = db.execute("SELECT * FROM jobs WHERE key=?", (assignment.key,)).fetchone()
        if row is None:
            lease = assignment.lease
            other = db.execute("SELECT 1 FROM jobs WHERE run=? OR attempt=? OR scope=?",
                               (lease.run, lease.attempt, lease.scope)).fetchone()
            if other is not None:
                raise RemoteError("remote assignment identity already retained")
        return row

    def _projection(self, db: sqlite3.Connection, assignment: Assignment,
                    row: sqlite3.Row | None, *, reason: str = "not-assigned",
                    state: str = "refused") -> dict[str, Any]:
        used = self._used(db)
        return {
            "key": assignment.key, **asdict(assignment.lease),
            "weight": assignment.weight, "work_digest": assignment.work_digest,
            "state": row["state"] if row else state,
            "reason": row["reason"] if row else reason,
            "job_id": row["job_id"] if row else None,
            "seq": row["seq"] if row else None,
            "receipt_digest": row["receipt_digest"] if row else None,
            "exit_code": row["exit_code"] if row and row["state"] == "exited" else None,
            "cancel_requested": bool(row and row["cancel_requested"]),
            "charged_units": assignment.weight if row and row["state"] != "exited" else 0,
            "pool_used": used, "pool_limit": self._pool.max_units,
            "source": "observed", "execution": "remote", "validator_accepted": False,
        }

    def status(self, assignment: Assignment) -> dict[str, Any]:
        self._check(assignment)
        with self._transaction(readonly=True) as db:
            return self._projection(db, assignment, self._row(db, assignment))

    def submit(self, assignment: Assignment) -> dict[str, Any]:
        self._check(assignment)
        prior = self.status(assignment)
        if prior["charged_units"] or prior["state"] == "exited":
            return prior
        allowed = self._allowed(assignment)
        with self._transaction() as db:
            row = self._row(db, assignment)
            if row:
                return self._projection(db, assignment, row)
            if not allowed:
                return self._projection(db, assignment, None, reason="admission-refused")
            if self._used(db) + assignment.weight > self._pool.max_units:
                return self._projection(db, assignment, None, state="deferred", reason="capacity")
            lease = assignment.lease
            db.execute(
                "INSERT INTO jobs(key,run,attempt,scope,weight,state,reason) VALUES "
                "(?,?,?,?,?,'unknown','launch-intent')",
                (assignment.key, lease.run, lease.attempt, lease.scope, assignment.weight),
            )
        return self._call(assignment, "launch", None)

    def poll(self, assignment: Assignment) -> dict[str, Any]:
        prior = self.status(assignment)
        if prior["state"] in ("refused", "exited"):
            return prior
        return self._call(assignment, "observe", prior["job_id"])

    def cancel(self, assignment: Assignment) -> dict[str, Any]:
        prior = self.status(assignment)
        if prior["state"] in ("refused", "exited") or prior["cancel_requested"]:
            return prior
        if prior["job_id"] is None:
            return {**prior, "reason": "cancel-job-unknown"}
        if not self._allowed(assignment):
            return {**prior, "reason": "cancel-admission-refused"}
        with self._transaction() as db:
            row = self._row(db, assignment)
            if (row is None or row["state"] == "exited" or row["cancel_requested"]
                    or row["job_id"] != prior["job_id"]):
                return self._projection(db, assignment, row)
            db.execute("UPDATE jobs SET cancel_requested=1 WHERE key=?", (assignment.key,))
        return self._call(assignment, "cancel", prior["job_id"])

    def _call(self, assignment: Assignment, action: str, job_id: str | None) -> dict[str, Any]:
        try:
            timeout = self._pool.timeout_s
            if action == "launch":
                receipt = self._transport.launch(assignment, assignment.key, timeout_s=timeout)
            elif action == "observe":
                receipt = self._transport.observe(assignment, assignment.key, job_id,
                                                  timeout_s=timeout)
            else:
                if job_id is None:
                    raise RemoteError("remote job ID unavailable")
                receipt = self._transport.cancel(assignment, assignment.key, job_id,
                                                 timeout_s=timeout)
        except Exception:
            receipt = None
        with self._transaction() as db:
            row = self._row(db, assignment)
            if row is None:
                raise RemoteError("durable remote launch intent missing")
            self._apply(db, assignment, row, receipt)
            return self._projection(db, assignment, self._row(db, assignment))

    def _apply(self, db: sqlite3.Connection, assignment: Assignment, row: sqlite3.Row,
               receipt: Receipt | None) -> None:
        if row["state"] == "exited":
            return
        bound = self._bound_receipt(db, assignment, row, receipt)
        if not bound or receipt is None or not self._valid_receipt(row, receipt):
            # Preserve accepted evidence separately from the sequence of a
            # contradictory observation of this exact known job. A foreign or
            # malformed receipt cannot poison its sequence namespace.
            conflict = receipt.seq if bound and receipt is not None and row["job_id"] else 0
            db.execute(
                "UPDATE jobs SET state='unknown',reason='observation-unverified',"
                "conflict_seq=MAX(conflict_seq,?) WHERE key=?",
                (conflict, assignment.key),
            )
            return
        db.execute(
            "UPDATE jobs SET state=?,reason='receipt-observed',job_id=?,seq=?,"
            "receipt_digest=?,receipt_state=?,exit_code=? WHERE key=?",
            (receipt.state, receipt.job_id, receipt.seq, receipt.content_digest, receipt.state,
             receipt.exit_code, assignment.key),
        )

    def _bound_receipt(self, db: sqlite3.Connection, assignment: Assignment, row: sqlite3.Row,
                       receipt: Receipt | None) -> bool:
        if type(receipt) is not Receipt or receipt.key != assignment.key:
            return False
        if row["job_id"] is not None and receipt.job_id != row["job_id"]:
            return False
        if db.execute("SELECT 1 FROM jobs WHERE job_id=? AND key!=?",
                      (receipt.job_id, assignment.key)).fetchone():
            return False
        return True

    def _valid_receipt(self, row: sqlite3.Row, receipt: Receipt) -> bool:
        if receipt.seq <= row["conflict_seq"]:
            return False
        if row["seq"] is None:
            return True
        if receipt.seq < row["seq"]:
            return False
        if receipt.seq == row["seq"]:
            return receipt.content_digest == row["receipt_digest"]
        return not (row["receipt_state"] == "running" and receipt.state == "queued")
