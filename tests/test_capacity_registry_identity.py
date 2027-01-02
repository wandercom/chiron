"""Keep identity checks strict. A foreign budget can overcommit the bound host."""

import sqlite3
import unittest
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.capacity_registry import Policy, Registry

HOST = "11111111-1111-4111-8111-111111111111"
GENERATION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


@contextmanager
def registry(tmp_path: Path) -> Iterator[tuple[Registry, sqlite3.Connection]]:
    # A real file supplies the bound identity. Only the in-memory handle holds policy.
    path = tmp_path.resolve(strict=True) / "capacity.sqlite3"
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


class TestRegistryPlacement(unittest.TestCase):
    def test_matching_identity_returns_policy(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        direct = root / "storage"
        direct.mkdir(mode=0o700)
        # Exercise a symlink even on runners where TMPDIR is already canonical.
        alias = root / "alias"
        alias.symlink_to(direct.name, target_is_directory=True)
        for folder in (direct, alias):
            with self.subTest(folder=folder.name), registry(folder) as (bound, _):
                with bound.transaction(preview=True) as (_, policy):
                    self.assertEqual(policy, Policy(HOST, 2, 1.0, 0.5))


class TestRegistryIdentity(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.bound, self.db = self.enterContext(registry(Path(directory)))

    def assert_rejected(self, change: str, message: str) -> None:
        self.db.execute(change)
        self.assert_budget_denied(message)

    def assert_budget_denied(self, message: str) -> None:
        with self.assertRaises(ValueError) as rejection, self.bound.transaction(preview=True):
            self.fail("A mismatched registry supplied a budget")
        self.assertEqual(str(rejection.exception), message)

    def test_older_schema(self) -> None:
        self.assert_rejected("PRAGMA user_version = 3", "registry requires a provisioned identity")

    def test_newer_schema(self) -> None:
        self.assert_rejected("PRAGMA user_version = 5", "registry requires a provisioned identity")

    def test_lower_file_stamp(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET registry_file = '0:0'", "opened registry is not the bound file"
        )

    def test_noncanonical_generation(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET registry_generation = 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'",
            "opened registry generation changed",
        )

    def test_lower_generation(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET registry_generation = '33333333-3333-4333-8333-333333333333'",
            "opened registry generation changed",
        )

    def test_higher_host(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET host = '44444444-4444-4444-8444-444444444444'",
            "registry host or domain mismatch",
        )

    def test_synthetic_rejects_shadow(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET domain = 'shadow'", "registry host or domain mismatch"
        )

    def test_lower_host(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET host = '00000000-0000-4000-8000-000000000001'",
            "registry host or domain mismatch",
        )

    def test_matching_shadow_returns_policy(self) -> None:
        shadow = replace(self.bound, synthetic=False)
        self.db.execute("UPDATE policy SET domain = 'shadow'")
        with shadow.transaction(preview=True) as (_, policy):
            self.assertEqual(policy, Policy(HOST, 2, 1.0, 0.5))

    def test_shadow_rejects_synthetic(self) -> None:
        self.bound = replace(self.bound, synthetic=False)
        self.assert_budget_denied("registry host or domain mismatch")

    def test_higher_file_stamp(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET registry_file = registry_file || '0'",
            "opened registry is not the bound file",
        )

    def test_higher_generation(self) -> None:
        self.assert_rejected(
            "UPDATE policy SET registry_generation = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'",
            "opened registry generation changed",
        )
