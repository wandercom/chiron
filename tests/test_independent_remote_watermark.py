"""Blind typed receipt conflict watermark witnesses, no real transport."""

from dataclasses import replace

import pytest

from tests.test_independent_remote_capacity import (
    Harness,
    assert_projection,
    assignment,
    pin,
    receipt,
)


def start(tmp_path):
    h = Harness(tmp_path / "pool")
    a = assignment("conflict", 2)
    h.transport.responses["launch"] = receipt(a, 3, "running")
    p = h.s.submit(a)
    assert_projection(p, a, "running", 2, 2)
    return h, a, p


def hold(h, a, accepted, witness):
    h.transport.responses["observe"] = witness
    p = h.s.poll(a)
    assert_projection(p, a, "unknown", 2, 2)
    assert p["seq"] == accepted["seq"]
    assert p["receipt_digest"] == accepted["receipt_digest"]
    assert p["job_id"] == accepted["job_id"]


@pytest.mark.parametrize("candidate_seq", [4, 5])
def test_later_contradiction_persists_watermark_and_blocks_older_or_equal_terminal(
    tmp_path, candidate_seq
):
    h, a, accepted = start(tmp_path)
    hold(h, a, accepted, receipt(a, 5, "queued"))
    h.reopen()
    # Actual accepted evidence stays separate from the rejected watermark.
    p = h.s.status(a)
    assert_projection(p, a, "unknown", 2, 2)
    assert p["seq"] == 3 and p["receipt_digest"] == accepted["receipt_digest"]
    hold(h, a, accepted, receipt(a, candidate_seq, "exited", 0))
    h.reopen()
    assert_projection(h.s.submit(assignment("other")), assignment("other"), "deferred", 0, 2)
    h.transport.responses["observe"] = receipt(a, 6, "exited", 0)
    assert_projection(h.s.poll(a), a, "exited", 0, 0)
    assert [c[0] for c in h.transport.calls].count("launch") == 1


def test_same_sequence_conflict_blocks_replay_of_former_accepted_receipt_until_newer(tmp_path):
    h, a, accepted = start(tmp_path)
    hold(h, a, accepted, receipt(a, 3, "exited", 0))
    h.reopen()
    hold(h, a, accepted, receipt(a, 3, "running"))
    h.transport.responses["observe"] = receipt(a, 4, "running")
    assert_projection(h.s.poll(a), a, "running", 2, 2)
    h.transport.responses["observe"] = receipt(a, 5, "exited", 0)
    assert_projection(h.s.poll(a), a, "exited", 0, 0)


@pytest.mark.parametrize("bad", ["older", "wrong-key", "wrong-job", "malformed", "exception"])
def test_unrelated_malformed_or_stale_receipt_does_not_poison_accepted_replay(tmp_path, bad):
    h, a, accepted = start(tmp_path)
    witnesses = {
        "older": receipt(a, 2, "exited", 0),
        "wrong-key": replace(receipt(a, 99, "queued"), key=pin("other-key")),
        "wrong-job": receipt(a, 99, "queued", job="other-job"),
        "malformed": {"key": accepted["key"], "seq": 99, "state": "queued"},
        "exception": TimeoutError("fixture"),
    }
    hold(h, a, accepted, witnesses[bad])
    h.reopen()
    h.transport.responses["observe"] = receipt(a, 3, "running")
    p = h.s.poll(a)
    assert_projection(p, a, "running", 2, 2)
    assert p["receipt_digest"] == accepted["receipt_digest"] and p["seq"] == 3
    h.transport.responses["observe"] = receipt(a, 4, "exited", 0)
    assert_projection(h.s.poll(a), a, "exited", 0, 0)


def test_highest_valid_conflict_watermark_survives_lower_stale_or_foreign_receipts(tmp_path):
    h, a, accepted = start(tmp_path)
    hold(h, a, accepted, receipt(a, 7, "queued"))
    hold(h, a, accepted, receipt(a, 5, "queued"))
    hold(h, a, accepted, receipt(a, 100, "queued", job="foreign-job"))
    h.reopen()
    hold(h, a, accepted, receipt(a, 7, "exited", 0))
    h.transport.responses["observe"] = receipt(a, 8, "exited", 0)
    assert_projection(h.s.poll(a), a, "exited", 0, 0)


def test_v1_without_verified_conflict_history_refuses_in_place_no_reprovision(tmp_path):
    import sqlite3

    from harness.capacity_remote import RemoteError

    h, a, _ = start(tmp_path)
    path = h.s.path
    inode = (path.stat().st_dev, path.stat().st_ino)
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=1")
    before = path.read_bytes()
    calls = list(h.transport.calls)
    with pytest.raises(RemoteError):
        h.reopen()
    assert path.read_bytes() == before
    assert (path.stat().st_dev, path.stat().st_ino) == inode
    assert h.transport.calls == calls
    assert h.admissions == [a]
