"""Independent actual SQLite crash controls, with no remote provider."""

from __future__ import annotations

import sqlite3
import subprocess
import sys

from tests.test_independent_remote_capacity import (
    Harness,
    assert_projection,
    assignment,
    key,
    receipt,
)


def crash(path, sql, values):
    """A real Python child exits without SQLite commit/close; force dirty page spill."""
    child = """
import json, os, sqlite3, sys
path, sql, args = sys.argv[1:]
db = sqlite3.connect(path, isolation_level=None)
db.execute('PRAGMA cache_size=1')
db.execute('PRAGMA synchronous=FULL')
db.execute('PRAGMA journal_mode=DELETE')
db.execute('BEGIN IMMEDIATE')
db.execute(sql, tuple(json.loads(args)))
os._exit(23)
"""
    import json

    completed = subprocess.run(
        [sys.executable, "-I", "-S", "-c", child, str(path), sql, json.dumps(values)],
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == 23, completed.stderr.decode()
    journal = path.with_name(path.name + "-journal")
    assert journal.stat().st_size > 512
    assert journal.open("rb").read(8) == bytes.fromhex("d9d505f920a163d7")
    return journal


def test_existing_scheduler_status_recovers_hot_journal_without_reopen(tmp_path):
    h = Harness(tmp_path / "pool")
    a = assignment("retained", 2)
    h.transport.responses["launch"] = TimeoutError("fixture lost receipt")
    first = h.s.submit(a)
    assert_projection(first, a, "unknown", 2, 2)
    path = h.s.path
    identity = path.stat().st_ino
    with sqlite3.connect(path) as db:
        pool = db.execute("SELECT * FROM pool").fetchone()
    journal = crash(
        path,
        "UPDATE jobs SET state='exited', exit_code=0, reason=hex(zeroblob(262144)) WHERE key=?",
        [key(a)],
    )
    assert len(h.transport.calls) == 1
    s = h.s
    assert s.status(a) == first
    assert path.stat().st_ino == identity
    assert not journal.exists(), "SQLite rollback cleaned its own journal"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM pool").fetchone() == pool
    assert s.submit(a) == first
    assert len(h.transport.calls) == 1 and h.admissions == [a]
    h.transport.responses["observe"] = receipt(a, 2, "running")
    assert_projection(s.poll(a), a, "running", 2, 2)
    assert [c[0] for c in h.transport.calls] == ["launch", "observe"]
    assert h.transport.calls[-1][-1] is None


def test_hot_uncommitted_intent_is_never_launch_evidence(tmp_path):
    h = Harness(tmp_path / "pool")
    a = assignment("uncommitted", 2)
    path = h.s.path
    crash(
        path,
        "INSERT INTO jobs(key,run,attempt,scope,weight,state,reason) "
        "VALUES(?,?,?,?,?,'unknown',hex(zeroblob(262144)))",
        [key(a), a.lease.run, a.lease.attempt, a.lease.scope, a.weight],
    )
    s = h.reopen()
    p = s.status(a)
    assert p["charged_units"] == p["pool_used"] == 0
    assert p["state"] in ("refused", "deferred")
    assert not h.transport.calls and not h.admissions
    assert_projection(s.submit(a), a, "queued", 2, 2)
    assert [c[0] for c in h.transport.calls] == ["launch"]
