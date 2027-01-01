"""Regression for U-chiron-2731-1 and docs/HARNESS.md, Keeping local runs active.

An ordinary claim lapses at its deadline. Only a current holder can save evidence
and unblock chart. Use the real local files and control only the lease clock.
"""

import json
from random import Random

import pytest

from harness.keeper_source import FileSource, Refused
from tests.keeper_support import APPROVAL, ORDER, SPECIFICATION, TASKS_SCHEMA, Clock


@pytest.fixture
def garden(tmp_path):
    tasks = [
        {
            "id": name,
            "workstream": name,
            "title": f"Check {name}",
            "repo": str(tmp_path),
            "goal": "Check the winter crop",
            "after": after,
            "approval": APPROVAL,
            "specification": {"file": SPECIFICATION, "sha256": "a" * 64},
            "handover": {"dir": str(tmp_path), "order": list(ORDER)},
        }
        for name, after in (("leeks", []), ("chart", ["leeks"]))
    ]
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps({"schema": TASKS_SCHEMA, "tasks": tasks}), encoding="utf-8")
    return Garden(path)


class Garden:
    def __init__(self, path):
        self.path = path
        self.records = path.with_name("tasks.json.claims")
        self.clock = Clock()
        self.source = self.open()

    def open(self):
        return FileSource(self.path, clock=self.clock)

    def check(self, holder, ready):
        for reader in (self.source, self.open()):
            assert reader.holder("leeks") == holder
            assert [task.id for task in reader.ready()] == ready

    def claim(self, worker="plot", seconds=600, **options):
        self.source.claim("leeks", worker, branch="keeper/leeks", lease_seconds=seconds, **options)
        self.check(worker, [])

    def refuse(self, worker, holder, *, evidence="Winter checked", **options):
        before = self.records.read_bytes()
        # Even after expiry the record still names the worker who took the claim.
        assert json.loads(before)["leeks"]["worker"] == (worker if holder is None else holder)
        with pytest.raises(Refused) as denied:
            self.source.done("leeks", worker, evidence=evidence, **options)
        if holder is None:
            assert denied.value.reason == "not-holder"
        elif holder != worker:
            # The live claim belongs to someone else, as in test_keeper_lease_boundary_cases.
            assert denied.value.reason == "held-by"
            assert denied.value.detail["holder"] == holder
        else:
            assert denied.value.reason == "stop-not-verified"
        assert self.records.read_bytes() == before
        self.check(holder, ["leeks"] if holder is None else [])
        assert self.records.read_bytes() == before

    def finish(self, worker="plot", *, evidence="Winter checked", **options):
        assert self.source.done("leeks", worker, evidence=evidence, **options) is None
        self.check(None, ["chart"])
        assert json.loads(self.records.read_bytes())["leeks"]["evidence"] == evidence


@pytest.mark.parametrize("elapsed", [600, 601])
def test_expired_completion_cannot_unblock_chart(garden, elapsed):
    """Catch a retained worker name authorizing completion at or after expiry."""
    garden.check(None, ["leeks"])
    garden.source.claim("leeks", "plot", branch="keeper/leeks", lease_seconds=600)
    claimed = garden.records.stat()
    garden.clock.advance(elapsed)
    # No holder or ready call can clean up the expired claim before done sees it.
    garden.refuse("plot", holder=None)

    # A byte-identical replacement would still rewrite the claims file.
    after = garden.records.stat()
    assert (after.st_ino, after.st_mtime_ns) == (claimed.st_ino, claimed.st_mtime_ns)
    with pytest.raises(Refused) as blocked:
        garden.open().claim("chart", "shed", branch="keeper/chart", lease_seconds=600)
    assert blocked.value.reason == "waits-on-dependency"


def test_last_second_completion(garden):
    """Catch early refusal, lost evidence or an offered chart that still cannot be claimed."""
    garden.claim()
    garden.clock.advance(599)
    garden.check("plot", [])
    garden.finish()
    garden.open().claim("chart", "shed", branch="keeper/chart", lease_seconds=600)
    assert garden.source.holder("chart") == "shed"


def test_renewal_moves_the_completion_deadline(garden):
    """A beat at 599 makes second 1198 valid even though the original lease ended."""
    garden.claim()
    garden.clock.advance(599)
    garden.source.beat("leeks", "plot", note="Counting rows")
    garden.clock.advance(599)
    garden.check("plot", [])
    garden.finish()


@pytest.mark.parametrize("successor", ["plot", "shed"])
def test_reclaim_restores_completion_for_the_new_claim_only(garden, successor):
    """Catch permanently disqualifying a worker or accepting its stale write after takeover."""
    garden.claim()
    garden.clock.advance(600)
    garden.check(None, ["leeks"])
    garden.open().claim("leeks", successor, branch="keeper/leeks", lease_seconds=600)
    garden.check(successor, [])
    if successor != "plot":
        garden.refuse("plot", holder=successor)
    garden.finish(successor, evidence=f"Harvest checked by {successor}")


def test_waiting_claim_can_finish_after_the_ordinary_deadline(garden):
    """Catch treating a declared wait as an ordinary timed lease."""
    garden.claim()
    garden.source.beat("leeks", "plot", note="Waiting for thaw", waiting=True)
    garden.clock.advance(3600)
    garden.check("plot", [])
    garden.finish()


def test_kept_claim_requires_its_own_stop_even_after_the_deadline(garden):
    """Catch bypassing stop verification or refusing a correctly stopped silent run."""
    garden.claim(keep="leeks-2")
    garden.clock.advance(601)
    garden.check("plot", [])
    for stopped in (None, "leeks-1"):
        garden.refuse("plot", holder="plot", stopped=stopped)
    garden.finish(stopped="leeks-2")


@pytest.mark.parametrize("seed", range(10))
def test_completion_orders(garden, seed):
    """Catch stale retries that undo a renewal, steal a new claim or unlock chart."""
    rng = Random(seed)
    workers = ("plot", "shed", "row")
    worker, lease = "plot", 600
    garden.claim(worker, lease)

    # 50 actions per seed. Between the initial claim and the only valid finish,
    # each round has a live advance, a beat or foreign attempt, expiry, then
    # two retries by the former holder interleaved with one fresh claim.
    for cycle in range(8):
        elapsed = rng.randrange(1, lease)
        garden.clock.advance(elapsed)
        garden.check(worker, [])
        if rng.choice((True, False)):
            garden.source.beat("leeks", worker, note=f"Counted row {cycle}")
            garden.check(worker, [])
            elapsed = 0  # Renewal starts a full lease from this beat.
        else:
            other = rng.choice([name for name in workers if name != worker])
            garden.refuse(other, worker)

        garden.clock.advance(lease - elapsed + rng.choice((0, 1, lease)))
        garden.check(None, ["leeks"])
        previous = worker
        worker, lease = rng.choice(workers), rng.choice((480, 600, 900))
        # A same-worker retry after reclaim would be a valid, terminal completion.
        reclaim = 2 if worker == previous else rng.randrange(3)
        for position in range(3):
            if position == reclaim:
                garden.claim(worker, lease)
            else:
                holder = None if position < reclaim else worker
                garden.refuse(previous, holder, evidence=f"Row {cycle} checked by {previous}")

    garden.finish(worker, evidence=f"Final count by {worker}")
