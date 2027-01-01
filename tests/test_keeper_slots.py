"""How many builds run at once, and what stops a new one from starting.

Invariant: the keeper's own occupying runs plus the machine's other load never exceed the
slots through a new start. A pause, a nearly full disk, an unreachable work source and a
start that needs a sign-in each hold back new starts without stopping, losing or deleting
anything already running, and each is reported once while it lasts. A run waiting on an
answer keeps its slot until ready work needs it; once answered it works again at once and
new work waits until the load is back under the slots.

Real: the keeper, the file work source, git, the file system. Doubles: the run driver
(scripted run states, the count of other load, a start that needs a sign-in), the clock, the
free-disk reading, and a switch in front of the real work source that makes it unreachable.
"""

from __future__ import annotations

import pytest

from harness import keeper_driver
from harness.keeper import FactoryDriver, StartBlocked, hold_state
from tests.keeper_support import BROKEN_TASK_FILES, GIB, DroppedReplies, SwitchableSource, World

FLOOR = 5 * GIB


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def three_tasks(world: World) -> None:
    for task_id, name in (("t1", "alpha"), ("t2", "beta"), ("t3", "gamma")):
        world.add_task(task_id, name)


def test_two_slots_stay_busy_and_the_third_task_waits_for_a_finish(world):
    """Catches a third build started beside two (overloading the machine), and a freed slot
    left empty while approved work is ready."""
    three_tasks(world)
    keeper = world.keeper(slots=2)

    keeper.tick()
    world.pass_time(keeper, 500)

    assert world.driver.started_names() == ["alpha", "beta"]
    listing = keeper.list()
    assert (listing["slots"], listing["occupied"]) == (2, 2)
    assert world.ready_ids() == ["t3"], "the waiting task must stay unclaimed"

    world.driver.finish("beta")
    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["alpha", "beta", "gamma"]
    assert keeper.list()["occupied"] == 2

    world.driver.finish("alpha")
    world.driver.finish("gamma")
    keeper.tick()
    keeper.tick()
    assert keeper.list()["occupied"] == 0
    assert sorted(event["workstream"] for event in world.events("finished")) == [
        "alpha", "beta", "gamma"]
    assert world.ready_ids() == []


def test_a_pause_from_another_process_starts_nothing_new_until_unpaused(world):
    """Catches a pause that the running keeper ignores, forgets when rebuilt, or cannot
    undo. The pause is given through a second keeper object on the same home, as a
    separate control command would."""
    three_tasks(world)
    keeper = world.keeper()
    control = world.keeper()

    control.pause()
    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.driver.started == []
    assert keeper.list()["paused"] is True
    assert world.keeper().list()["paused"] is True
    assert len(world.events("paused")) == 1
    assert world.ready_ids() == ["t1", "t2", "t3"]

    control.unpause()
    keeper.tick()

    assert sorted(world.driver.started_names()) == ["alpha", "beta", "gamma"]
    assert keeper.list()["paused"] is False
    assert len(world.events("unpaused")) == 1


def test_a_pause_lets_current_runs_carry_on(world):
    """Catches a pause that abandons the builds already running: a dead one must still be
    resumed and a progressing one must still keep its task."""
    three_tasks(world)
    keeper = world.keeper(slots=2, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha", "beta")
    keeper.pause()

    world.driver.kill("alpha")
    for _ in range(15):
        world.clock.advance(100)
        world.driver.progress("beta")
        keeper.tick()
        world.driver.progress("alpha")

    assert world.driver.resumed == ["alpha"]
    assert world.driver.stopped == []
    assert world.holder("t2") == world.worker
    assert world.driver.started_names() == ["alpha", "beta"]


def test_builds_the_keeper_did_not_start_count_as_load_and_are_left_alone(world):
    """Catches the machine being overloaded beside a build started by hand, and the keeper
    listing, stopping or restarting a build that is not its own."""
    three_tasks(world)
    world.driver.foreign_count = 1
    keeper = world.keeper(slots=2)

    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    listing = keeper.list()
    assert (listing["foreign"], listing["occupied"]) == (1, 2)
    assert [run["workstream"] for run in listing["runs"]] == ["alpha"]

    world.driver.foreign_count = 2
    world.driver.finish("alpha")
    keeper.tick()
    keeper.tick()
    assert world.driver.started_names() == ["alpha"], "two outside builds fill both slots"

    world.driver.foreign_count = 0
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "beta", "gamma"]
    assert world.driver.stopped == [] and world.driver.resumed == []


def test_a_nearly_full_disk_starts_nothing_new_and_deletes_nothing(world):
    """Catches a build started with no room to work, the warning repeated on every pass,
    a dead build left dead because the disk is low, and above all any run's work being
    removed to make room. Exactly at the floor is not under it."""
    three_tasks(world)
    world.add_task("t4", "delta", after=("t3",))
    keeper = world.keeper(slots=4, min_free_bytes=FLOOR)
    world.free_bytes = FLOOR - 1

    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.driver.started == []
    [low] = world.events("disk-low")
    assert low["detail"]["free_bytes"] == FLOOR - 1
    assert world.ready_ids() == ["t1", "t2", "t3"]

    world.free_bytes = FLOOR
    world.start_working(keeper, "alpha", "beta", "gamma")
    assert sorted(world.driver.started_names()) == ["alpha", "beta", "gamma"]
    work = world.home / "repos" / "alpha" / "unfinished-work.txt"
    work.write_text("half a feature\n", encoding="utf-8")

    world.free_bytes = 1
    world.driver.finish("gamma")
    world.driver.kill("beta")
    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.ready_ids() == ["t4"], "gamma finished, so delta is ready but must wait"
    assert "delta" not in world.driver.started_names()
    assert len(world.events("disk-low")) == 2, "a second shortage is a second episode"
    assert world.driver.resumed == ["beta"]
    assert work.read_text(encoding="utf-8") == "half a feature\n"
    for name in ("alpha", "beta", "gamma"):
        assert (world.home / "repos" / name / "app.py").is_file()
        assert (world.home / "handover" / name).is_dir()


def test_an_unreachable_work_source_starts_nothing_and_stops_nothing(world):
    """Catches the keeper crashing when the work source is down, starting work it could
    not claim, reporting the outage on every pass, or mistaking the outage for a lost
    claim and stopping healthy builds."""
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(source=source)
    source.reachable = False

    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.driver.started == []
    assert len(world.events("source-unreachable")) == 1

    source.reachable = True
    world.start_working(keeper, "alpha")
    assert world.driver.started_names() == ["alpha"]

    source.reachable = False
    for _ in range(5):
        world.clock.advance(100)
        world.driver.progress("alpha")
        keeper.tick()

    assert world.driver.stopped == [] and world.driver.resumed == []
    assert world.events("claim-lost") == [] and world.events("failure") == []
    assert world.run(keeper, "alpha")["state"] == "working"
    assert len(world.events("source-unreachable")) == 2, "a second outage is a second episode"

    source.reachable = True
    world.driver.progress("alpha")
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]
    assert world.holder("t1") == world.worker
    assert len(world.events("source-unreachable")) == 2


@pytest.mark.parametrize("case", sorted(BROKEN_TASK_FILES))
def test_an_unreadable_tasks_file_is_an_outage_with_its_cause_not_a_crash(world, case):
    """Catches the keeper dying, or stopping its builds, because the tasks file was
    deleted or saved half-written, and an outage report that does not say which it was.
    Uses the real file source throughout."""
    damage, cause = BROKEN_TASK_FILES[case]
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=10**6)

    damage(world.tasks_path)
    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.driver.started == []
    [outage] = world.events("source-unreachable")
    assert outage["detail"]["cause"] == cause
    assert (outage["workstream"], outage["task"]) == (None, None)

    world.write_tasks()
    world.start_working(keeper, "alpha")
    assert world.driver.started_names() == ["alpha"]

    damage(world.tasks_path)
    for _ in range(5):
        world.clock.advance(100)
        world.driver.progress("alpha")
        keeper.tick()

    assert world.driver.stopped == [] and world.driver.resumed == []
    assert world.events("claim-lost") == [] and world.events("failure") == []
    assert world.run(keeper, "alpha")["state"] == "working"
    assert [event["detail"]["cause"] for event in world.events("source-unreachable")] == [
        cause, cause]

    world.write_tasks()
    world.driver.progress("alpha")
    keeper.tick()
    assert world.holder("t1") == world.worker
    assert len(world.events("source-unreachable")) == 2


def test_a_start_that_needs_a_sign_in_is_put_back_and_reported_once(world):
    """Catches a task left claimed by a build that never started (so no machine can take
    it), the sign-in warning repeated on every pass, running builds disturbed, and starts
    that never come back once the sign-in is restored."""
    world.add_task("t0", "groundwork")
    world.add_task("t1", "alpha")
    world.add_task("t2", "gamma", after=("t0",))
    keeper = world.keeper()
    world.start_working(keeper, "groundwork", "alpha")
    assert world.driver.started_names() == ["groundwork", "alpha"]

    world.driver.sign_in_needed = True
    world.driver.finish("groundwork")
    for _ in range(4):
        world.clock.advance(60)
        world.driver.progress("alpha")
        keeper.tick()

    assert world.driver.started_names() == ["groundwork", "alpha"]
    assert len(world.events("sign-in-needed")) == 1
    assert world.ready_ids() == ["t2"], "the task that could not start must be unclaimed"
    assert world.driver.stopped == []
    assert world.run(keeper, "alpha")["state"] == "working"
    assert world.events("failure") == []

    world.driver.sign_in_needed = False
    for _ in range(60):
        world.clock.advance(60)
        world.driver.progress("alpha")
        keeper.tick()

    assert world.driver.started_names() == ["groundwork", "alpha", "gamma"]
    assert [event["workstream"] for event in world.events("start")] == [
        "groundwork", "alpha", "gamma"]
    assert len(world.events("sign-in-needed")) == 1


def test_a_validator_seat_that_cannot_be_woken_and_resumed_refuses_the_start(world):
    """Catches a build started with a Validator the keeper could never wake or resume (so
    it could not be kept alive at all), the task left claimed by a build that never
    began, further starts attempted in the same pass, the refusal repeated on every pass,
    and running builds disturbed. Starts come back once the seat is supported."""
    world.add_task("t0", "groundwork")
    world.add_task("t1", "alpha")
    world.add_task("t2", "gamma", after=("t0",))
    world.add_task("t3", "delta", after=("t0",))
    keeper = world.keeper(slots=4)
    world.start_working(keeper, "groundwork", "alpha")

    world.driver.validator_unsupported = True
    world.driver.finish("groundwork")
    for _ in range(4):
        world.clock.advance(60)
        world.driver.progress("alpha")
        keeper.tick()

    assert world.driver.started_names() == ["groundwork", "alpha"]
    assert "delta" not in world.driver.start_attempts, (
        "after the refusal nothing further may be started in that pass")
    [refused] = world.events("start-refused")
    assert (refused["workstream"], refused["task"]) == ("gamma", "t2")
    assert refused["detail"]["reason"] == "validator-unsupported"
    assert world.ready_ids() == ["t2", "t3"], "the refused task must be unclaimed again"
    assert set(world.states(keeper)) == {"groundwork", "alpha"}
    assert world.run(keeper, "alpha")["state"] == "working"
    assert world.driver.stopped == [] and world.events("failure") == []
    assert world.events("sign-in-needed") == []

    world.driver.validator_unsupported = False
    for _ in range(60):
        world.clock.advance(60)
        world.driver.progress("alpha")
        keeper.tick()

    assert sorted(world.driver.started_names()[2:]) == ["delta", "gamma"]
    assert len(world.events("start-refused")) == 1


def test_a_machine_whose_setup_refuses_runs_claims_nothing_and_says_so_once(world, monkeypatch):
    """Catches a refused setup told as a missing sign-in, which sends the operator to the wrong
    repair, and one told again for every task or pass."""
    three_tasks(world)

    def refuse() -> None:
        raise StartBlocked("setup-refused", reason="no agent is set up", agent="codex")

    monkeypatch.setattr(world.driver, "check", refuse)
    source = DroppedReplies(world.source())
    keeper = world.keeper(source=source)
    keeper.tick()
    world.source().claim("t1", "host-b:keeper", branch="keeper/alpha", lease_seconds=10**6)
    world.pass_time(keeper, 1000)

    assert source.calls == []
    assert [e["kind"] for e in world.events()] == ["start-refused"]
    assert world.events()[0]["detail"] == {"reason": "setup-refused", "agent": "codex"}

    monkeypatch.setattr(world.driver, "check", lambda: None)
    keeper.tick()
    assert ("claim", "t2") in source.calls, "it goes on without a restart once that is fixed"


def test_with_an_unsupported_validator_nothing_is_claimed_and_it_is_said_once(
        world, monkeypatch):
    """Catches a keeper that takes the next task and hands it back on every pass, which fills
    the ledger with claims and keeps the task from a machine that could build it. The setting is
    the machine's, so another task at the front is no news. The real driver reads it."""
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "codex")
    three_tasks(world)
    world.driver = FactoryDriver(world.home)
    source = DroppedReplies(world.source())
    keeper = world.keeper(source=source)
    keeper.tick()
    world.source().claim("t1", "host-b:keeper", branch="keeper/alpha", lease_seconds=10**6)
    world.pass_time(keeper, 1000)

    assert source.calls == []
    assert [e["kind"] for e in world.events()] == ["start-refused"]
    assert world.events()[0]["detail"] == {"reason": "validator-unsupported", "agent": "codex"}
    assert not (world.home / "repos").exists()

    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "claude")
    monkeypatch.setattr(keeper_driver, "_start", lambda *_: None)  # No seat opens in a test.
    keeper.tick()
    assert ("claim", "t2") in source.calls, "it goes on without a restart once that is fixed"


def test_a_run_waiting_on_an_answer_keeps_its_slot_while_no_other_work_is_ready(world):
    """Catches a build that asked a question being chased or restarted for its silence,
    losing its task while it waits, or its question being logged again on every pass."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=1000, answer_seconds=500)
    world.start_working(keeper, "alpha")
    question = "Which region should the totals use: billing or shipping?"

    world.driver.runs["alpha"].question = question
    keeper.tick()
    world.pass_time(keeper, 5000)

    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["question"]) == ("waiting", question)
    assert keeper.list()["occupied"] == 1
    [asked] = world.events("question")
    assert (asked["workstream"], asked["detail"]["from"], asked["detail"]["text"]) == (
        "alpha", "run", question)
    assert world.events("restart") == [] and world.events("parked") == []
    assert world.driver.stopped == [] and world.driver.resumed == []
    assert world.holder("t1") == world.worker

    world.driver.runs["alpha"].question = None
    world.driver.progress("alpha")
    keeper.tick()
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["question"]) == ("working", None)
    assert world.events("unparked") == []


def test_a_held_run_with_an_open_question_shows_it_and_is_held_again_once_it_clears(world):
    """Catches a build stuck at a question before it has explained anything (a seat asking
    whether to trust a folder, say) looking merely held, so nobody knows it needs an
    answer; being chased or restarted for it; losing its task; and, worst, coming out of
    the question as working, which would let a Coder and Tester start unaccepted."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1, lease_seconds=2000, quiet_seconds=1000, answer_seconds=500)
    keeper.tick()
    run_root = world.home / "runs" / "alpha"
    assert world.run(keeper, "alpha")["state"] == "held"
    question = "Do you trust the files in this folder?"

    world.driver.runs["alpha"].question = question
    keeper.tick()
    world.pass_time(keeper, 5000)

    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["question"]) == ("waiting", question)
    [asked] = world.events("question")
    assert (asked["workstream"], asked["detail"]["from"], asked["detail"]["text"]) == (
        "alpha", "run", question)
    assert world.events("restart") == [] and world.events("failure") == []
    assert world.driver.stopped == [] and world.driver.resumed == []
    assert world.holder("t1") == world.worker
    assert hold_state(run_root) == "held", "a question must not release the hold"

    world.driver.runs["alpha"].question = None
    keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "held", "held at once, never working"
    world.pass_time(keeper, 500)

    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["question"]) == ("held", None)
    assert hold_state(run_root) == "held"
    assert len(world.events("question")) == 1 and world.events("restart") == []
    assert world.holder("t1") == world.worker


def test_a_never_accepted_run_with_an_open_question_keeps_its_slot_and_is_not_parked(world):
    """Catches the slot limit meaning nothing: a build blocked before any work exists (a
    seat's trust question, say) gives up its slot, the next task starts and stops at the
    same question, and so on until every ready task is started at once, each idle. Such a
    build waits in its slot; only an accepted build may be parked."""
    three_tasks(world)
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=10**6)
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]

    world.driver.runs["alpha"].question = "Do you trust the files in this folder?"
    keeper.tick()
    keeper.tick()
    world.pass_time(keeper, 3000)

    assert world.driver.started_names() == ["alpha"], "the slot must not be given away"
    assert world.run(keeper, "alpha")["state"] == "waiting"
    assert world.events("parked") == []
    assert keeper.list()["occupied"] == 1
    assert world.ready_ids() == ["t2", "t3"]
    assert world.holder("t1") == world.worker
    assert world.driver.stopped == [] and world.driver.resumed == []


def test_a_waiting_run_gives_its_slot_to_ready_work_and_works_again_when_answered(world):
    """Catches a slot idling behind an unanswered question while approved work is ready; a
    parked build being stopped or losing its task; an answered build made to wait for a
    slot instead of carrying on; and new work started ahead of it while the machine is
    over its slots."""
    three_tasks(world)
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    assert world.driver.started_names() == ["alpha"]
    question = "May the empty basket total be zero?"

    world.driver.runs["alpha"].question = question
    keeper.tick()
    keeper.tick()
    for _ in range(30):
        world.driver.progress("beta")
        world.pass_time(keeper, 100)

    assert world.driver.started_names() == ["alpha", "beta"]
    [parked] = world.events("parked")
    assert parked["workstream"] == "alpha"
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["question"]) == ("parked", question)
    assert keeper.list()["occupied"] == 1
    assert world.holder("t1") == world.worker, "a parked build keeps its task"

    world.driver.runs["alpha"].question = None
    world.driver.progress("alpha")
    keeper.tick()

    assert world.run(keeper, "alpha")["state"] == "working"
    [unparked] = world.events("unparked")
    assert unparked["workstream"] == "alpha"
    assert keeper.list()["occupied"] == 2
    assert world.driver.stopped == [], "nothing is stopped to make room"

    world.driver.finish("beta")
    for _ in range(3):
        world.clock.advance(100)
        world.driver.progress("alpha")
        keeper.tick()
    assert keeper.list()["occupied"] == 1
    assert world.driver.started_names() == ["alpha", "beta"], (
        "one slot, one working build: the third task must wait")

    world.driver.finish("alpha")
    keeper.tick()
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "beta", "gamma"]
    assert world.driver.stopped == [] and world.driver.resumed == []
