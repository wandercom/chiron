"""Blind hot rollback journal controls from public recovery contract only."""
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from harness.capacity_remote import RemoteError, RemoteScheduler
from tests.test_independent_remote_capacity import Harness, assignment, key, receipt

# Actual separate OS child. Discover DB record using the public assignment key,
# not private table/column names. Leave a genuine SQLite hot journal and a dirty
# existing database page; no Python cleanup, rollback, or manual journal deletion.
_CRASH = r'''
import json, os, sqlite3, sys
path, key = sys.argv[1:]
def q(name): return '"' + name.replace('"', '""') + '"'
db = sqlite3.connect(path, isolation_level=None)
assert db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
db.execute("PRAGMA synchronous=FULL")
db.execute("PRAGMA cache_size=1")
db.execute("PRAGMA cache_spill=ON")
db.execute("BEGIN IMMEDIATE")
found = False
tables = db.execute(
    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
).fetchall()
for (table,) in tables:
    cols = [r[1] for r in db.execute("PRAGMA table_info("+q(table)+")")]
    for row in db.execute("SELECT * FROM "+q(table)).fetchall():
        if key not in row:
            continue
        col=cols[row.index(key)]
        # Mutate an actual retained intent/receipt row before abrupt exit.
        # SQL row deletion is deliberately uncommitted (the original reservation
        # must be recovered exactly, not inferred or recreated).
        changed = db.execute("DELETE FROM "+q(table)+" WHERE "+q(col)+" = ?", (key,)).rowcount
        assert changed == 1
        found = True
        break
    if found: break
assert found, "no durable row keyed by assignment"
# Allocate enough transactional pages to force cache spill to the main DB,
# yielding a hot rollback journal with a nonzero header.
db.execute("CREATE TABLE independent_abrupt_child_probe (payload BLOB)")
for _ in range(64):
    db.execute("INSERT INTO independent_abrupt_child_probe VALUES (zeroblob(8192))")
os._exit(73)
'''

def private_db(folder: Path) -> Path:
    matches=[]
    for p in folder.iterdir():
        if p.is_file() and not p.is_symlink():
            with p.open("rb") as f:
                if f.read(16)==b"SQLite format 3\0":
                    matches.append(p)
    assert len(matches)==1, "exactly one actual SQLite journal DB"
    p=matches[0]
    assert stat.S_IMODE(p.stat().st_mode)&0o077==0
    assert p.stat().st_uid==os.getuid()
    return p

def test_hot_rollback_recovery_preserves_unknown_reservation_and_exact_poll(tmp_path):
    h=Harness(tmp_path/"private-pool",limit=2)
    a=assignment("recover-hot-journal",weight=2)
    h.transport.responses["launch"]=TimeoutError("synthetic response lost")
    original=h.s.submit(a)
    assert original["state"]=="unknown" and original["charged_units"]==2
    assert [call[0] for call in h.transport.calls]==["launch"]
    db=private_db(h.path)
    inode=(db.stat().st_dev,db.stat().st_ino)
    snapshot=db.read_bytes()
    child=subprocess.run([sys.executable,"-c",_CRASH,str(db),key(a)],capture_output=True,timeout=15)
    assert child.returncode==73, child.stderr.decode(errors="replace")
    journal=Path(str(db)+"-journal")
    assert journal.is_file() and not journal.is_symlink()
    assert journal.stat().st_size>512
    assert stat.S_IMODE(journal.stat().st_mode)&0o077==0
    assert journal.read_bytes()[:8]==bytes.fromhex("d9d505f920a163d7"), "real hot rollback journal"
    assert db.read_bytes()!=snapshot, "child transaction actually spilled to main DB"
    assert [call[0] for call in h.transport.calls]==["launch"]
    recovered=h.reopen()
    assert (db.stat().st_dev,db.stat().st_ino)==inode
    p=recovered.status(a)
    assert p["key"]==original["key"] and p["state"]=="unknown"
    assert p["charged_units"]==2 and p["pool_used"]==2 and p["pool_limit"]==2
    assert p["job_id"] is None and p["exit_code"] is None and not p["validator_accepted"]
    assert [call[0] for call in h.transport.calls]==["launch"]
    # Ordinary SQLite recovery itself may unlink its rollback journal. No
    # manual reset or replacement is allowed; interrupted SQL table is absent.
    with sqlite3.connect(f"file:{db}?mode=ro",uri=True) as c:
        assert c.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='independent_abrupt_child_probe'"
        ).fetchone()==(0,)
        assert c.execute("PRAGMA integrity_check").fetchone()==("ok",)
    assert db.read_bytes()==snapshot
    assert recovered.submit(a)==p
    assert [call[0] for call in h.transport.calls]==["launch"]
    assert recovered.submit(assignment("no-capacity",weight=1))["state"]=="deferred"
    assert [call[0] for call in h.transport.calls]==["launch"]
    h.transport.responses["observe"]=receipt(a,seq=4,state="running")
    observed=recovered.poll(a)
    assert observed["state"]=="running" and observed["seq"]==4
    assert observed["key"]==key(a) and observed["job_id"]
    assert observed["charged_units"]==2 and not observed["validator_accepted"]
    assert [call[0] for call in h.transport.calls]==["launch","observe"]
    assert h.transport.calls[-1][3] is None
    h.transport.responses["observe"]=receipt(a,seq=5,state="exited",code=0)
    terminal=recovered.poll(a)
    assert terminal["state"]=="exited" and terminal["charged_units"]==0
    assert terminal["exit_code"]==0 and not terminal["validator_accepted"]
    assert terminal["job_id"]==observed["job_id"]

def test_recovery_sqlite_read_application_mutation_is_query_only(tmp_path,monkeypatch):
    h=Harness(tmp_path/"private-pool")
    a=assignment("query-only")
    h.transport.responses["launch"]=TimeoutError()
    h.s.submit(a)
    db=private_db(h.path)
    original=sqlite3.connect
    read_queries=[]
    rejected=[]
    class Instrumented(sqlite3.Connection):
        def execute(self,sql,*args,**kwargs):
            # Catch the public SQLite boundary during scheduler status; prove
            # actual SQL mutation is refused *by SQLite* in the read connection.
            if isinstance(sql,str) and sql.lstrip().upper().startswith("SELECT"):
                enabled=super().execute("PRAGMA query_only").fetchone()[0]
                read_queries.append(enabled)
                if enabled==1:
                    try:
                        super().execute("CREATE TABLE independent_forbidden_write (x)")
                    except sqlite3.OperationalError:
                        rejected.append(True)
                    else:
                        pytest.fail("application SQL write worked in query_only")
            return super().execute(sql,*args,**kwargs)
    def observe_connect(*args,**kwargs):
        kwargs["factory"]=Instrumented
        return original(*args,**kwargs)
    import harness.capacity_remote as implementation
    # Support direct imports and sqlite3.connect without assuming implementation names.
    for name,value in list(vars(implementation).items()):
        if value is original:
            monkeypatch.setattr(implementation,name,observe_connect)
    monkeypatch.setattr(sqlite3,"connect",observe_connect)
    assert h.s.status(a)["state"]=="unknown"
    assert read_queries and rejected, "engine-level query_only guard was not observed or exercised"
    assert [call[0] for call in h.transport.calls]==["launch"]
    with original(f"file:{db}?mode=ro",uri=True) as c:
        assert c.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='independent_forbidden_write'"
        ).fetchone()==(0,)

def test_missing_open_existing_provision_are_typed_without_side_effect(tmp_path):
    h=Harness(tmp_path/"private-pool")
    existing=private_db(h.path)
    a=assignment("typed-existing")
    h.transport.responses["launch"]=TimeoutError()
    first=h.s.submit(a)
    before=existing.read_bytes()
    files={p.name:(p.stat().st_dev,p.stat().st_ino) for p in h.path.iterdir()}
    with pytest.raises(RemoteError):
        RemoteScheduler.provision(h.path,**h.settings)
    assert existing.read_bytes()==before
    assert {p.name:(p.stat().st_dev,p.stat().st_ino) for p in h.path.iterdir()}==files
    assert h.reopen().status(a)==first
    missing=tmp_path/"missing-pool"
    with pytest.raises(RemoteError):
        RemoteScheduler.open(missing,**h.settings)
    assert not missing.exists()
    assert [call[0] for call in h.transport.calls]==["launch"]
