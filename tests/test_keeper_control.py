"""Talking to a build by name, stopping builds, and the event log others read.

Invariant: a message reaches exactly the build that was named, exactly as written and
exactly once, including across a restart of that build; a name that is not a live build of
this keeper is refused with the live names and nothing is delivered, stopped or changed.
A stop ends that build's own processes, gives its task back, keeps its files, and this
keeper never takes that task again. Every event is one self-describing line, and a message's
text never enters the log.

Real: the keeper (the control calls are made through a second keeper object on the same
home, as a separate command would be), the file work source, git, the file system. Doubles:
the run driver, whose record of deliveries and stops is the promised outcome here, and the
clock.
"""

from __future__ import annotations

import hashlib

import pytest

from harness.keeper import Refused
from tests.keeper_support import EVENT_KINDS, EVENT_SCHEMA, TIMESTAMP, World

MARK = "zebra-quartz-7731"
ODD_TEXTS = {
    "leading-dash": f"-rf --help {MARK}",
    "quotes-and-shell": f"she said \"stop\" and it's `$HOME` $(id) {MARK} \\n \\",
    "newlines": f"first line {MARK}\nsecond line\n\n  fourth line, indented\n",
    "non-ascii": f"{MARK} na\u00efve caf\u00e9 \u2014 \u65e5\u672c\u8a9e \U0001f680",
    "outer-spaces": f"  {MARK} padded on both sides  ",
}


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def three_builds(world: World, **settings):
    for task_id, name in (("t1", "alpha"), ("t2", "beta"), ("t3", "gamma")):
        world.add_task(task_id, name)
    keeper = world.keeper(**settings)
    world.start_working(keeper, "alpha", "beta", "gamma")
    return keeper


def carrying(world: World, mark: str = MARK) -> dict[str, list[str]]:
    """Every delivered message that carries the mark, by the build it was delivered to."""
    found: dict[str, list[str]] = {}
    for name, text in world.driver.delivered:
        if mark in text:
            found.setdefault(name, []).append(text)
    return found


@pytest.mark.parametrize("case", sorted(ODD_TEXTS))
def test_a_message_reaches_only_the_named_build_exactly_as_written_and_once(world, case):
    """Catches a message typed for one build landing in another, arriving altered
    (trimmed, re-quoted, split at a newline, mangled outside ASCII), arriving twice or not
    at all, and the owner's words being written into a log other tools read."""
    text = ODD_TEXTS[case]
    keeper = three_builds(world)

    world.keeper().say("beta", text)
    keeper.tick()
    keeper.tick()

    assert carrying(world) == {"beta": [text]}
    [said] = world.events("say")
    assert said["workstream"] == "beta"
    assert said["detail"]["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert MARK not in (world.home / "events.jsonl").read_text(encoding="utf-8")


def test_a_message_for_an_unknown_name_is_refused_with_the_live_names(world):
    """Catches a mistyped name being guessed at, or the message being dropped silently:
    the sender must be told, be shown the names that exist, and nothing may be sent."""
    keeper = three_builds(world)

    with pytest.raises(Refused) as refusal:
        world.keeper().say("delta", f"deploy it {MARK}")
    keeper.tick()

    assert refusal.value.reason == "unknown-workstream"
    assert sorted(refusal.value.detail["live"]) == ["alpha", "beta", "gamma"]
    assert carrying(world) == {}
    assert world.events("say") == []


def test_a_message_sent_while_its_build_is_down_reaches_the_restarted_build(world):
    """Catches a question lost because its build was between restarts, or one sent to a
    neighbour instead: it must arrive, once, under the same name."""
    keeper = three_builds(world)
    world.driver.kill("beta")

    world.keeper().say("beta", f"the answer is shipping {MARK}")
    keeper.tick()
    keeper.tick()

    assert world.driver.resumed == ["beta"]
    assert carrying(world) == {"beta": [f"the answer is shipping {MARK}"]}

    world.keeper().say("beta", f"and round half up {MARK}")
    keeper.tick()
    assert carrying(world) == {"beta": [f"the answer is shipping {MARK}",
                                        f"and round half up {MARK}"]}


def test_stopping_one_build_gives_its_task_back_and_never_takes_it_again(world):
    """Catches a stop that hits the wrong build, leaves the task locked, deletes the work,
    or is undone on the next pass by the keeper starting or resuming the same task."""
    keeper = three_builds(world, slots=3)
    work = world.home / "repos" / "beta" / "unfinished-work.txt"
    work.write_text("half a feature\n", encoding="utf-8")

    world.keeper().stop("beta")
    keeper.tick()
    world.pass_time(keeper, 500)

    assert world.driver.stopped == ["beta"]
    assert world.driver.resumed == []
    assert world.driver.started_names() == ["alpha", "beta", "gamma"]
    [stopped] = world.events("stop")
    assert (stopped["workstream"], stopped["task"]) == ("beta", "t2")
    assert stopped["detail"]["branch"] == "keeper/beta"
    assert world.states(keeper) == {"alpha": "working", "beta": "stopped", "gamma": "working"}
    assert keeper.list()["occupied"] == 2
    assert world.holder("t2") is None, "another machine must be able to take the task"
    assert work.read_text(encoding="utf-8") == "half a feature\n"
    assert world.events("failure") == []


def test_a_stopped_build_is_no_longer_a_name_to_talk_to_or_stop(world):
    """Catches a message accepted for a build that will never read it, and a second stop
    acting on something. Inferred from the contract's definition of live names: a stopped
    build is refused like an unknown one, and the names offered are the live ones."""
    keeper = three_builds(world)
    world.keeper().stop("alpha")
    keeper.tick()

    with pytest.raises(Refused) as said:
        world.keeper().say("alpha", f"are you there {MARK}")
    with pytest.raises(Refused) as stopped:
        world.keeper().stop("alpha")
    keeper.tick()

    assert (said.value.reason, stopped.value.reason) == ("unknown-workstream",) * 2
    assert sorted(said.value.detail["live"]) == ["beta", "gamma"]
    assert carrying(world) == {}
    assert world.driver.stopped == ["alpha"]


def test_stopping_an_unknown_name_stops_nothing(world):
    """Catches a mistyped stop taking down a real build."""
    keeper = three_builds(world)

    with pytest.raises(Refused) as refusal:
        world.keeper().stop("delta")
    keeper.tick()

    assert refusal.value.reason == "unknown-workstream"
    assert sorted(refusal.value.detail["live"]) == ["alpha", "beta", "gamma"]
    assert world.driver.stopped == []
    assert world.events("stop") == []
    assert set(world.states(keeper).values()) == {"working"}


def test_stop_all_stops_every_build_of_this_keeper_and_pauses(world):
    """Catches a build left running after the owner said stop everything, and the keeper
    filling the emptied slots straight away or taking the stopped tasks back later."""
    for task_id, name in (("t1", "alpha"), ("t2", "beta"), ("t3", "gamma")):
        world.add_task(task_id, name)
    keeper = world.keeper(slots=2)
    world.start_working(keeper, "alpha")

    world.keeper().stop("all")
    keeper.tick()
    world.pass_time(keeper, 500)

    assert sorted(world.driver.stopped) == ["alpha", "beta"]
    assert world.driver.started_names() == ["alpha", "beta"]
    assert world.driver.resumed == []
    assert keeper.list()["paused"] is True
    assert world.states(keeper) == {"alpha": "stopped", "beta": "stopped"}
    assert sorted(event["workstream"] for event in world.events("stop")) == ["alpha", "beta"]
    assert world.ready_ids() == ["t1", "t2", "t3"]

    keeper.unpause()
    keeper.tick()
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "beta", "gamma"], (
        "this keeper must not take a task it was told to stop")


def test_every_event_is_one_self_describing_line_of_a_known_kind(world):
    """Catches a log another tool cannot read: a line that is not one JSON object, a
    missing field, an unknown kind, or a timestamp in another form."""
    keeper = three_builds(world, slots=3)
    control = world.keeper()
    control.say("alpha", f"note {MARK}")
    control.pause()
    control.unpause()
    world.driver.kill("beta")
    world.driver.finish("gamma")
    world.driver.runs["alpha"].question = "Which region?"
    keeper.tick()
    control.stop("alpha")
    keeper.tick()

    lines = (world.home / "events.jsonl").read_text(encoding="utf-8").splitlines()
    events = world.events()
    assert len(events) == len(lines) and all(lines)
    for event in events:
        assert set(event) >= {"schema", "ts", "kind", "workstream", "task", "detail"}, event
        assert event["schema"] == EVENT_SCHEMA
        assert TIMESTAMP.match(event["ts"]), event
        assert event["kind"] in EVENT_KINDS, event
        assert isinstance(event["detail"], dict)
    by_kind = {event["kind"]: event for event in events}
    assert {"start", "accepted", "say", "paused", "unpaused", "restart", "finished",
            "question", "stop"} <= set(by_kind)
    assert (by_kind["paused"]["workstream"], by_kind["paused"]["task"]) == (None, None)
    assert (by_kind["finished"]["workstream"], by_kind["finished"]["task"]) == ("gamma", "t3")
    assert (by_kind["restart"]["workstream"], by_kind["restart"]["task"]) == ("beta", "t2")


def test_timestamps_are_whole_seconds_even_when_the_clock_has_a_fraction(world):
    """Catches timestamps whose form depends on the instant they were taken, so that a
    reader of the log or the listing parses most lines and chokes on the rest. A real
    clock always carries a fraction of a second; the injected one here does too."""
    world.clock.now = world.clock.now.replace(microsecond=654321)
    keeper = three_builds(world)
    control = world.keeper()
    control.say("alpha", f"note {MARK}")
    control.pause()
    world.driver.kill("beta")
    world.driver.finish("gamma")
    world.clock.advance(61)
    keeper.tick()

    events = world.events()
    assert {"start", "accepted", "say", "paused", "restart", "finished"} <= {
        event["kind"] for event in events}
    for event in events:
        assert TIMESTAMP.match(event["ts"]), event
    listed = keeper.list()["runs"]
    assert len(listed) == 3
    for run in listed:
        assert TIMESTAMP.match(run["since"]), run


def test_stop_all_means_every_build_and_a_named_stop_means_one(world):
    """Catches the word for "every build" being taken as a build's name, or a named stop
    spreading: with a task in the list that asked for that very name, stopping one build
    stops one and pauses nothing; stopping all stops every live build and pauses."""
    world.add_task("t0", "all")
    keeper = three_builds(world, slots=3)
    control = world.keeper()

    control.stop("alpha")
    keeper.tick()

    assert world.driver.stopped == ["alpha"]
    assert keeper.list()["paused"] is False
    states = world.states(keeper)
    assert (states["alpha"], states["beta"], states["gamma"]) == (
        "stopped", "working", "working")

    control.stop("all")
    keeper.tick()

    assert sorted(world.driver.stopped) == ["alpha", "beta", "gamma"]
    assert keeper.list()["paused"] is True
    assert sorted(event["workstream"] for event in world.events("stop")) == [
        "alpha", "beta", "gamma"]
    assert "all" not in world.driver.start_attempts
    assert "all" not in world.states(keeper)
