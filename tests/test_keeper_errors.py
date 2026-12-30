"""An unexpected failure in one step becomes one plain event, and the pass goes on.

Invariant: when starting, resuming, reading, messaging or stopping a build fails in a way
no rule names, the keeper records it once as a ``keeper-error`` event saying which build,
which step and which kind of error, and nothing else. The error's own message never enters
the log (it can carry prompts, paths or credentials), the same failure is not written again
on every pass, and the other builds are still looked after in that same pass. A failure
inside a command an operator gave is recorded the same way and is also raised to them.

Real: the keeper, the file work source, git, the file system. Double: the run driver, which
fails the named step of the named build with an error whose message carries a marker string
and a pretend credential; the event log is then searched for both.
"""

from __future__ import annotations

import pytest

from harness.keeper import Refused
from tests.keeper_support import FAULT_MARKER, ScriptedFault, World, handover_files

OTHER = "host-b:keeper"
STEPS = ("start", "resume", "observe", "deliver", "stop")


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


@pytest.mark.parametrize("step", STEPS)
def test_an_unexpected_failure_is_one_event_without_its_message_and_others_carry_on(
        world, step):
    """Catches a failure that vanishes without a trace, one that floods the log on every
    pass, one that copies the error text (and whatever secret is in it) into the log, and
    one broken build keeping the keeper from resuming its dead neighbour.

    Every failing step here is one the keeper takes by itself during a pass, and it fails
    again on each later pass. The delivery is the keeper's own question to a build that
    has gone quiet; the neighbour dies only after that failure has begun, so its resume
    shows the later passes still serve it."""
    faulty = "gamma" if step == "start" else "alpha"
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    world.add_task("t3", "gamma")
    if step == "start":
        world.driver.faults.add(("start", "gamma"))
    quiet_seconds = 1000 if step == "deliver" else 10**6
    keeper = world.keeper(slots=3, quiet_seconds=quiet_seconds, answer_seconds=10**6,
                          lease_seconds=10**6)
    world.start_working(keeper, "alpha", "beta")

    world.driver.faults.add((step, faulty))
    if step == "resume":
        world.driver.kill("alpha")
    elif step == "stop":
        world.hand_to("t1", "alpha", OTHER)
    passes, neighbour_dies_at = (14, 11) if step == "deliver" else (4, 1)
    for number in range(passes):
        world.clock.advance(100)
        if number == neighbour_dies_at:
            assert len(world.events("keeper-error")) == 1, "the failure should have begun"
            world.driver.kill("beta")
        keeper.tick()

    [error] = world.events("keeper-error")
    assert error["workstream"] == faulty
    assert error["task"] == {"alpha": "t1", "gamma": "t3"}[faulty]
    assert error["detail"]["where"] == step
    assert error["detail"]["error"] == ScriptedFault.__name__
    log = world.event_log_text()
    assert FAULT_MARKER not in log, "the error's message must never be written"
    assert "s3cr3t-value" not in log
    assert handover_files(faulty)["2-spec.md"].splitlines()[0] not in log
    assert world.driver.resumed.count("beta") == 1, "the dead neighbour must still be resumed"


def test_a_message_that_fails_to_be_delivered_is_raised_to_the_sender_and_recorded(world):
    """Catches an operator told nothing when their message did not arrive: the failure
    must come back to whoever sent it, as an error and not as a refusal, and be recorded
    once without the error's message or the text that was being sent."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    world.driver.faults.add(("deliver", "alpha"))
    text = "please look at the basket totals again, code word heron-41"

    with pytest.raises(Exception) as raised:  # noqa: PT011 - the error's type is not fixed
        world.keeper().say("alpha", text)

    assert not isinstance(raised.value, Refused), "a failed delivery is not a refusal"
    [error] = world.events("keeper-error")
    assert (error["workstream"], error["task"]) == ("alpha", "t1")
    assert error["detail"]["where"] == "deliver"
    assert error["detail"]["error"] == ScriptedFault.__name__
    log = world.event_log_text()
    assert FAULT_MARKER not in log and "s3cr3t-value" not in log
    assert "heron-41" not in log
