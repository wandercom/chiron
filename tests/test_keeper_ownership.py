"""Never two copies of a build, and never the wrong owner.

Invariant: a task is started only by the keeper that got its claim; a keeper rebuilt on the
same home continues the runs it has on record and starts none of them twice; a keeper whose
claim went to another owner stops its local run, keeps the work and never takes the task
back; a claim is kept by progress or a declared wait, never by a process merely being
alive; a run whose claim cannot be renewed stops before the claim ends; and a task whose
run may still be working goes to nobody else until that run is confirmed stopped, by its own
keeper or by a person, and says whose word it waits for.

Real: the keeper, the file work source shared by every keeper in a test, git, the file
system. Doubles: the run driver (it scripts what each run looks like and records starts,
resumes and stops, which are the promised outcomes here) and the clock.
"""

from __future__ import annotations

import pytest

from harness.keeper import Refused, hold_state
from harness.keeper_prepare import claim_ending
from tests.keeper_support import (
    DroppedReplies,
    OvertakenSource,
    SlowAfterClaim,
    SwitchableSource,
    World,
)

OTHER = "host-b:keeper"


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def test_a_second_keeper_on_the_same_tasks_file_starts_nothing_the_first_claimed(world):
    """Catches two machines building one task: the keeper that lost the claim must not
    prepare or start anything, and must not report the lost race as a failure."""
    world.add_task("t1", "alpha")
    second = world.sibling("keeper-home-b", OTHER)
    first_keeper, second_keeper = world.keeper(), second.keeper()

    first_keeper.tick()
    second_keeper.tick()
    second_keeper.tick()
    first_keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert second.driver.started == []
    assert not (second.home / "repos" / "alpha").exists()
    assert not (second.home / "handover" / "alpha").exists()
    kinds = {event["kind"] for event in second.events()}
    assert not kinds & {"start", "start-refused", "failure"}, kinds
    assert world.holder("t1") == world.worker


def test_a_task_offered_as_ready_but_claimed_first_by_another_is_not_built(world):
    """Catches the keeper building a task it was offered but did not get: between the
    offer and the claim another machine took it, the claim is refused as held, and a
    keeper that carries on regardless makes the second copy. Nothing may be prepared or
    started for it, it is not a failure, and the task behind it still starts.

    The test first shows the keeper really was offered the task, so it reached the claim."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    source = OvertakenSource(world.source(), world.source(), worker=OTHER, tasks=("t1",))
    keeper = world.keeper(source=source)

    keeper.tick()
    keeper.tick()
    world.pass_time(keeper, 300)

    assert source.offered[0] == ["t1", "t2"], "the keeper must have been offered t1"
    assert world.driver.started_names() == ["beta"]
    for folder in ("repos", "handover", "runs"):
        assert not (world.home / folder / "alpha").exists(), f"{folder}/alpha was prepared"
    assert set(world.states(keeper)) == {"beta"}
    assert all(event["workstream"] != "alpha" for event in world.events()), world.events()
    assert not {event["kind"] for event in world.events()} & {"failure", "start-refused"}
    assert world.holder("t1") == OTHER, "the other machine's claim must be left alone"
    assert world.holder("t2") == world.worker


def test_two_keepers_sharing_a_tasks_file_start_each_task_exactly_once(world):
    """Catches a task started twice, or dropped, when two keepers divide one list."""
    for task_id, name in (("t1", "alpha"), ("t2", "beta"), ("t3", "gamma")):
        world.add_task(task_id, name)
    second = world.sibling("keeper-home-b", OTHER)
    first_keeper, second_keeper = world.keeper(slots=1), second.keeper(slots=3)

    for _ in range(3):
        first_keeper.tick()
        second_keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert sorted(second.driver.started_names()) == ["beta", "gamma"]
    assert world.ready_ids() == []


def test_a_rebuilt_keeper_continues_its_runs_and_starts_none_twice(world):
    """Catches a killed keeper (or a rebooted machine) coming back and starting second
    copies of builds that are still running, forgetting them, or rewriting its event log."""
    for task_id, name in (("t1", "alpha"), ("t2", "beta"), ("t3", "gamma")):
        world.add_task(task_id, name)
    world.start_working(world.keeper(slots=2), "alpha")
    log_before = (world.home / "events.jsonl").read_bytes()

    rebuilt = world.keeper(slots=2)
    rebuilt.tick()
    rebuilt.tick()

    assert world.driver.started_names() == ["alpha", "beta"]
    assert world.driver.resumed == [] and world.driver.stopped == []
    assert world.states(rebuilt) == {"alpha": "working", "beta": "held"}
    assert rebuilt.list()["occupied"] == 2
    assert (world.home / "events.jsonl").read_bytes().startswith(log_before)

    world.driver.finish("alpha")
    rebuilt.tick()
    rebuilt.tick()
    assert world.driver.started_names() == ["alpha", "beta", "gamma"]


def test_a_rebuilt_keeper_resumes_a_run_that_died_while_it_was_away(world):
    """Catches a build that died during the outage being started afresh (losing its work
    and conversation) or left dead."""
    world.add_task("t1", "alpha")
    world.start_working(world.keeper(), "alpha")
    world.driver.kill("alpha")

    rebuilt = world.keeper()
    rebuilt.tick()

    assert world.driver.started_names() == ["alpha"]
    assert world.driver.resumed == ["alpha"]
    [restart] = world.events("restart")
    assert restart["workstream"] == "alpha"
    assert (restart["detail"]["attempt"], restart["detail"]["why"]) == (1, "dead")


def test_the_restart_budget_is_not_refilled_by_rebuilding_the_keeper(world):
    """Catches a crash loop without end: a keeper that forgets how often it restarted a
    build each time it is itself restarted."""
    world.add_task("t1", "alpha")
    world.start_working(world.keeper(max_restarts=2), "alpha")

    for _ in range(4):
        world.driver.kill("alpha")
        rebuilt = world.keeper(max_restarts=2)
        rebuilt.tick()

    assert world.driver.resumed == ["alpha", "alpha"]
    assert len(world.events("failure")) == 1
    assert world.run(rebuilt, "alpha")["state"] == "failed"


def _hand_to_another(world: World) -> None:
    """A person gives the silent machine's task up, and another machine takes it."""
    with pytest.raises(Refused, match="held-by"):
        world.source().claim("t1", OTHER, branch="keeper/alpha", lease_seconds=600)
    [row] = world.source().silent()
    world.source().break_glass("t1", run=row["run"], by="ada", why="that machine is off")
    world.source().claim("t1", OTHER, branch="keeper/alpha", lease_seconds=10**6)


def _lapse_and_lose(world: World, keeper) -> None:
    """A build goes quiet, one late pass lets its lease run out, and its task is given up."""
    world.pass_time(keeper, 400)
    world.clock.advance(210)
    assert world.driver.stopped == []
    _hand_to_another(world)


def _lose_the_claim(world: World, keeper, *, by_sleeping: bool) -> None:
    """Let the keeper's lease on t1 lapse and have another machine take the task."""
    if by_sleeping:
        world.clock.advance(4000)
        _hand_to_another(world)
    else:
        _lapse_and_lose(world, keeper)


@pytest.mark.parametrize("by_sleeping", [False, True], ids=["refresh-refused", "after-a-sleep"])
def test_a_run_whose_claim_went_to_another_owner_is_stopped_and_its_work_kept(
        world, by_sleeping):
    """Catches two machines carrying on with one task after a lease lapsed: the local run
    must be stopped (not resumed, not restarted), its files kept, the new owner's claim left
    alone, the loss reported with the new owner's name, and the slot given to other work.

    The first case finds out when a refresh is refused after new progress; the second when
    the machine wakes from a sleep longer than the lease, with no progress at all."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    work = world.home / "repos" / "alpha" / "unfinished-work.txt"
    work.write_text("half a feature\n", encoding="utf-8")
    _lose_the_claim(world, keeper, by_sleeping=by_sleeping)
    if not by_sleeping:
        world.driver.progress("alpha")

    keeper.tick()
    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.driver.stopped == ["alpha"]
    assert world.driver.resumed == []
    [lost] = world.events("claim-lost")
    assert (lost["workstream"], lost["task"]) == ("alpha", "t1")
    assert lost["detail"]["holder"] == OTHER
    assert world.run(keeper, "alpha")["state"] == "lost"
    assert work.read_text(encoding="utf-8") == "half a feature\n"
    assert (world.home / "handover" / "alpha").is_dir()
    assert world.holder("t1") == OTHER
    assert world.driver.started_names() == ["alpha", "beta"], "the freed slot takes the next task"
    assert world.events("failure") == []


def test_a_run_that_is_merely_alive_is_stopped_before_its_claim_ends(world):
    """Catches a liveness heartbeat, where a hung build whose process is still running
    holds its task forever, and catches the hung build still running when its claim ends,
    so another machine works beside it. It is restarted from the ordinary budget, and once
    that is spent another machine can take the task.

    The run is first held for a while, where its claim is rightly kept without a lease;
    that protection must end once it is accepted and working."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6, max_restarts=1)
    keeper.tick()
    world.pass_time(keeper, 300)
    keeper.accept("alpha", by="owner", source="explained back in the planning talk")
    keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "working"

    for _ in range(5):
        world.pass_time(keeper, 100)
        if world.driver.stopped:
            break
    assert world.driver.stopped == ["alpha"]
    assert world.source().holder("t1") == world.worker, "stopped while the claim still held"
    [restart] = world.events("restart")
    assert (restart["detail"]["attempt"], restart["detail"]["why"]) == (1, "no-progress")

    world.pass_time(keeper, 1500)

    assert not world.driver.runs["alpha"].alive
    assert world.driver.resumed == ["alpha"]
    assert len(world.events("failure")) == 1
    assert world.holder("t1") is None


def test_a_run_that_makes_progress_keeps_its_claim(world):
    """Catches a working build losing its task to another machine because its progress
    did not refresh the claim."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")

    for _ in range(15):
        world.clock.advance(100)
        world.driver.progress("alpha")
        keeper.tick()

    assert world.holder("t1") == world.worker
    assert world.events("claim-lost") == []


def test_a_run_held_for_acceptance_keeps_its_claim_without_being_chased(world):
    """Catches a build that is only waiting for a person to accept its explanation losing
    its task, being asked what it is waiting on, or being restarted. It waits for a person
    only once its explanation is open as a question."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=1000, answer_seconds=500)
    keeper.tick()
    world.driver.runs["alpha"].question = "I will build the total. Is that right?"

    world.pass_time(keeper, 6000)

    assert world.holder("t1") == world.worker
    assert world.run(keeper, "alpha")["state"] == "waiting"
    assert [event["detail"]["from"] for event in world.events("question")] == ["run"]
    assert world.events("restart") == []
    assert world.driver.stopped == [] and world.driver.resumed == []


def test_a_silent_run_that_has_asked_nobody_anything_is_idle_not_waiting(world):
    """Catches a build that never explained itself sitting held for good: nobody was asked,
    so nobody will answer, yet its claim is kept and its slot is taken. It must be asked,
    then restarted from the ordinary budget, then given back, and stay held throughout."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, lease_seconds=10**6, quiet_seconds=1000,
                          answer_seconds=500, max_restarts=1)
    keeper.tick()
    told_before = len(world.driver.messages_for("alpha"))
    world.pass_time(keeper, 1100)

    [asked] = world.events("question")
    assert asked["detail"]["from"] == "keeper"
    assert len(world.driver.messages_for("alpha")) == told_before + 1
    assert world.run(keeper, "alpha")["state"] == "quiet"

    world.pass_time(keeper, 500)
    assert world.driver.resumed == ["alpha"]
    assert hold_state(world.home / "runs" / "alpha") == "held", "asking releases no hold"

    world.pass_time(keeper, 1700)
    assert len(world.events("failure")) == 1
    assert world.holder("t1") is None
    assert world.driver.started_names() == ["alpha", "beta"], "the slot goes to other work"


def test_an_accepted_answer_to_the_keepers_question_puts_a_held_run_to_work(world):
    world.add_task("t1", "alpha")
    keeper = world.keeper(quiet_seconds=1000, answer_seconds=500)
    keeper.tick()
    world.pass_time(keeper, 1100)
    keeper.accept("alpha", by="owner", source="explained back in the planning talk")
    assert world.run(keeper, "alpha")["state"] == "working"
    world.pass_time(keeper, 600)
    assert world.driver.stopped == []


def _bring_alpha_to(world: World, keeper, state: str) -> None:
    """Put the build of t1 into one of the live states, by conditions only."""
    keeper.tick()
    if state == "held":
        return
    keeper.accept("alpha", by="owner", source="explained back in the planning talk")
    keeper.tick()
    if state == "quiet":
        world.pass_time(keeper, 1000)
    elif state in ("waiting", "parked"):
        world.driver.runs["alpha"].question = "Which region?"
        keeper.tick()
        keeper.tick()
    elif state == "limit":
        world.driver.runs["alpha"].usage_limit = True
        keeper.tick()
    elif state == "dead":
        world.driver.sign_in_needed = True
        world.driver.kill("alpha")
        keeper.tick()
        world.driver.sign_in_needed = False


@pytest.mark.parametrize(
    "state", ["held", "working", "quiet", "waiting", "parked", "limit", "dead"])
def test_a_task_given_to_another_worker_stops_the_local_run_in_whatever_state_it_is(
        world, state):
    """Catches two machines building one task because the keeper only finds out who owns
    it at certain moments (after new progress, or after a long sleep). Here the task goes
    to another worker with no progress at all and one pass 100 s later, well inside a
    sleep gap: the very next pass must stop the local run, keep its work, say who has the
    task now and free the slot, and it must not resume, restart or fail the run.

    Each case first shows the run really was in the named state."""
    world.add_task("t1", "alpha")
    if state == "parked":
        world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, quiet_seconds=1000, answer_seconds=10**6,
                          lease_seconds=10**6)
    _bring_alpha_to(world, keeper, state)
    assert world.run(keeper, "alpha")["state"] == state
    work = world.home / "repos" / "alpha" / "unfinished-work.txt"
    work.write_text("half a feature\n", encoding="utf-8")
    stopped_before = list(world.driver.stopped)
    checked_before = list(world.driver.confirmed)

    world.hand_to("t1", "alpha", OTHER)
    world.clock.advance(100)
    keeper.tick()

    assert world.run(keeper, "alpha")["state"] == "lost"
    if state == "dead":  # its Validator is gone already: what is left of it is looked for
        assert world.driver.confirmed == [*checked_before, "alpha"]
    else:
        assert world.driver.stopped == [*stopped_before, "alpha"]
    ended = list(world.driver.stopped)
    keeper.tick()
    world.pass_time(keeper, 200)

    assert world.driver.stopped == ended
    assert world.driver.resumed == []
    [lost] = world.events("claim-lost")
    assert (lost["workstream"], lost["task"]) == ("alpha", "t1")
    assert lost["detail"]["holder"] == OTHER
    assert world.run(keeper, "alpha")["state"] == "lost"
    assert work.read_text(encoding="utf-8") == "half a feature\n"
    assert (world.home / "handover" / "alpha").is_dir()
    assert (world.home / "runs" / "alpha").is_dir()
    assert world.holder("t1") == OTHER, "the new owner's claim must be left alone"
    assert world.events("failure") == [] and world.events("restart") == []
    assert keeper.list()["occupied"] == (1 if state == "parked" else 0), "the slot is freed"
    assert world.driver.started_names() == (
        ["alpha", "beta"] if state == "parked" else ["alpha"])


def test_a_lapsed_claim_taken_by_another_is_noticed_on_the_next_pass_without_progress(
        world):
    """Catches the window in which a quiet build and the machine that took its task both
    run: no new progress to trigger a refresh, and a gap between passes (290 s) too
    short to count as a sleep. The loss must still be acted on at that next pass, and the
    freed slot goes to the next task."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    _lapse_and_lose(world, keeper)

    world.clock.advance(80)
    keeper.tick()

    assert world.driver.stopped == ["alpha"]
    assert world.run(keeper, "alpha")["state"] == "lost"
    [lost] = world.events("claim-lost")
    assert lost["detail"]["holder"] == OTHER
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "beta"]
    assert world.driver.resumed == []
    assert world.holder("t1") == OTHER


def test_a_dead_run_whose_task_went_to_another_is_not_resumed(world):
    """Catches the second copy made by a restart: the build died, and in the same moment
    its task already belongs to another machine. Ownership is read before the resume, so
    no resume happens and no restart is recorded or spent."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    _lapse_and_lose(world, keeper)
    world.driver.kill("alpha")

    world.clock.advance(80)
    keeper.tick()
    keeper.tick()
    world.pass_time(keeper, 300)

    assert world.driver.resumed == []
    assert world.events("restart") == [] and world.events("failure") == []
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["restarts"]) == ("lost", 0)
    [lost] = world.events("claim-lost")
    assert lost["detail"]["holder"] == OTHER
    assert world.holder("t1") == OTHER


def _give_up_the_claim(world: World) -> None:
    world.give_up("t1", "alpha")


def test_a_dead_run_whose_claim_was_given_up_takes_it_back_before_it_resumes(world):
    """Catches a build restarted with nobody holding its task, so another machine can
    start the same work beside it."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1)
    world.start_working(keeper, "alpha")
    _give_up_the_claim(world)
    world.driver.kill("alpha")
    keeper.tick()

    assert world.driver.resumed == ["alpha"]
    assert world.holder("t1") == world.worker


def test_a_dead_run_is_not_resumed_on_terms_that_changed_after_its_claim_was_given_up(world):
    """Catches a restart that carries on with old instructions once the task says
    something else and is no longer this machine's."""
    entry = world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1)
    world.start_working(keeper, "alpha")
    _give_up_the_claim(world)
    entry["title"] = "Build something else"
    world.write_tasks()
    world.driver.kill("alpha")
    keeper.tick()

    assert world.driver.resumed == []
    assert world.run(keeper, "alpha")["state"] == "lost"
    assert world.holder("t1") is None


def test_a_dead_run_waits_while_nobody_can_say_who_holds_its_task(world):
    """Catches a restart made blind during an outage. It must resume once the source
    answers, with no restart spent on the wait."""
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(slots=1, source=source)
    world.start_working(keeper, "alpha")
    source.reachable = False
    world.driver.kill("alpha")
    world.pass_time(keeper, 300)

    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["restarts"]) == ("dead", 0)
    assert world.driver.resumed == []
    source.reachable = True
    keeper.tick()
    assert world.driver.resumed == ["alpha"]


def test_a_quiet_run_is_not_stopped_while_nobody_can_say_who_holds_its_task(world):
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(source=source, quiet_seconds=1000, answer_seconds=500)
    world.start_working(keeper, "alpha")
    world.pass_time(keeper, 1100)
    source.reachable = False
    world.pass_time(keeper, 900)
    assert world.driver.stopped == [] and world.driver.resumed == []


def test_a_run_whose_terms_changed_while_it_was_silent_is_stopped_and_handed_back(world):
    """Catches a machine that comes back and carries on with old instructions, and one that
    stops such a run but keeps its task from everybody for good."""
    entry = world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    entry["title"] = "Build something else"
    world.write_tasks()
    world.clock.advance(4000)
    keeper.tick()

    assert world.driver.stopped == ["alpha"] and world.driver.resumed == []
    assert world.run(keeper, "alpha")["state"] == "lost"
    assert world.holder("t1") is None


def test_a_run_that_completes_after_its_lease_ran_out_still_finishes_its_task(world):
    """Catches finished work being recorded as lost, and built again elsewhere."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    world.clock.advance(700)
    assert [row["task"] for row in world.source().silent()] == ["t1"], "its lease ran out"
    world.driver.finish("alpha")
    keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "finished"
    assert world.holder("t1") == "<already-done>"


def test_a_run_stops_before_its_claim_ends_in_an_outage_and_carries_on_afterwards(world):
    """Catches two machines building one task: the source is out of reach, so the claim
    cannot be renewed, and the moment it ends another machine may take the task. The local
    run must already have stopped by then. An outage is not the build's fault, so carrying
    on afterwards spends no restart."""
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(source=source, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    source.reachable = False

    for _ in range(11):
        world.driver.progress("alpha")
        world.pass_time(keeper, 50)
    assert world.source().holder("t1") == world.worker
    assert world.driver.stopped == ["alpha"], "stopped while the claim still held"
    world.pass_time(keeper, 3000)
    assert world.driver.stopped == ["alpha"] and world.driver.resumed == []

    source.reachable = True
    keeper.tick()

    assert world.driver.resumed == ["alpha"]
    assert world.holder("t1") == world.worker
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["restarts"]) == ("working", 0)
    [restart] = world.events("restart")
    assert restart["detail"]["why"] == "claim-ended"


def test_a_started_task_waits_for_its_own_machine_however_long_an_outage_lasts(world):
    """Catches a second build started because a lease ended, which shows only that the first
    machine went quiet. The second machine starts nothing and says whose word it waits for,
    and the first one carries on with its own build when it is back."""
    world.add_task("t1", "alpha")
    second = world.sibling("keeper-home-b", OTHER)
    second.clock = world.clock
    source = SwitchableSource(world.source())
    first_keeper = world.keeper(source=source, lease_seconds=600, quiet_seconds=10**6)
    second_keeper = second.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(first_keeper, "alpha")
    source.reachable = False

    for _ in range(80):
        world.clock.advance(10)
        first_keeper.tick()
        second_keeper.tick()
    assert world.driver.stopped == ["alpha"]
    assert second.driver.start_attempts == []
    [waits] = second.events("not-confirmed-stopped")
    assert (waits["task"], waits["detail"]["holder"]) == ("t1", world.worker)
    [listed] = second_keeper.list()["silent"]
    assert (listed["task"], listed["holder"]) == ("t1", world.worker)

    source.reachable = True
    first_keeper.tick()
    second_keeper.tick()
    assert world.driver.resumed == ["alpha"]
    assert second_keeper.list()["silent"] == [] and second.driver.start_attempts == []


def test_a_task_goes_to_the_next_machine_once_its_keeper_has_seen_the_run_stop(world):
    """Catches a task stranded for good: a keeper that comes back and gives its run up hands
    the task over, because by then it has checked that the run is gone."""
    world.add_task("t1", "alpha")
    second = _rival(world)
    first_keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    second_keeper = second.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(first_keeper, "alpha")
    world.clock.advance(100_000)
    second_keeper.tick()
    assert second.driver.start_attempts == []

    first_keeper.stop("alpha")
    second_keeper.tick()
    assert _running(world, second) == 1
    assert second.driver.started_names() == ["alpha"]


def test_breaking_the_glass_is_its_own_recorded_step(world):
    """Catches a task nobody can ever take again, a word taken while the run is still being
    kept alive or from the machine that is running it, a guess at the run, and a record that
    reads as if the run had been seen to stop."""
    world.add_task("t1", "alpha")
    second = _rival(world)
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    second_keeper = second.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    word = {"by": "ada", "why": "the laptop is in the river"}
    with pytest.raises(Refused, match="held-by"):
        second_keeper.break_glass("t1", run="guess", **word)
    world.clock.advance(601)
    second_keeper.tick()
    [listed] = second_keeper.list()["silent"]
    word["run"] = listed["run"]
    with pytest.raises(Refused, match="running-here"):
        keeper.break_glass("t1", **word)
    with pytest.raises(Refused, match="stop-not-verified"):
        second_keeper.break_glass("t1", **{**word, "run": "guess"})
    assert second.driver.start_attempts == []
    second_keeper.break_glass("t1", **word)
    with pytest.raises(Refused, match="nothing-kept"):
        second_keeper.break_glass("t1", **word)
    second_keeper.tick()
    assert second.driver.started_names() == ["alpha"]
    [broken] = second.events("break-glass")
    assert broken["detail"] == {**word, "may_overlap": True}


def test_a_run_that_was_stopped_and_started_again_has_to_stop_again(world):
    """Catches a hand-back that vouches for a stop from before the run was resumed."""
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(source=source, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    source.reachable = False
    world.pass_time(keeper, 800)
    source.reachable = True
    keeper.tick()
    assert world.driver.stopped == ["alpha"] == world.driver.resumed
    with pytest.raises(Refused, match="stop-not-verified"):
        keeper._release(keeper.runs["alpha"], "given up without looking")
    assert world.source().holder("t1") == world.worker


def test_a_live_run_whose_claim_was_given_up_is_kept_again_once_it_is_claimed_again(world):
    """Catches a live run whose task lapses with the next lease, because taking the claim
    back did not say which run it is for."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    world.give_up("t1", "alpha")
    keeper.tick()
    world.clock.advance(10**6)
    assert world.holder("t1") == world.worker


def test_a_keeper_that_dies_right_after_its_claim_is_kept_starts_that_run(world):
    """Catches a task stranded because the keeper forgot which run it had it kept for."""
    world.add_task("t1", "alpha")

    class DiesOnceKept(SwitchableSource):
        def claim(self, *args, keep=None, **kwargs):
            super().claim(*args, keep=keep, **kwargs)
            if keep:
                raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        world.keeper(source=DiesOnceKept(world.source())).tick()
    assert world.driver.start_attempts == []
    keeper = world.keeper()
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]
    keeper.stop("alpha")
    assert world.holder("t1") is None


def test_a_keeper_that_dies_before_it_launches_strands_nothing(world):
    """Catches a task held for good by a machine that never started anything for it."""
    world.add_task("t1", "alpha")

    def die():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        world.keeper(source=SlowAfterClaim(world.source(), die), lease_seconds=600).tick()
    second = _rival(world)
    second_keeper = second.keeper(lease_seconds=600)
    second_keeper.tick()
    assert second.driver.start_attempts == []
    world.clock.advance(601)
    second_keeper.tick()
    assert second.driver.started_names() == ["alpha"]


def _rival(world: World) -> World:
    second = world.sibling("keeper-home-b", OTHER)
    second.clock = world.clock
    return second


def _running(*worlds: World) -> int:
    return sum(w.driver.runs["alpha"].alive for w in worlds if "alpha" in w.driver.runs)


def test_a_start_that_took_too_long_to_prepare_does_not_join_the_next_owner(world):
    """Catches a launch on an old claim: the clone outlasts it, another machine gets the
    task and starts it, and then the first machine finishes cloning and starts it too."""
    world.add_task("t1", "alpha")
    second = _rival(world)
    second_keeper = second.keeper(lease_seconds=600)

    def meanwhile():
        world.clock.advance(601)
        second_keeper.tick()
        assert second.driver.started_names() == ["alpha"]

    keeper = world.keeper(source=SlowAfterClaim(world.source(), meanwhile), lease_seconds=600)
    keeper.tick()
    keeper.tick()

    assert world.driver.start_attempts == []
    assert _running(world, second) == 1
    assert world.holder("t1") == OTHER, "their claim is left alone"


@pytest.mark.parametrize("after", [599, 601], ids=["claim-good", "claim-lapsed"])
def test_a_slow_preparation_nobody_overtook_starts_once_under_a_whole_claim(world, after):
    world.add_task("t1", "alpha")
    source = SlowAfterClaim(world.source(), lambda: world.clock.advance(after))
    keeper = world.keeper(source=source, lease_seconds=600)
    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert not claim_ending(world.home / "runs" / "alpha", world.clock().timestamp() + 400)


def test_nothing_starts_when_the_claim_cannot_be_checked_after_preparing(world):
    world.add_task("t1", "alpha")

    def meanwhile():
        source.reachable = False

    source = SlowAfterClaim(world.source(), meanwhile)
    keeper = world.keeper(source=source, lease_seconds=600)
    keeper.tick()
    assert world.driver.start_attempts == []

    source.reachable = True
    keeper.tick()
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]


@pytest.mark.parametrize("step", ["start", "resume"])
def test_a_launch_that_outlasted_its_claim_is_stopped_in_the_same_pass(world, step):
    """Catches a run left going because its launch, and not its preparation, was slow."""
    world.add_task("t1", "alpha")
    second = _rival(world)
    second_keeper = second.keeper(lease_seconds=600)
    keeper = world.keeper(lease_seconds=600, max_restarts=1)
    if step == "resume":
        world.start_working(keeper, "alpha")
        world.driver.kill("alpha")
    world.driver.meanwhile["alpha"] = lambda: world.clock.advance(500)
    keeper.tick()

    assert world.driver.stopped == ["alpha"] and _running(world) == 0
    keeper.tick()
    second_keeper.tick()
    assert _running(world) == 1 and second.driver.started == []
    assert world.run(keeper, "alpha")["restarts"] == (step == "resume"), "being slow is free"


def test_a_resume_renews_its_claim_first_however_old_the_pass_is(world):
    """Catches a resume that trusts the time its pass began. Here a slow start of one
    build uses up most of the claim of another that is waiting to be resumed."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    root = world.home / "runs" / "alpha"
    world.pass_time(keeper, 200)
    world.driver.kill("alpha")
    seen = []
    world.driver.meanwhile["alpha"] = lambda: seen.append(
        claim_ending(root, world.clock().timestamp() + 400))
    keeper.tick()
    assert seen == [False]


def test_a_failed_start_is_stopped_before_its_task_is_handed_back(world):
    """Catches a start that breaks after its agent is already running: handing the task
    back at once lets another machine start beside what is still going here."""
    world.add_task("t1", "alpha")
    second = _rival(world)
    second_keeper = second.keeper()
    world.driver.half_launched.add("alpha")
    keeper = world.keeper()
    keeper.tick()
    second_keeper.tick()

    assert world.driver.stopped == ["alpha"]
    assert second.driver.started_names() == ["alpha"]
    assert _running(world, second) == 1


def test_a_failed_start_that_cannot_be_stopped_keeps_its_claim_until_it_is(world):
    """Catches a hand-back on hope. The claim is kept for as long as the stop fails."""
    world.add_task("t1", "alpha")
    second = _rival(world)
    second_keeper = second.keeper(lease_seconds=600)
    world.driver.half_launched.add("alpha")
    world.driver.faults.add(("stop", "alpha"))
    keeper = world.keeper(lease_seconds=600)
    for _ in range(20):
        keeper.tick()
        second_keeper.tick()
        world.clock.advance(100)
    assert second.driver.started == [] and world.driver.resumed == []

    world.driver.faults.clear()
    world.driver.half_launched.clear()
    keeper.tick()
    second_keeper.tick()
    assert world.driver.stopped == ["alpha"] and world.driver.resumed == ["alpha"]
    assert _running(world, second) == 1 and second.driver.started == []
    assert world.events("failure") == []


def test_what_a_failed_resume_left_running_is_stopped_in_an_outage_too(world):
    """Catches a run on record as dead that is not, so its claim ending is ignored."""
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(source=source, lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    world.driver.kill("alpha")
    world.driver.half_launched.add("alpha")
    keeper.tick()
    assert _running(world) == 1 and world.run(keeper, "alpha")["state"] == "dead"

    source.reachable = False
    world.pass_time(keeper, 500)
    assert _running(world) == 0


def test_a_run_whose_keeper_died_while_starting_it_is_stopped_and_started_again(world):
    """Catches a run with no watcher: the watcher is the last thing a start brings up, so
    a run whose start was cut short has nothing to stop it when its claim ends."""
    world.add_task("t1", "alpha")

    def killed():
        world.driver.runs["alpha"].alive = True
        raise SystemExit

    world.driver.meanwhile["alpha"] = killed
    with pytest.raises(SystemExit):
        world.keeper().tick()
    assert _running(world) == 1

    keeper = world.keeper()
    keeper.tick()
    keeper.tick()
    assert world.driver.stopped == ["alpha"] and world.driver.resumed == ["alpha"]
    assert world.run(keeper, "alpha")["restarts"] == 0


def test_a_run_given_up_on_is_stopped_before_its_task_is_handed_back(world):
    """Catches a dead Validator taken for a dead run. Its other agents may still work."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(max_restarts=0)
    world.start_working(keeper, "alpha")
    world.driver.kill("alpha")
    world.driver.faults.add(("stop", "alpha"))
    keeper.tick()
    assert world.holder("t1") == world.worker and world.events("failure") == []

    world.driver.faults.clear()
    keeper.tick()
    assert world.driver.confirmed == ["alpha"]
    assert world.holder("t1") is None and len(world.events("failure")) == 1


def test_a_claim_too_short_to_stop_a_run_in_is_refused(world):
    """Catches a promise that cannot be kept: stopping a run takes the watcher's next
    look and a slow shutdown, and a claim shorter than that ends first."""
    with pytest.raises(Refused, match="lease-too-short"):
        world.keeper(lease_seconds=479)
    world.keeper(lease_seconds=480)


def test_each_run_is_told_when_to_stop_by_itself(world):
    """Catches a run left working while no keeper is there to stop it. The run's own
    watcher reads this time, so it has to follow every renewal, and go once the task is
    over so that nothing stops a run the owner carries on by hand."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=600, quiet_seconds=10**6)
    world.start_working(keeper, "alpha")
    root = world.home / "runs" / "alpha"

    def ending(seconds):
        return claim_ending(root, world.clock().timestamp() + seconds)

    assert ending(600) and not ending(0)
    world.pass_time(keeper, 400)
    assert ending(200)
    world.driver.progress("alpha")
    keeper.tick()
    assert not ending(200), "progress renewed the claim"
    keeper.stop("alpha")
    assert not ending(10**6)


def test_a_finished_task_whose_answer_was_lost_is_finished_not_lost(world):
    """Catches completed work being reported as taken away, because the source recorded
    it and only the reply went missing."""
    world.add_task("t1", "alpha")
    source = DroppedReplies(world.source(), "done")
    keeper = world.keeper(source=source)
    world.start_working(keeper, "alpha")
    world.driver.finish("alpha")

    keeper.tick()
    keeper.tick()

    assert world.run(keeper, "alpha")["state"] == "finished"
    assert len(world.events("finished")) == 1 and world.events("claim-lost") == []
