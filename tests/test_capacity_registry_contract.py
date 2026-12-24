"""Regression authority: only the provisioned owner registry supplies a budget."""

import shutil
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from harness.capacity_registry import Policy, Registry


def _fresh(root: Path, name: str, host: str, units: int) -> Registry:
    folder = root.resolve() / name
    folder.mkdir(mode=0o700)
    return Registry.simulate(folder, Policy(host, units, 1.0, 0.5), {})


def _units(bound: Registry) -> int:
    with bound.transaction(preview=True) as (_, policy):
        return policy.units


def test_opened_handle_must_supply_the_bound_registry_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = str(uuid.uuid4())
    original = _fresh(tmp_path, "original", host, 2)
    foreign = _fresh(tmp_path, "foreign", host, 3)
    shim = sqlite3.connect

    def unrelated_connection(database: str, **kwargs: Any) -> sqlite3.Connection:
        # Observation seam only: no registry path is changed, and the alternate
        # handle is a synthetic read-only connection owned by this test.
        assert kwargs["uri"] is True and database.endswith("?mode=ro")
        return shim(foreign.path.as_uri() + "?mode=ro", **kwargs)

    with monkeypatch.context() as injected:
        injected.setattr(sqlite3, "connect", unrelated_connection)
        with pytest.raises((ValueError, OSError, sqlite3.Error)):
            _units(original)
    assert _units(original) == 2


def test_a_raw_registry_copy_is_not_new_owner_provisioning(tmp_path: Path) -> None:
    host = str(uuid.uuid4())
    successor = _fresh(tmp_path, "successor", host, 3)
    duplicate = tmp_path.resolve() / "copied"
    duplicate.mkdir(mode=0o700)
    dest = duplicate / successor.path.name
    shutil.copy2(successor.path, dest)
    assert dest.read_bytes() == successor.path.read_bytes()
    with pytest.raises((ValueError, OSError, sqlite3.Error)):
        _units(Registry._bind(duplicate, host, True))


def test_fresh_provisioning_can_be_explicitly_bound_after_rotation(tmp_path: Path) -> None:
    host = str(uuid.uuid4())
    old = _fresh(tmp_path, "prior", host, 2)
    successor = _fresh(tmp_path, "successor", host, 3)
    successor.path.replace(old.path)
    with pytest.raises((ValueError, OSError, sqlite3.Error)):
        _units(old)
    assert _units(Registry._bind(old.path.parent, host, True)) == 3


def test_unstamped_registry_cannot_be_a_shadow_budget(tmp_path: Path) -> None:
    host = str(uuid.uuid4())
    folder = tmp_path.resolve() / "legacy"
    folder.mkdir(mode=0o700)
    path = folder / "capacity.sqlite3"
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("""
            PRAGMA user_version=2;
            CREATE TABLE policy (
                id INTEGER PRIMARY KEY, domain TEXT, host TEXT, units INTEGER,
                load_limit REAL, max_age REAL
            );
        """)
        connection.execute("INSERT INTO policy VALUES (1,'shadow',?,4,1.0,0.5)", (host,))
        connection.commit()
    contents = path.read_bytes()
    with pytest.raises((ValueError, OSError, sqlite3.Error)):
        _units(Registry._bind(folder, host, False))
    assert path.read_bytes() == contents
