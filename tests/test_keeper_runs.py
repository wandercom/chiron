"""Keeping one run alive: the restart budget, and what must not spend it.

Invariant: a dead run is resumed, never started afresh, at most the budgeted number of
times in its life; then its claim is released with its branch and last note and the failure
is reported once. A run that closed is never resumed, and finishes its task only with
evidence. A usage limit
and a machine that slept cost no restart and raise no question. A quiet run is asked once
and is restarted only if it still shows nothing. One run's trouble never stops the keeper
from serving the others.

Real: the keeper, the file work source, git, the file system. Doubles: the run driver, which
scripts each run's state and records resumes, stops and deliveries (the promised outcomes),
and the clock, which is the only source of time.
"""

from __future__ import annotations

import json

import pytest

from harness.keeper import FactoryDriver
from tests.keeper_support import World


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def keeper_questions(world: World) -> list[dict]:
    return [event for event in world.events("question") if event["detail"]["from"] == "keeper"]


def test_a_dead_run_is_resumed_twice_then_released_and_reported_once(world):
    """Catches a crash loop that restarts a build without end, a build abandoned on its
    first death, a failed task left locked so nobody else can take it, the failure
    repeated on every pass, and a dead build's slot never being given to other work.

    Inferred: after the failure this keeper does not start the same task again by itself
    (the specification says it is reported once and resumed at most twice)."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper(slots=1, max_restarts=2)
    world.start_working(keeper, "alpha")

    for attempt in (1, 2):
        told_before = len(world.driver.messages_for("alpha"))
        world.driver.kill("alpha")
        keeper.tick()
        assert world.driver.resumed == ["alpha"] * attempt
        assert len(world.driver.messages_for("alpha")) > told_before, (
            "a resumed Validator must be told to read the handover again")
        keeper.tick()
    assert world.events("failure") == []
    assert world.driver.started_names() == ["alpha"]

    world.driver.kill("alpha")
    keeper.tick()
    world.pass_time(keeper, 500)

    assert world.driver.resumed == ["alpha", "alpha"]
    restarts = world.events("restart")
    assert [(event["detail"]["attempt"], event["detail"]["why"]) for event in restarts] == [
        (1, "dead"), (2, "dead")]
    [failure] = world.events("failure")
    assert (failure["workstream"], failure["task"]) == ("alpha", "t1")
    assert failure["detail"]["branch"] == "keeper/alpha"
    assert failure["detail"]["restarts"] == 2
    assert isinstance(failure["detail"]["note"], str)
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["restarts"]) == ("failed", 2)
    assert world.holder("t1") is None, "the claim must be released for another machine"
    assert world.driver.started_names() == ["alpha", "beta"]
    assert (world.home / "repos" / "alpha").is_dir()


def test_a_run_closed_without_evidence_leaves_its_task_open(world):
    """Catches an incomplete close counted as success, which starts work that depends on
    something nobody built. The task goes back with its reason and nothing resumes."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta", after=("t1",))
    keeper = world.keeper(slots=1)
    world.start_working(keeper, "alpha")
    world.driver.close("alpha")
    world.pass_time(keeper, 500)

    assert world.events("finished") == [] and world.driver.resumed == []
    [failure] = world.events("failure")
    assert failure["detail"]["note"] == "closed without completion evidence"
    assert world.run(keeper, "alpha")["state"] == "failed"
    assert world.holder("t1") is None, "another machine must be able to take it"
    assert world.driver.started_names() == ["alpha"], "beta depends on alpha's work"


@pytest.mark.parametrize(("name", "record", "completed"), [
    ("lifecycle-terminal.json", {"outcome": "ci-green", "reason": "required-checks-green",
     "evidence": {"pr": {"url": "https://host.example/pull/1", "head": "abc"}}},
     "required checks green on https://host.example/pull/1 at abc"),
    ("lifecycle-terminal.json", {"outcome": "incomplete", "reason": "validator-closed"}, None),
    ("inbox-wake/stop.json", {"stopped": True}, None),
])
def test_only_recorded_green_checks_are_completion_evidence(tmp_path, name, record, completed):
    """The real driver reading the records Factory leaves behind."""
    root = tmp_path / "runs" / "alpha"
    (root / name).parent.mkdir(parents=True)
    (root / name).write_text(json.dumps(record), encoding="utf-8")
    seen = FactoryDriver(tmp_path).observe("alpha")
    assert (seen.final, seen.completed) == (True, completed)


def test_a_run_whose_checks_are_green_is_finished_and_never_resumed(world):
    """Catches a finished build being restarted (and its closed work reopened), its task
    never marked done so the work that depends on it never begins, and its slot kept."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta", after=("t1",))
    keeper = world.keeper(slots=1)
    world.start_working(keeper, "alpha")
    assert world.driver.started_names() == ["alpha"]

    world.driver.finish("alpha")
    world.pass_time(keeper, 500)

    assert world.driver.resumed == []
    assert world.events("restart") == [] and world.events("failure") == []
    [finished] = world.events("finished")
    assert (finished["workstream"], finished["task"]) == ("alpha", "t1")
    assert "alpha" in finished["detail"]["evidence"]
    assert world.run(keeper, "alpha")["state"] == "finished"
    assert world.holder("t1") == "<already-done>"
    assert world.driver.started_names() == ["alpha", "beta"]


@pytest.mark.parametrize("process_alive", [True, False], ids=["process-up", "process-gone"])
def test_a_run_stopped_at_a_usage_limit_is_waited_for_not_restarted(world, process_alive):
    """Catches a usage limit treated as a crash or as silence: no restart may be spent, no
    question sent, the run is not stopped, its task stays claimed however long the limit
    lasts, and the limit is reported once."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=2000, quiet_seconds=1000, answer_seconds=500)
    world.start_working(keeper, "alpha")
    world.driver.runs["alpha"].usage_limit = True
    world.driver.runs["alpha"].alive = process_alive

    world.pass_time(keeper, 6000)

    assert world.driver.resumed == [] and world.driver.stopped == []
    assert world.events("restart") == [] and world.events("question") == []
    assert world.events("failure") == []
    assert len(world.events("limit")) == 1
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["restarts"]) == ("limit", 0)
    assert keeper.list()["occupied"] == 1
    assert world.holder("t1") == world.worker


def test_the_quiet_clock_starts_fresh_when_a_usage_limit_clears(world):
    """Catches a build being chased, then restarted, the moment its limit resets because
    the time spent at the limit was counted as silence."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=10**6, quiet_seconds=1000, answer_seconds=500)
    world.start_working(keeper, "alpha")
    world.driver.runs["alpha"].usage_limit = True
    world.pass_time(keeper, 6000)

    world.driver.runs["alpha"].usage_limit = False
    keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "working"
    world.pass_time(keeper, 900)
    assert keeper_questions(world) == []

    world.pass_time(keeper, 300)
    assert len(keeper_questions(world)) == 1
    assert world.driver.resumed == []


def test_a_sleeping_machine_causes_no_question_and_no_restart(world):
    """Catches every build being chased or restarted when the lid is opened: the gap is
    the machine's, not the build's, so the quiet clock starts again from waking."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(lease_seconds=10**7, quiet_seconds=1000, answer_seconds=500,
                          sleep_gap_seconds=300)
    world.start_working(keeper, "alpha")

    world.clock.advance(50_000)
    keeper.tick()

    assert world.events("question") == [] and world.events("restart") == []
    assert world.driver.stopped == [] and world.driver.resumed == []
    assert world.run(keeper, "alpha")["state"] == "working"

    world.pass_time(keeper, 900)
    assert keeper_questions(world) == []
    world.pass_time(keeper, 300)
    assert len(keeper_questions(world)) == 1


def test_a_quiet_run_is_asked_once_and_progress_puts_it_back_to_work(world):
    """Catches a build restarted for thinking quietly, asked before its time, or asked
    again and again; a single answer (any progress) must be enough to leave it alone."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper(quiet_seconds=1000, answer_seconds=500)
    world.start_working(keeper, "alpha", "beta")

    for _ in range(9):
        world.clock.advance(100)
        world.driver.progress("beta")
        keeper.tick()
    assert world.events("question") == []
    told_before = len(world.driver.messages_for("alpha"))
    neighbour_before = world.driver.messages_for("beta")

    for _ in range(2):
        world.clock.advance(100)
        world.driver.progress("beta")
        keeper.tick()

    [asked] = world.events("question")
    assert asked["workstream"] == "alpha"
    assert asked["detail"]["from"] == "keeper"
    assert isinstance(asked["detail"]["text"], str) and asked["detail"]["text"]
    assert len(world.driver.messages_for("alpha")) == told_before + 1
    assert world.driver.messages_for("beta") == neighbour_before
    assert world.states(keeper) == {"alpha": "quiet", "beta": "working"}

    world.driver.progress("alpha")
    keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "working"
    world.pass_time(keeper, 900)

    assert len(world.events("question")) == 1
    assert world.events("restart") == []
    assert world.driver.stopped == [] and world.driver.resumed == []


def test_a_quiet_run_that_does_not_answer_is_restarted_from_the_same_budget(world):
    """Catches a hung build left hanging forever, one restarted before its answer time is
    up, and a second budget for hung builds on top of the one for dead ones."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(quiet_seconds=1000, answer_seconds=500, max_restarts=2)
    world.start_working(keeper, "alpha")

    world.pass_time(keeper, 1400)
    assert len(keeper_questions(world)) == 1
    assert world.events("restart") == [] and world.driver.stopped == []

    world.pass_time(keeper, 300)
    assert world.driver.stopped == ["alpha"]
    assert world.driver.resumed == ["alpha"]
    [restart] = world.events("restart")
    assert (restart["detail"]["attempt"], restart["detail"]["why"]) == (1, "no-answer")
    assert world.run(keeper, "alpha")["restarts"] == 1

    world.driver.kill("alpha")
    keeper.tick()
    world.driver.kill("alpha")
    keeper.tick()
    keeper.tick()

    assert world.driver.resumed == ["alpha", "alpha"]
    assert [event["detail"]["why"] for event in world.events("restart")] == ["no-answer", "dead"]
    [failure] = world.events("failure")
    assert failure["detail"]["restarts"] == 2


def test_one_run_that_cannot_be_read_does_not_stop_the_keeper_serving_the_others(world):
    """Catches one broken build freezing the whole keeper: a pass must not raise, a dead
    neighbour is still resumed and newly ready work is still started."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    world.add_task("t3", "gamma")
    world.add_task("t4", "delta", after=("t3",))
    keeper = world.keeper(slots=4)
    world.start_working(keeper, "alpha", "beta", "gamma")

    world.driver.unobservable.add("alpha")
    world.driver.kill("beta")
    world.driver.finish("gamma")
    keeper.tick()
    keeper.tick()

    assert world.driver.resumed == ["beta"]
    assert len(world.events("finished")) == 1
    assert world.driver.started_names() == ["alpha", "beta", "gamma", "delta"]


def test_a_resume_that_needs_a_sign_in_spends_no_restart_and_is_tried_again(world):
    """Catches a dead build being written off as failed because the machine was signed
    out, the warning repeated on every pass, and a build never brought back once the
    sign-in is restored. Its full budget must still be there afterwards."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(max_restarts=2, quiet_seconds=10**6, lease_seconds=10**6)
    world.start_working(keeper, "alpha")

    world.driver.sign_in_needed = True
    world.driver.kill("alpha")
    keeper.tick()
    world.pass_time(keeper, 600, step=60)

    assert world.driver.resumed == []
    assert world.events("restart") == [] and world.events("failure") == []
    assert len(world.events("sign-in-needed")) == 1
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["restarts"]) == ("dead", 0)
    assert world.driver.started_names() == ["alpha"]

    world.driver.sign_in_needed = False
    world.pass_time(keeper, 3600, step=60)

    assert world.driver.resumed == ["alpha"]
    assert [event["detail"]["attempt"] for event in world.events("restart")] == [1]
    assert len(world.events("sign-in-needed")) == 1

    world.driver.kill("alpha")
    keeper.tick()
    world.driver.kill("alpha")
    keeper.tick()
    keeper.tick()
    assert world.driver.resumed == ["alpha", "alpha"]
    [failure] = world.events("failure")
    assert failure["detail"]["restarts"] == 2
