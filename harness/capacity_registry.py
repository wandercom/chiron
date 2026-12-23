"""One owner-provisioned SQLite authority, independent of checkout or runs directory.

Only offline simulations can create or mutate a registry. Missing, replaced, linked,
insecure, wrong-host or wrong-domain registries never become fresh empty budgets.
"""

from __future__ import annotations

import os
import pwd
import re
import sqlite3
import stat
import uuid
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from harness.capacity_pressure import finite, generation
from harness.capacity_scope import Binding, digest

SCHEMA = """
CREATE TABLE policy (
    id INTEGER PRIMARY KEY CHECK(id=1), domain TEXT NOT NULL, host TEXT NOT NULL,
    units INTEGER NOT NULL, load_limit REAL NOT NULL, max_age REAL NOT NULL,
    cancel_digest TEXT
);
CREATE TABLE grants (
    run TEXT PRIMARY KEY NOT NULL, attempt TEXT UNIQUE NOT NULL, weight INTEGER NOT NULL,
    priority TEXT NOT NULL CHECK(priority IN ('regular','unity'))
);
CREATE TABLE leases (
    run TEXT PRIMARY KEY NOT NULL, socket TEXT UNIQUE NOT NULL, host TEXT NOT NULL,
    boot TEXT NOT NULL, attempt TEXT UNIQUE NOT NULL, scope TEXT UNIQUE NOT NULL,
    revision INTEGER NOT NULL, weight INTEGER NOT NULL CHECK(weight>0),
    state TEXT NOT NULL CHECK(state IN ('reserved','live','held','retired')),
    detail TEXT NOT NULL
);
CREATE TABLE registrations (
    scope TEXT NOT NULL, revision INTEGER NOT NULL, journal TEXT NOT NULL,
    PRIMARY KEY(scope,revision)
);
CREATE TABLE interest (
    attempt TEXT PRIMARY KEY NOT NULL, run TEXT NOT NULL, host TEXT NOT NULL,
    boot TEXT NOT NULL, weight INTEGER NOT NULL, opened REAL NOT NULL, until REAL NOT NULL,
    cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0,1))
);
CREATE INDEX pending ON interest(host,boot,until) WHERE cancelled=0;
PRAGMA user_version=2;
"""


def cancel_digest(host: str, key: uuid.UUID) -> str:
    """Separate synthetic owner capability. An assignment ID is public to its caller."""
    if type(key) is not uuid.UUID or key.version != 4:
        raise ValueError("invalid cancellation capability")
    return digest("factory-capacity/cancel/1", host, str(key))


class RegistryBusy(sqlite3.OperationalError):
    """Only contention while acquiring the transaction, before any admission work."""


@dataclass(frozen=True)
class Policy:
    host: str
    units: int
    load_limit: float
    max_age: float

    def __post_init__(self) -> None:
        if (generation(self.host) != self.host or type(self.units) is not int or self.units <= 0
                or not finite(self.load_limit) or self.load_limit <= 0
                or not finite(self.max_age) or self.max_age <= 0):
            raise ValueError("invalid host policy")

    def check_grant(self, key: str, weight: int, priority: str) -> None:
        if (not re.fullmatch("[0-9a-f]{64}", key) or type(weight) is not int
                or not 0 < weight <= self.units or priority not in ("unity", "regular")):
            raise ValueError("invalid or unschedulable host grant")


def _private(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    kind = stat.S_ISDIR(info.st_mode) if directory else (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    if (not kind or info.st_uid != os.geteuid() or info.st_mode & 0o077
            or path.resolve(strict=True) != path):
        raise ValueError("registry requires private owner-only, unlinked storage")
    return info


def _outside_checkout(folder: Path) -> None:
    _private(folder, directory=True)
    if (folder.is_relative_to(Path(__file__).resolve().parents[1])
            or any(os.path.lexists(parent / ".git") for parent in (folder, *folder.parents))):
        raise ValueError("registry inside a checkout")


@dataclass(frozen=True)
class Registry:
    path: Path
    host: str
    synthetic: bool
    device: int
    inode: int

    @classmethod
    def _bind(cls, folder: Path, host: str, synthetic: bool) -> Registry:
        _outside_checkout(folder)
        path = folder / "capacity.sqlite3"
        info = _private(path)
        return cls(path, generation(host), synthetic, info.st_dev, info.st_ino)

    @classmethod
    def shadow(cls) -> Registry:
        # No HOME, cwd, clone, run input or environment-selected registry.
        home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
        folder = home / ".local/state/factory/capacity"
        _outside_checkout(folder)
        authority = folder / "host-id"
        if _private(authority).st_size > 64:
            raise ValueError("invalid host ID")
        return cls._bind(folder, authority.read_text(encoding="ascii").strip(), False)

    @classmethod
    def simulate(cls, folder: Path, policy: Policy, grants: Mapping[Binding, tuple[int, str]],
                 *, cancel_key: uuid.UUID | None = None) -> Registry:
        """Provision a fresh private drill, never discover or initialize a host policy."""
        _outside_checkout(folder)
        guard = cancel_digest(policy.host, cancel_key) if cancel_key is not None else None
        rows = []
        for run, (weight, priority) in grants.items():
            if folder.is_relative_to(run.repository):
                raise ValueError("registry inside target")
            policy.check_grant(run.key, weight, priority)
            rows.append((run.key, str(uuid.uuid4()), weight, priority))
        path = folder / "capacity.sqlite3"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        registry = cls._bind(folder, policy.host, True)
        with registry.connect() as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO policy VALUES (1,'synthetic',?,?,?,?,?)",
                       (policy.host, policy.units, policy.load_limit, policy.max_age, guard))
            db.executemany("INSERT INTO grants VALUES (?,?,?,?)", rows)
            db.commit()
        return registry

    @contextmanager
    def connect(self, *, preview: bool = False) -> Iterator[sqlite3.Connection]:
        _outside_checkout(self.path.parent)
        info = _private(self.path)
        if (info.st_dev, info.st_ino) != (self.device, self.inode):
            raise ValueError("registry replaced")
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = self.path.with_name(self.path.name + suffix)
            try:
                _private(sidecar)
            except FileNotFoundError:
                continue
            if suffix != "-journal":
                raise ValueError("unsupported registry sidecar")
        mode = "rw" if self.synthetic and not preview else "ro"
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True,
                                     isolation_level=None, timeout=0)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ValueError("unsupported registry journal mode")
            if mode == "rw":
                db.execute("PRAGMA synchronous=EXTRA")
                db.execute("PRAGMA fullfsync=ON")
            yield db

    @contextmanager
    def transaction(self, *, preview: bool = False) -> Iterator[tuple[sqlite3.Connection, Policy]]:
        acquired = False
        try:
            with self.connect(preview=preview) as db:
                db.execute("BEGIN IMMEDIATE" if self.synthetic and not preview else "BEGIN")
                acquired = True
                if db.execute("PRAGMA user_version").fetchone()[0] != 2:
                    raise ValueError("unknown capacity registry")
                row = db.execute("SELECT * FROM policy WHERE id=1").fetchone()
                if (not row or row["host"] != self.host
                        or row["domain"] != ("synthetic" if self.synthetic else "shadow")):
                    raise ValueError("registry host or domain mismatch")
                yield db, Policy(self.host, row["units"], row["load_limit"], row["max_age"])
                db.commit()  # close rolls back even on an interrupted commit
        except sqlite3.OperationalError as error:
            if not acquired and getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                raise RegistryBusy("host registry busy") from error
            raise
