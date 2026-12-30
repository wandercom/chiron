"""S-chiron-441-1 requires each identity mismatch to deny the budget for its own reason."""

import sqlite3
import unittest
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.capacity_registry import Policy, Registry

HOST = "11111111-1111-4111-8111-111111111111"
GENERATION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


@contextmanager
def registry(tmp_path: Path) -> Iterator[tuple[Registry, sqlite3.Connection]]:
    # A real file supplies the bound identity. Only the in-memory handle holds policy.
    path = tmp_path / "capacity.sqlite3"
    path.touch(mode=0o600)
    stat = path.stat()
    stamp = f"{stat.st_dev}:{stat.st_ino}"

    class MemoryRegistry(Registry):
        @contextmanager
        def connect(self, *, preview: bool = False) -> Iterator[sqlite3.Connection]:
            yield db

    bound = MemoryRegistry(path, HOST, True, stat.st_dev, stat.st_ino, GENERATION)
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            PRAGMA user_version = 4;
            CREATE TABLE policy (
                id INTEGER PRIMARY KEY, domain TEXT, host TEXT, units INTEGER,
                load_limit REAL, max_age REAL, registry_file TEXT, registry_generation TEXT
            );
        """)
        db.execute(
            "INSERT INTO policy VALUES (1, 'synthetic', ?, 2, 1.0, 0.5, ?, ?)",
            (HOST, stamp, GENERATION),
        )
        yield bound, db


class TestRegistryIdentity(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.bound, self.db = self.enterContext(registry(Path(directory)))

    def test_matching_identity_returns_policy(self) -> None:
        with self.bound.transaction(preview=True) as (_, policy):
            self.assertEqual(policy, Policy(HOST, 2, 1.0, 0.5))

    def assert_rejected(self, change: str, message: str) -> None:
        self.db.execute(change)
        with self.assertRaises(ValueError) as rejection, self.bound.transaction(preview=True):
            self.fail("A mismatched registry supplied a budget")
        self.assertEqual(str(rejection.exception), message)

    def test_older_schema(self) -> None:
        self.assert_rejected("PRAGMA user_version = 3", "registry requires a provisioned identity")

    def test_newer_schema(self) -> None:
        self.assert_rejected("PRAGMA user_version = 5", "registry requires a provisioned identity")

    def test_file_stamp(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET registry_file = '0:0'", "opened registry is not the bound file"
        )

    def test_noncanonical_generation(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET registry_generation = 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'",
            "opened registry generation changed",
        )

    def test_changed_generation(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET registry_generation = '33333333-3333-4333-8333-333333333333'",
            "opened registry generation changed",
        )

    def test_host(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET host = '44444444-4444-4444-8444-444444444444'",
            "registry host or domain mismatch",
        )

    def test_domain(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET domain = 'shadow'", "registry host or domain mismatch"
        )
