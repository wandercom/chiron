"""Runs and claims from the version that kept a claim without naming its run.

Invariant: an upgrade gives nothing up and strands nothing. Such a claim stays held however
old it is. The keeper that has its run on record carries that run on, and hands the task over
only after it has looked again and seen the run stop. Break-glass is never needed for it.

Real: the keeper, the file work source, git, the file system. Doubles: the run driver and the
clock. The older version's state is this version's with the fields it did not have removed.
"""

from __future__ import annotations

import pytest

from harness.keeper import Refused, ReleasePending
from tests.keeper_support import DroppedReplies, SwitchableSource, World

OTHER = "host-b:keeper"
YEAR = 365 * 24 * 3600


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    made = World(tmp_path)
    made.add_task("t1", "alpha")
    return made


@pytest.fixture
def rival(world):
    return world.sibling("keeper-home-b", OTHER)


def _started_by_the_older_version(world):
    world.start_working(world.keeper(), "alpha")
    world.before_runs_had_names()


def test_a_run_from_before_the_upgrade_carries_on_and_finishes(world, rival):
    """Catches a run that is stopped, started twice or stuck because its claim has no name."""
    _started_by_the_older_version(world)
    keeper = world.keeper(quiet_seconds=YEAR)
    for _ in range(3):
        world.driver.progress("alpha")
        world.pass_time(keeper, 3000)
        rival.keeper().tick()
    assert world.run(keeper, "alpha")["state"] == "working" and world.driver.stopped == []

    world.driver.finish("alpha")
    keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "finished"
    assert world.driver.confirmed == ["alpha"]
    assert world.driver.started_names() == ["alpha"] and rival.driver.started == []
    assert world.events("keeper-error") == []


@pytest.mark.parametrize("away", [0, YEAR])
def test_stopping_a_run_from_before_the_upgrade_moves_its_task_on(world, rival, away):
    """Catches a hold that only break-glass can end, and one that age alone ends."""
    _started_by_the_older_version(world)
    world.clock.advance(away)
    other = rival.keeper()
    other.tick()
    assert rival.driver.started == []

    world.keeper().stop("alpha")
    assert world.driver.stopped == ["alpha"]
    other.tick()
    assert rival.driver.started_names() == ["alpha"]
    assert world.events("break-glass") == []


def test_a_stop_the_older_version_could_not_report_is_verified_again(world, rival):
    """Catches the older version's word taken for a verified stop. It did not write down
    that it saw the run end, so the task stays until this version has seen it."""
    source = SwitchableSource(world.source())
    keeper = world.keeper(source=source)
    world.start_working(keeper, "alpha")
    source.reachable = False
    with pytest.raises(ReleasePending):
        keeper.stop("alpha")
    world.before_runs_had_names()
    world.driver.runs["alpha"].alive = True
    world.driver.faults.add(("stop", "alpha"))

    keeper = world.keeper()
    keeper.tick()
    rival.keeper().tick()
    assert rival.driver.started == []

    world.driver.faults.clear()
    keeper.tick()
    rival.keeper().tick()
    assert not world.driver.runs["alpha"].alive
    assert rival.driver.started_names() == ["alpha"]


@pytest.mark.parametrize("lost", ["claim", "release"])
def test_a_claim_that_started_nothing_is_asked_for_again_under_a_name(world, lost):
    """Catches a new run under the old claim, whose name could then stand for either."""
    source = DroppedReplies(world.source(), lost)
    if lost == "release":
        world.driver.faults.add(("start", "alpha"))
    world.keeper(source=source).tick()
    world.driver.faults.clear()
    world.before_runs_had_names()

    keeper = world.keeper()
    keeper.tick()
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]
    world.clock.advance(YEAR)
    [silent] = world.source().silent()
    assert silent["run"].startswith("alpha-")


def test_a_claim_kept_just_before_its_keeper_died_is_not_stranded(world):
    """Catches the note of a claim losing the one name that can end that claim. The older
    keeper had it kept, and was killed before it noted a run."""

    class DiesOnceKept(SwitchableSource):
        def claim(self, *args, keep=None, **kwargs):
            super().claim(*args, keep=keep, **kwargs)
            if keep:
                raise SystemExit

    with pytest.raises(SystemExit):
        world.keeper(source=DiesOnceKept(world.source())).tick()
    world.before_runs_had_names()
    keeper = world.keeper()
    keeper.tick()
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]
    assert world.events("start-refused") == []


def test_another_run_cannot_take_the_place_of_the_unnamed_one(world):
    """Catches a claim that takes on whichever name comes first."""
    _started_by_the_older_version(world)
    source = world.source()
    word = dict(note="over", branch="b")
    for refused in (
        lambda: source.beat("t1", world.worker, note="new", keep="alpha-1"),
        lambda: source.release("t1", world.worker, **word),
        lambda: source.release("t1", world.worker, **word, stopped="alpha-1"),
        lambda: source.done("t1", world.worker, evidence="over"),
    ):
        with pytest.raises(Refused, match="stop-not-verified"):
            refused()


def test_a_lost_machine_from_before_the_upgrade_can_still_be_given_up(world, rival):
    _started_by_the_older_version(world)
    world.clock.advance(YEAR)
    keeper = rival.keeper()
    keeper.tick()
    [waits] = keeper.list()["silent"]
    keeper.break_glass("t1", run=waits["run"], by="ada", why="that laptop was wiped")
    keeper.tick()
    assert rival.driver.started_names() == ["alpha"]
