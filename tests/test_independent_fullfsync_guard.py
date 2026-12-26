"""Independent contract: unavailable durability readback fails closed before DB recovery."""

import hashlib
import sqlite3

import pytest

from harness.capacity_remote import RemoteError
from tests.test_independent_remote_capacity import Harness, assignment, key
from tests.test_independent_remote_precommit import crash


def identity(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("mode", ["ignored-setter", "missing-row"])
def test_fullfsync_refusal_precedes_hot_journal_recovery(tmp_path, monkeypatch, mode):
    h = Harness(tmp_path / "pool")
    item = assignment("independent-fullfsync-guard", weight=2)
    h.transport.responses["launch"] = TimeoutError("fixture")
    h.s.submit(item)
    path = h.s.path
    journal = crash(
        path,
        "UPDATE jobs SET state='exited', exit_code=0, reason=hex(zeroblob(262144)) WHERE key=?",
        [key(item)],
    )
    from pathlib import Path

    path = Path(path)
    journal = Path(journal)
    assert journal.read_bytes()[:8] == bytes.fromhex("d9d505f920a163d7")
    before = (identity(path), identity(journal))
    observed = []
    calls_before = list(h.transport.calls)
    original = sqlite3.connect

    class NoRow:
        def __init__(self, cursor):
            self.cursor = cursor

        def fetchone(self):
            return None

        def __getattr__(self, key):
            return getattr(self.cursor, key)

    class Controlled(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            q = "".join(sql.lower().strip().rstrip(";").split())
            observed.append(q)
            if mode == "ignored-setter" and q in (
                "pragmafullfsync=on",
                "pragmafullfsync=1",
                "pragmafullfsync=true",
            ):
                return super().execute("PRAGMA fullfsync=OFF")
            res = super().execute(sql, *args, **kwargs)
            if mode == "missing-row" and q == "pragmafullfsync":
                return NoRow(res)
            return res

    def connect(*args, **kwargs):
        assert "factory" not in kwargs or kwargs["factory"] is sqlite3.Connection
        kwargs["factory"] = Controlled
        return original(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    with pytest.raises(RemoteError, match="(?i)fullfsync"):
        h.s.status(item)
    assert "pragmafullfsync" in observed
    assert not any(q.startswith("pragmasynchronous=") for q in observed), observed
    assert (identity(path), identity(journal)) == before
    assert list(h.transport.calls) == calls_before
