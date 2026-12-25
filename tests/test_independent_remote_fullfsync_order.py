"""Independent real SQLite initialization ordering, fixture-only.

SQLite statement order and engine rollback are observed. No physical power-loss,
filesystem cache flush, or hardware durability claim follows from these tests.
"""

import sqlite3

from tests.test_independent_remote_capacity import Harness, assignment, key
from tests.test_independent_remote_precommit import crash


def instrument_connections(monkeypatch, journal):
    real_connect = sqlite3.connect
    connections = []

    class Probe(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            statement = ''.join(sql.lower().split())
            before = journal.exists()
            cursor = super().execute(sql, *args, **kwargs)
            after = journal.exists()
            self.events.append((statement, before, after))
            if statement == 'pragmajournal_mode':
                # Only inspect effective settings after initialization reached
                # its ordinary mode read. Never query settings before recovery.
                execute = super().execute
                self.settings = tuple(execute(f'PRAGMA {name}').fetchone()[0]
                                      for name in ('fullfsync', 'synchronous', 'query_only'))
            return cursor

    def connect(*args, **kwargs):
        kwargs['factory'] = Probe
        db = real_connect(*args, **kwargs)
        db.events = []
        db.settings = None
        connections.append(db)
        return db

    monkeypatch.setattr(sqlite3, 'connect', connect)
    return connections


def assert_initialization(connection, *, readonly):
    events = connection.events
    statements = [item[0] for item in events]
    sync = statements.index('pragmasynchronous=extra')
    full = statements.index('pragmafullfsync=on')
    assert full < sync, 'fullfsync must precede the recovery-capable synchronous=EXTRA'
    assert sync < statements.index('pragmajournal_mode')
    assert connection.settings == (1, 3, int(readonly)), 'SQLite actual PRAGMA readback'
    transitions = [i for i, (_, before, after) in enumerate(events) if before and not after]
    assert all(full < index for index in transitions), (
        'hot rollback occurred before fullfsync was enabled'
    )


def test_clean_provision_and_status_enable_fullfsync_before_extra(tmp_path, monkeypatch):
    folder = tmp_path / 'clean-pool'
    journal = folder / 'remote-dispatch.sqlite3-journal'
    connections = instrument_connections(monkeypatch, journal)
    h = Harness(folder)
    h.s.status(assignment('unassigned-clean'))
    assert len(connections) == 2
    assert not h.transport.calls and not h.admissions
    assert_initialization(connections[0], readonly=False)
    assert_initialization(connections[1], readonly=True)
    assert not journal.exists()


def test_existing_hot_journal_recovery_enables_fullfsync_before_extra(tmp_path, monkeypatch):
    h = Harness(tmp_path / 'hot-pool')
    a = assignment('durability-order-fixture', 2)
    h.transport.responses['launch'] = TimeoutError('synthetic response lost')
    before = h.s.submit(a)
    path = h.s.path
    inode = path.stat().st_ino
    snapshot = path.read_bytes()
    journal = crash(path,
        "UPDATE jobs SET state='exited', exit_code=0, reason=hex(zeroblob(262144)) WHERE key=?",
        [key(a)])
    assert journal.exists() and journal.read_bytes()[:8] == bytes.fromhex('d9d505f920a163d7')
    assert path.read_bytes() != snapshot
    connections = instrument_connections(monkeypatch, journal)
    # An existing fixture scheduler instance exercises genuine SQLite recovery
    # without creating a provider client or invoking an external operation.
    assert h.s.status(a) == before
    assert path.stat().st_ino == inode and path.read_bytes() == snapshot
    assert not journal.exists()
    assert [call[0] for call in h.transport.calls] == ['launch']
    assert len(connections) == 1
    assert any(b and not c for _, b, c in connections[0].events), (
        'observe actual engine rollback boundary'
    )
    assert_initialization(connections[0], readonly=True)
