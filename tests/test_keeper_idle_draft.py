"""A Validator that opened its draft and ended its turn without closing the run.

Invariant: the keeper reminds it of the stop command, so the run reaches `review` with nobody
typing anything. Only the Validator closes its run, so a reminder never reports a draft early.
Nothing is said while its turn is under way, or about a pull request not proven to be this run's.

Real: the keeper, its work file, the run driver, the run record with its ``pr`` command, process
identity and git. Doubles: the ``gh`` executable, the seats and the clock (``keeper_github``).
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from harness import keeper_settings as defaults
from tests.keeper_github import RealRuns
from tests.keeper_support import REPO_ROOT, git

STOP = "inbox_wake.py stop"
IDLE = ("stop-reported", "waiting-for-input")


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch):
    world = RealRuns(tmp_path, monkeypatch)
    yield world
    world.crash()


def working(world, **settings):
    world.add_task("t1", "alpha")
    keeper = world.keeper(slots=1, **settings)
    world.start_working(keeper, "alpha")
    return keeper, world.build("alpha")


def with_a_draft(world, **settings):
    keeper, commit = working(world, **settings)
    published = world.publish("alpha", commit)
    assert published.returncode == 0, published.stderr
    return keeper, commit


def reminders(world) -> list[str]:
    return [text for text in world.inbox("alpha") if STOP in text]


def obey(world) -> None:
    """The Validator wakes, runs the command it was given at its start, and ends."""
    subprocess.run([sys.executable, str(REPO_ROOT / "harness" / "inbox_wake.py"), "stop",
                    "--root", str(world.root_of("alpha"))], check=True, timeout=60)
    world.crash()


def mend(world) -> str:
    """The authors replace their commit and push it."""
    clone = world.home / "repos" / "alpha"
    (clone / "app.py").write_text("print('mended')\n")
    git(clone, "commit", "--quiet", "--amend", "-a", "--no-edit")
    commit = git(clone, "rev-parse", "HEAD")
    world.github.push("keeper/alpha", commit)
    return commit


@pytest.mark.parametrize("phase", IDLE)
def test_an_idle_validator_with_an_open_draft_gets_the_run_to_review(world, phase):
    """Catches a finished draft that stays `working` until a person types the reminder."""
    keeper, commit = with_a_draft(world)
    world.reports("alpha", phase)
    world.pass_time(keeper, 120, step=defaults.EVERY)

    [told] = reminders(world)
    assert world.github.prs[0]["url"] in told
    assert world.run(keeper, "alpha")["state"] == "working", "only the Validator ends its run"
    assert world.events("awaiting-review") == []

    obey(world)
    world.pass_time(keeper, defaults.EVERY, step=defaults.EVERY)
    assert world.run(keeper, "alpha")["state"] == "review"
    [waits] = world.events("awaiting-review")
    assert waits["detail"] == {"pull_request": world.github.prs[0]["url"], "head": commit}
    assert world.launches == ["alpha"] and world.events("say") == []


@pytest.mark.parametrize("phase", ["prompt-observed", "asking-operator", "exited"])
def test_a_validator_whose_turn_is_not_over_is_left_alone(world, phase):
    """Catches a draft opened halfway through a turn being taken for the end of the run."""
    keeper, _ = with_a_draft(world)
    world.reports("alpha", phase)
    world.pass_time(keeper, 600, step=defaults.EVERY)
    assert reminders(world) == [] == world.events("awaiting-review")
    assert world.run(keeper, "alpha")["state"] == "working"

    world.reports("alpha", "stop-reported")
    world.pass_time(keeper, 120, step=defaults.EVERY)
    assert len(reminders(world)) == 1


def test_a_validator_that_waits_for_its_own_check_is_reminded_when_it_is_done(world):
    """Catches a turn that ended only until a background check wakes it, taken for the last one,
    and the reminder being used up on it."""
    keeper, _ = with_a_draft(world)
    world.reports("alpha", "stop-reported", background=1)
    world.pass_time(keeper, 600, step=defaults.EVERY)
    assert reminders(world) == []

    world.reports("alpha", "prompt-observed", background=1)
    world.pass_time(keeper, 120, step=defaults.EVERY)
    world.ends_turn("alpha")
    world.pass_time(keeper, 120, step=defaults.EVERY)
    assert len(reminders(world)) == 1


def test_work_left_in_the_background_does_not_keep_a_finished_run_open_for_ever(world):
    """Catches a forgotten server hiding the reminder from a Validator that is done."""
    keeper, _ = with_a_draft(world)
    world.reports("alpha", "stop-reported", background=1)
    world.pass_time(keeper, 1700, step=100)
    assert reminders(world) == []
    world.pass_time(keeper, 200, step=100)
    assert len(reminders(world)) == 1 and defaults.ASK not in world.inbox("alpha")


def test_a_validator_that_carries_on_is_reminded_once_for_each_commit(world):
    """Catches a Validator that waits for its checks being woken on every pass."""
    keeper, _ = with_a_draft(world)
    world.reports("alpha", "stop-reported")
    world.pass_time(keeper, 1200, step=defaults.EVERY)
    assert len(reminders(world)) == 1

    commit = mend(world)
    world.pass_time(keeper, 300, step=defaults.EVERY)
    assert len(reminders(world)) == 1, "the run has not recorded that commit"

    world.github.change(1, state="CLOSED")
    assert world.publish("alpha", commit).returncode == 0
    world.pass_time(keeper, 300, step=defaults.EVERY)
    assert len(reminders(world)) == 2


def test_a_forgotten_reminder_is_repeated_when_the_run_goes_quiet(world):
    """Catches a Validator that answered the first one in words, and a run stuck after it."""
    keeper, _ = with_a_draft(world)
    world.reports("alpha", "stop-reported")
    world.pass_time(keeper, 1900, step=100)
    assert len(reminders(world)) == 2 and defaults.ASK not in world.inbox("alpha")
    assert world.run(keeper, "alpha")["state"] == "quiet"


def someone_elses(world, commit):
    world.github.open("keeper/alpha", commit, "Build it, by hand, without this run's name")


def moved(world, commit):
    assert world.publish("alpha", commit).returncode == 0
    world.github.push("keeper/alpha", "f" * 40)


def other_branch(world, commit):
    world.github.open("somebody/alpha", commit, world.body("alpha"))


def closed(world, commit):
    assert world.publish("alpha", commit).returncode == 0
    world.github.change(1, state="CLOSED")


def ready(world, commit):
    assert world.publish("alpha", commit).returncode == 0
    world.github.change(1, draft=False)


def unreachable(world, commit):
    assert world.publish("alpha", commit).returncode == 0
    world.github.set(down=True)


@pytest.mark.parametrize("left", [someone_elses, moved, other_branch, closed, ready, unreachable])
def test_a_pull_request_that_is_not_this_runs_open_draft_is_no_reason(world, left):
    """Catches a stale or unrelated pull request taken for the work this run delivered."""
    keeper, commit = working(world)
    left(world, commit)
    world.reports("alpha", "stop-reported")
    world.pass_time(keeper, 600, step=defaults.EVERY)
    assert reminders(world) == []
    assert world.run(keeper, "alpha")["state"] == "working"
    assert world.events("keeper-error") == []

    world.pass_time(keeper, 1300, step=100)
    assert world.inbox("alpha")[-1] == defaults.ASK, "it is still asked what it waits for"


def test_a_draft_opened_without_the_harness_counts_at_the_commit_it_ends_with(world):
    """Catches a look at a run that goes on pinning its draft to a commit it then replaces."""
    keeper, commit = working(world)
    url = world.github.open("keeper/alpha", commit, world.body("alpha"))
    world.reports("alpha", "stop-reported")
    world.pass_time(keeper, 120, step=defaults.EVERY)
    assert url in reminders(world)[0]

    commit = mend(world)
    world.pass_time(keeper, 120, step=defaults.EVERY)
    assert len(reminders(world)) == 2
    obey(world)
    world.pass_time(keeper, defaults.EVERY, step=defaults.EVERY)
    [waits] = world.events("awaiting-review")
    assert waits["detail"] == {"pull_request": url, "head": commit}


def test_a_pull_request_that_cannot_be_read_does_not_stop_a_quiet_run_being_asked(world):
    keeper, _ = with_a_draft(world)
    (world.root_of("alpha") / "lifecycle-pr.json").write_text('{"url": 7}')
    world.reports("alpha", "stop-reported")
    world.pass_time(keeper, 1900, step=100)
    assert world.inbox("alpha")[-1] == defaults.ASK
