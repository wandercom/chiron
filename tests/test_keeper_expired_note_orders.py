"""Only a fresh claim can close the ordinary task's availability after lapse."""

import json
from datetime import timedelta
from random import Random

import pytest

from harness.keeper_source import FileSource, Refused
from tests.keeper_support import APPROVAL, ORDER, SPECIFICATION, TASKS_SCHEMA, Clock


@pytest.fixture
def stem(tmp_path):
    path = tmp_path / "tasks.json"
    task = {
        "id": "stem",
        "workstream": "garden",
        "title": "Count stems",
        "repo": str(tmp_path),
        "goal": "g1",
        "after": [],
        "approval": APPROVAL,
        "specification": {"file": SPECIFICATION, "sha256": "a" * 64},
        "handover": {"dir": str(tmp_path), "order": list(ORDER)},
    }
    path.write_text(json.dumps({"schema": TASKS_SCHEMA, "tasks": [task]}), encoding="utf-8")
    return Lease(path)


class Lease:
    """Track the last accepted write independently of who can work now."""

    def __init__(self, path):
        self.clock = Clock()
        self.source = FileSource(path, clock=self.clock)
        self.records = path.with_name("tasks.json.claims")

    def check(self):
        assert self.source.holder("stem") == self.owner()
        assert [task.id for task in self.source.ready()] == ([] if self.owner() else ["stem"])
        assert json.loads(self.records.read_text(encoding="utf-8")) == self.saved

    def owner(self):
        return self.worker if self.keep or self.clock() < self.deadline else None

    def advance(self, seconds):
        self.clock.advance(seconds)
        self.check()

    def claim(self, worker, keep=None):
        self.source.claim("stem", worker, branch="garden", lease_seconds=60, keep=keep)
        self.worker = worker
        self.keep = keep
        self.deadline = self.clock() + timedelta(seconds=60)
        self.saved = json.loads(self.records.read_text(encoding="utf-8"))
        assert self.saved["stem"]["worker"] == worker
        assert self.saved["stem"]["until"] == self.deadline.timestamp()
        self.check()

    def note(self, worker, note="stems counted"):
        if worker == self.owner():
            self.source.beat("stem", worker, note=note)
            self.deadline = self.clock() + timedelta(seconds=60)
            self.saved["stem"].update(note=note, waiting=False, until=self.deadline.timestamp())
        else:
            with pytest.raises(Refused):
                self.source.beat("stem", worker, note=note)
        self.check()


@pytest.mark.parametrize(
    "options",
    [{}, {"waiting": True}, {"keep": "garden-1"}],
    ids=["note", "waiting", "keep"],
)
def test_note_at_deadline(stem, options):
    """Catch a retained worker name being treated as permission to renew."""
    stem.claim("worker-a")
    stem.advance(60)
    before = stem.records.read_bytes()
    with pytest.raises(Refused) as refused:
        stem.source.beat("stem", "worker-a", note="stems counted", **options)
    assert refused.value.reason == "not-holder"
    assert stem.records.read_bytes() == before
    stem.check()


def test_last_second_renewal(stem):
    """Catch early refusal or renewal for less or more than one new lease."""
    stem.claim("worker-a")
    stem.advance(59)
    stem.note("worker-a")
    stem.advance(59)
    stem.advance(1)


def test_kept_run_can_resume(stem):
    """Catch a deadline check that also locks out a silent kept run."""
    stem.claim("worker-a", keep="garden-1")
    stem.advance(61)
    stem.note("worker-a")
    assert stem.source.silent() == []
    stem.advance(60)
    assert [row["run"] for row in stem.source.silent()] == ["garden-1"]


@pytest.mark.parametrize("successor", ["worker-a", "worker-b"])
def test_repeated_notes_need_a_fresh_claim(stem, successor):
    """Catch retries changing a lapsed record or blocking either worker's fresh claim."""
    stem.claim("worker-a")
    stem.advance(75)
    stem.note("worker-a")
    stem.note("worker-a")
    stem.note("worker-a", "count revised")
    stem.claim(successor)
    stem.advance(1)
    stem.note("worker-a")
    stem.note(successor, "count verified")


@pytest.mark.parametrize("seed", range(10))
def test_note_orders(stem, seed):
    """Catch stale notes overwriting a successor or reviving a previously renewed lease."""
    rng = Random(seed)
    workers = ["worker-a", "worker-b"]
    stem.claim("worker-a")
    for cycle in range(3):
        stem.advance(rng.randrange(1, 60))
        rng.shuffle(workers)
        for worker in workers:
            stem.note(worker, f"batch {cycle} by {worker}")
        stem.advance(rng.choice([60, 61, 120]))
        previous = stem.worker
        actions = ["claim", "retry", "retry", "other"]
        rng.shuffle(actions)
        for action in actions:
            if action == "claim":
                stem.claim(rng.choice(workers))
            elif action == "retry":
                stem.note(previous)
            else:
                stem.note(rng.choice(workers), "recount")


def test_successor_claims_before_late_note(stem):
    """Catch a former worker modifying a replacement claim even when takeover wins first."""
    stem.claim("worker-a")
    stem.advance(60)
    stem.claim("worker-b")
    stem.advance(10)
    stem.note("worker-a")
    stem.note("worker-b")
    stem.advance(60)
