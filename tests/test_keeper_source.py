"""The file work source: who may take a task, and for how long.

Invariant: a task belongs to at most one worker at a time. A claim is exclusive across every
reader of the same tasks file, lasts only while it is refreshed (or declared waiting), and a
task that is done or still waiting on another is never handed out. If this breaks, two
machines build the same task, or a hung build holds one forever.

Everything here is the real ``FileSource`` on a real file with an injected clock. Other
workers are simply further ``FileSource`` objects (or processes) on the same file.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.keeper import FileSource, Refused, SourceUnavailable
from tests.keeper_support import (
    BROKEN_TASK_FILES,
    ORDER,
    REPO_ROOT,
    SPECIFICATION,
    World,
    child_environment,
    sha256_file,
)

A = "host-a:keeper"
B = "host-b:keeper"
C = "host-c:keeper"


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def claim(source: FileSource, task_id: str, worker: str, lease_seconds: int = 600) -> None:
    source.claim(task_id, worker, branch=f"keeper/{task_id}", lease_seconds=lease_seconds)


def refusal_of(action) -> Refused:
    with pytest.raises(Refused) as caught:
        action()
    return caught.value


def test_ready_offers_unclaimed_tasks_in_file_order_with_their_recorded_fields(world):
    """Catches a source that reorders work or hands the keeper the wrong repository,
    approval, fingerprint or handover for a task."""
    world.add_task("zeta", "last-name-first")
    world.add_task("alpha", "second")
    world.add_task("mid", "third")

    ready = world.source().ready()

    assert [task.id for task in ready] == ["zeta", "alpha", "mid"]
    first = ready[0]
    handover = world.handover_source("zeta")
    assert first.workstream == "last-name-first"
    assert first.title == "Build last-name-first"
    assert Path(first.repo) == world.repo
    assert first.goal == "g1"
    assert first.approval["by"] == "owner"
    assert first.specification_file == SPECIFICATION
    assert first.specification_sha256 == sha256_file(handover / SPECIFICATION)
    assert Path(first.handover_dir) == handover
    assert tuple(first.handover_order) == ORDER


def test_a_claimed_task_is_refused_to_a_second_worker_and_names_the_holder(world):
    """Catches a second machine being handed a task another already owns."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    claim(world.source(), "t1", A)

    other_keeper = world.source()
    refusal = refusal_of(lambda: claim(other_keeper, "t1", B))

    assert refusal.reason == "held-by"
    assert refusal.detail["holder"] == A
    assert [task.id for task in other_keeper.ready()] == ["t2"]


_RACER = """
import json, sys, time
from pathlib import Path
from harness.keeper import FileSource, Refused, SourceUnavailable

tasks, at_gate, gate, worker = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
source = FileSource(tasks)
at_gate.write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 30
while not gate.exists():
    if time.monotonic() > deadline:
        sys.exit("the gate never opened")
    time.sleep(0.002)
try:
    source.claim("t1", worker, branch="keeper/alpha", lease_seconds=3600)
except Refused as refusal:
    print(json.dumps({"worker": worker, "won": False, "reason": refusal.reason,
                      "holder": refusal.detail.get("holder")}))
else:
    print(json.dumps({"worker": worker, "won": True}))
"""


def test_only_one_of_several_processes_claiming_at_once_gets_the_task(
        world, tmp_path, fixture_coordinator_env):
    """Catches a check-then-write claim: two keepers started together both believing they
    own the task. Each process reports ready at a gate, all are released together, and
    each reports the outcome of its own claim, so every participant reached the contest."""
    world.add_task("t1", "alpha")
    gate = tmp_path / "gate-open"
    workers = [f"host-{index}:keeper" for index in range(6)]
    at_gate = [tmp_path / f"at-gate-{index}" for index in range(len(workers))]
    racers = [
        subprocess.Popen(
            [sys.executable, "-c", _RACER, str(world.tasks_path), str(flag), str(gate), worker],
            cwd=REPO_ROOT, env=child_environment(fixture_coordinator_env),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for worker, flag in zip(workers, at_gate, strict=True)
    ]
    try:
        deadline = time.monotonic() + 60
        while not all(flag.exists() for flag in at_gate):
            assert time.monotonic() < deadline, "not every racer reached the gate"
            early = [racer.stderr.read() for racer in racers if racer.poll() is not None]
            assert not early, f"a racer ended before the gate: {early}"
            time.sleep(0.01)
        gate.write_text("go", encoding="utf-8")
        outcomes = []
        for racer in racers:
            out, err = racer.communicate(timeout=60)
            assert racer.returncode == 0, err
            outcomes.append(json.loads(out))
    finally:
        for racer in racers:
            if racer.poll() is None:
                racer.kill()
                racer.wait()

    winners = [outcome["worker"] for outcome in outcomes if outcome["won"]]
    assert len(winners) == 1, outcomes
    losers = [outcome for outcome in outcomes if not outcome["won"]]
    assert len(losers) == len(workers) - 1
    assert {(loser["reason"], loser["holder"]) for loser in losers} == {("held-by", winners[0])}


def test_a_task_waits_until_everything_it_comes_after_is_done(world):
    """Catches work started before the task it builds on has finished."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta", after=("t1",))
    source = world.source()

    assert [task.id for task in source.ready()] == ["t1"]
    assert refusal_of(lambda: claim(source, "t2", B)).reason == "waits-on-dependency"

    claim(source, "t1", A)
    assert world.source().ready() == []
    assert refusal_of(lambda: claim(source, "t2", B)).reason == "waits-on-dependency"

    source.done("t1", A, evidence="run alpha finished")
    assert [task.id for task in world.source().ready()] == ["t2"]
    claim(world.source(), "t2", B)


def test_a_done_task_is_never_offered_or_claimed_again(world):
    """Catches a finished task being built a second time."""
    world.add_task("t1", "alpha")
    source = world.source()
    claim(source, "t1", A)
    source.done("t1", A, evidence="run alpha finished")
    world.clock.advance(10 * 3600)

    assert world.source().ready() == []
    assert refusal_of(lambda: claim(world.source(), "t1", B)).reason == "already-done"


def test_a_task_that_is_not_in_the_file_is_refused(world):
    """Catches a claim or refresh being recorded for a task nobody approved."""
    world.add_task("t1", "alpha")
    source = world.source()

    assert refusal_of(lambda: claim(source, "nope", A)).reason == "unknown-task"
    assert refusal_of(lambda: source.beat("nope", A, note="still here")).reason == "unknown-task"
    assert refusal_of(lambda: source.holder("nope")).reason == "unknown-task"


def test_a_claim_lapses_when_its_lease_runs_out_without_a_refresh(world):
    """Catches a dead worker holding a task forever, and a lease that ends early."""
    world.add_task("t1", "alpha")
    claim(world.source(), "t1", A, lease_seconds=600)

    world.clock.advance(590)
    assert refusal_of(lambda: claim(world.source(), "t1", B)).detail["holder"] == A
    assert world.source().ready() == []

    world.clock.advance(20)
    assert [task.id for task in world.source().ready()] == ["t1"]
    claim(world.source(), "t1", B)
    assert refusal_of(lambda: claim(world.source(), "t1", C)).detail["holder"] == B


def test_a_refresh_keeps_the_claim_for_another_lease(world):
    """Catches a refresh that does not extend the lease (a progressing build loses its
    task) and one that extends it without end.

    Derived: a refresh restarts the lease the claim was taken with, so 500 s after a
    refresh at 400 s a 600 s lease still holds, and 610 s after it the claim has lapsed."""
    world.add_task("t1", "alpha")
    source = world.source()
    claim(source, "t1", A, lease_seconds=600)

    world.clock.advance(400)
    source.beat("t1", A, note="a commit landed")
    world.clock.advance(500)
    assert refusal_of(lambda: claim(world.source(), "t1", B)).detail["holder"] == A

    world.clock.advance(110)
    claim(world.source(), "t1", B)


def test_a_claim_declared_waiting_does_not_lapse(world):
    """Catches a build that is waiting on an answer losing its task to another machine."""
    world.add_task("t1", "alpha")
    source = world.source()
    claim(source, "t1", A, lease_seconds=600)
    source.beat("t1", A, note="waiting on the owner's answer", waiting=True)

    world.clock.advance(30 * 24 * 3600)

    refusal = refusal_of(lambda: claim(world.source(), "t1", B))
    assert (refusal.reason, refusal.detail["holder"]) == ("held-by", A)
    assert world.source().ready() == []


def test_a_kept_claim_ends_only_with_a_verified_stop_of_its_run(world):
    """Catches time alone freeing a task whose run may still be going, also after an ordinary
    refresh, a general word or another run's ending the claim, a second run taking the first
    one's place, and a release that leaves the next claim kept."""
    world.add_task("t1", "alpha")
    source = world.source()
    claim(source, "t1", A, lease_seconds=600)
    source.beat("t1", A, note="starting", keep="alpha-1")
    source.beat("t1", A, note="a commit landed")
    assert world.source().silent() == []

    world.clock.advance(30 * 24 * 3600)
    assert refusal_of(lambda: claim(world.source(), "t1", B)).detail["holder"] == A
    assert world.source().ready() == []
    [row] = world.source().silent()
    assert (row["task"], row["holder"], row["run"]) == ("t1", A, "alpha-1")

    for word in (None, "alpha-0"):
        with pytest.raises(Refused, match="stop-not-verified"):
            source.release("t1", A, note="it stopped", branch="b", stopped=word)
        with pytest.raises(Refused, match="stop-not-verified"):
            source.done("t1", A, evidence="it is over", stopped=word)
    for start in (lambda: source.beat("t1", A, note="", keep="alpha-2"),
                  lambda: source.claim("t1", A, branch="b", lease_seconds=600, keep="alpha-2")):
        assert refusal_of(start).reason == "stop-not-verified"
    assert refusal_of(lambda: claim(world.source(), "t1", B)).detail["holder"] == A

    source.release("t1", A, note="stopped", branch="keeper/alpha", stopped="alpha-1")
    claim(world.source(), "t1", B, lease_seconds=600)
    late = refusal_of(lambda: source.release("t1", B, note="", branch="b", stopped="alpha-1"))
    assert late.reason == "nothing-kept"
    world.clock.advance(601)
    claim(world.source(), "t1", C)


def test_broken_glass_stays_on_the_record(world):
    """Catches a later claim, release or finish wiping out who gave up a task whose run may
    have been going."""
    world.add_task("t1", "alpha")
    source = world.source()
    source.claim("t1", A, branch="b", lease_seconds=600, keep="alpha-1")
    world.clock.advance(601)
    source.break_glass("t1", run="alpha-1", by="ada", why="that laptop is lost")
    assert refusal_of(lambda: source.beat("t1", A, note="back")).reason != "stop-not-verified"
    claim(source, "t1", B)
    source.release("t1", B, note="", branch="b")
    claim(source, "t1", C)
    source.done("t1", C, evidence="built")
    [claims] = [p for p in world.tasks_path.parent.glob("*") if "alpha-1" in p.read_text()]
    [entry] = json.loads(claims.read_text())["t1"]["break_glass"]
    assert {**entry, "at": None} == {"run": "alpha-1", "worker": A, "by": "ada", "at": None,
                                     "why": "that laptop is lost", "may_overlap": True}


def test_a_claim_no_longer_declared_waiting_can_lapse_again(world):
    """Catches a build that once waited, went back to work and then died, holding its task
    forever.

    Inferred, not stated: a later refresh without ``waiting`` ends the declaration, so the
    ordinary lease applies from that refresh."""
    world.add_task("t1", "alpha")
    source = world.source()
    claim(source, "t1", A, lease_seconds=600)
    source.beat("t1", A, note="waiting on the owner's answer", waiting=True)
    world.clock.advance(5 * 3600)
    source.beat("t1", A, note="answer received, a commit landed")

    world.clock.advance(590)
    assert refusal_of(lambda: claim(world.source(), "t1", B)).detail["holder"] == A
    world.clock.advance(20)
    claim(world.source(), "t1", B)


def test_a_refresh_from_a_worker_that_lost_the_claim_is_refused_and_changes_nothing(world):
    """Catches a machine that slept through its lease taking the task back from, or
    stretching the lease of, the machine that now owns it."""
    world.add_task("t1", "alpha")
    sleeper = world.source()
    claim(sleeper, "t1", A, lease_seconds=600)
    world.clock.advance(700)
    claim(world.source(), "t1", B, lease_seconds=600)

    refusal = refusal_of(lambda: sleeper.beat("t1", A, note="back from sleep"))

    # The contract names both codes for a refresh; which one applies when another worker
    # holds the task is not fixed, so either is accepted. If it names a holder, it is B.
    assert refusal.reason in {"held-by", "not-holder"}
    if refusal.reason == "held-by":
        assert refusal.detail["holder"] == B
    assert refusal_of(lambda: claim(world.source(), "t1", C)).detail["holder"] == B
    world.clock.advance(610)
    claim(world.source(), "t1", C)


def test_a_released_task_is_offered_again(world):
    """Catches a given-up task staying locked so no machine can ever pick it up."""
    world.add_task("t1", "alpha")
    source = world.source()
    claim(source, "t1", A)
    source.release("t1", A, note="gave up after two restarts", branch="keeper/alpha")

    assert [task.id for task in world.source().ready()] == ["t1"]
    claim(world.source(), "t1", B)
    assert refusal_of(lambda: claim(world.source(), "t1", C)).detail["holder"] == B


@pytest.mark.parametrize("case", sorted(BROKEN_TASK_FILES))
def test_a_tasks_file_that_cannot_be_read_is_an_unreachable_source_not_an_empty_one(
        world, case):
    """Catches a damaged or missing tasks file being read as "no work and no claims", or
    crashing the caller with an error it does not expect: the source must say it cannot
    be reached, and work again once the file is back."""
    world.add_task("t1", "alpha")
    source = world.source()
    claim(source, "t1", A)
    damage, _cause = BROKEN_TASK_FILES[case]

    damage(world.tasks_path)
    with pytest.raises(SourceUnavailable):
        source.ready()
    with pytest.raises(SourceUnavailable):
        claim(source, "t1", B)
    with pytest.raises(SourceUnavailable):
        source.holder("t1")

    world.write_tasks()
    assert source.holder("t1") == A
    assert source.ready() == []
    assert refusal_of(lambda: claim(source, "t1", B)).detail["holder"] == A


def test_holder_names_the_worker_with_a_live_claim_and_nobody_otherwise(world):
    """Catches an ownership answer that is stale or wrong: a keeper told it still holds a
    task another machine took carries on building it, and one told a free task is held
    stops a healthy build."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    assert world.source().holder("t1") is None

    claim(world.source(), "t1", A, lease_seconds=600)
    assert world.source().holder("t1") == A
    assert world.source().holder("t2") is None

    world.clock.advance(610)
    assert world.source().holder("t1") is None, "a lapsed claim has no holder"

    claim(world.source(), "t1", B)
    assert world.source().holder("t1") == B
    world.source().release("t1", B, note="given back", branch="keeper/t1")
    assert world.source().holder("t1") is None


def test_asking_who_holds_a_task_never_keeps_its_claim_alive(world):
    """Catches a read that doubles as a heartbeat: a keeper that looks up the holder on
    every pass would then hold a hung build's task forever. Asked every 100 s by the
    holder itself and by others, a 600 s lease must still end at 600 s."""
    world.add_task("t1", "alpha")
    own = world.source()
    claim(own, "t1", A, lease_seconds=600)

    for _ in range(5):
        world.clock.advance(100)
        assert own.holder("t1") == A
        assert world.source().holder("t1") == A
    world.clock.advance(110)

    assert own.holder("t1") is None
    assert [task.id for task in world.source().ready()] == ["t1"]
    claim(world.source(), "t1", B)
    assert own.holder("t1") == B


def test_a_claim_declared_waiting_still_has_its_holder_long_after_the_lease(world):
    """Catches a build that is waiting on an answer being reported as ownerless."""
    world.add_task("t1", "alpha")
    source = world.source()
    claim(source, "t1", A, lease_seconds=600)
    source.beat("t1", A, note="waiting on an answer", waiting=True)

    world.clock.advance(10**5)

    assert world.source().holder("t1") == A


def test_a_task_carries_its_own_ending_text_or_none(world):
    """Catches the place a build should end being lost, or invented, between the tasks
    file and the keeper."""
    ending = "Stop when the checks are green and leave the branch as it is."
    world.add_task("t1", "alpha", completion=ending)
    world.add_task("t2", "beta")

    first, second = world.source().ready()

    assert first.completion == ending
    assert second.completion is None
