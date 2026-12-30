"""S-chiron-441-1 requires each identity mismatch to deny the budget for its own reason."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from harness.capacity_registry import Policy, Registry

HOST = "11111111-1111-4111-8111-111111111111"
GENERATION = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


@pytest.fixture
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


def test_matching_identity_returns_policy(registry: tuple[Registry, sqlite3.Connection]) -> None:
    bound, _ = registry
    with bound.transaction(preview=True) as (_, policy):
        assert policy == Policy(HOST, 2, 1.0, 0.5)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("PRAGMA user_version = 3", "registry requires a provisioned identity"),
        ("PRAGMA user_version = 5", "registry requires a provisioned identity"),
        ("UPDATE policy SET registry_file = '0:0'", "opened registry is not the bound file"),
        (
            "UPDATE policy SET registry_generation = 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'",
            "opened registry generation changed",
        ),
        (
            "UPDATE policy SET registry_generation = '33333333-3333-4333-8333-333333333333'",
            "opened registry generation changed",
        ),
        (
            "UPDATE policy SET host = '44444444-4444-4444-8444-444444444444'",
            "registry host or domain mismatch",
        ),
        ("UPDATE policy SET domain = 'shadow'", "registry host or domain mismatch"),
    ],
    ids=["older-schema", "newer-schema", "file", "noncanonical", "generation", "host", "domain"],
)
def test_identity_rejection(
    registry: tuple[Registry, sqlite3.Connection], change: str, message: str
) -> None:
    bound, db = registry
    db.execute(change)
    with pytest.raises(ValueError) as rejection, bound.transaction(preview=True):
        pytest.fail("A mismatched registry supplied a budget")
    assert str(rejection.value) == message
