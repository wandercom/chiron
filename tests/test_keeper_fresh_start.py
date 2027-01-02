"""An ordinary task starts from what its repository's remote has now.

It names no commit, unlike a prepared request (``test_keeper_approved_request``). A task that waited
for a merge is offered once that merge is on the remote, and the checkout on this machine doesn't
have it until somebody pulls. So the build starts at the tip of the remote's default branch, fetched
for this start, and is held where nobody can fetch it. The checkout never stands in for it.

Real: the keeper, its file source, its driver, the run record and git on both sides. Doubles:
``gh``, the seats and the clock. The remote is a bare repository in the test's own folder.
"""

from __future__ import annotations

import json

import pytest

from harness.keeper_source import Refused
from tests.keeper_github import RealRuns
from tests.keeper_support import ORDER, checkout_state, git

RUN = "alpha"


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch):
    world = RealRuns(tmp_path, monkeypatch)
    world.add_task("t1", RUN)
    yield world
    world.crash()


def lands(world, name, text="landed\n"):
    """Somebody else's work reaches the default branch. The checkout here is not told."""
    elsewhere = world.root / "elsewhere"
    if not elsewhere.exists():
        git(world.root, "clone", "--quiet", str(world.remote), str(elsewhere))
    git(elsewhere, "pull", "--quiet", "--ff-only")
    (elsewhere / name).write_text(text)
    git(elsewhere, "add", name)
    git(elsewhere, "commit", "--quiet", "-m", f"Add {name}")
    git(elsewhere, "push", "--quiet", "origin", "HEAD")
    return git(elsewhere, "rev-parse", "HEAD")


def here(world, name):
    (world.repo / name).write_text("only on this machine\n")
    git(world.repo, "add", name)
    git(world.repo, "commit", "--quiet", "-m", f"Add {name}")
    return git(world.repo, "rev-parse", "HEAD")


def clone(world, name=RUN):
    return world.home / "repos" / name


def head(world, name=RUN):
    return git(clone(world, name), "rev-parse", "HEAD")


def reasons(world):
    return [event["detail"]["reason"] for event in world.events("start-refused")]


def test_a_task_that_waited_for_a_merge_starts_with_the_merged_work(world):
    """Catches a dependent build on the checkout as it stood before the merge. Until now a person
    had to pause the keeper, pull and unpause for every one."""
    world.add_task("t2", "beta", after=("t1",))
    keeper = world.keeper()
    keeper.tick()
    before = checkout_state(world.repo)
    merged = lands(world, "from-t1.txt")
    source = world.source()
    run = json.loads((world.home / "keeper.json").read_text())["runs"][RUN]["run"]
    source.done("t1", world.worker, evidence="merged", stopped=run)
    keeper.tick()

    assert (clone(world, "beta") / "from-t1.txt").read_text() == "landed\n"
    assert head(world, "beta") == merged
    assert git(clone(world, "beta"), "branch", "--show-current") == "keeper/beta"
    started = world.events("start")[-1]["detail"]
    assert (started["base"], started["newer_on_default_branch"]) == (merged, 0)
    record = json.loads((world.root_of("beta") / "harness.json").read_text())
    assert record["resolved_commit"] == merged, "the run's own record starts there too"
    assert checkout_state(world.repo) == before, "the checkout is only read"


def test_work_that_was_never_pushed_is_not_built_on(world):
    """Catches a pull request that carries commits nobody else has seen."""
    tip = git(world.remote, "rev-parse", "main")
    here(world, "never-pushed.txt")
    git(world.repo, "checkout", "--quiet", "-b", "somebody-s-work")
    world.keeper().tick()
    assert head(world) == tip
    assert not (clone(world) / "never-pushed.txt").exists()
    assert (world.root_of(RUN) / "TASK.md").read_text().count(tip) == 0, (
        "nobody approved that commit, so the run isn't told that")
    assert sorted(file.name for file in (world.home / "handover" / RUN).iterdir()) == sorted(ORDER)


def test_the_default_branch_is_whatever_the_remote_says(world):
    git(world.remote, "branch", "-m", "main", "trunk")
    tip = lands(world, "on-trunk.txt")
    world.keeper().tick()
    assert head(world) == tip


def _gone(world):
    world.remote.rename(world.remote.with_name("gone.git"))


def _no_remote(world):
    git(world.repo, "remote", "remove", "origin")


def _no_default(world):
    git(world.remote, "symbolic-ref", "HEAD", "refs/heads/unborn")


@pytest.mark.parametrize(("reason", "spoil"), [
    ("remote-unreachable", _gone), ("no-remote", _no_remote), ("no-default-branch", _no_default),
])
def test_without_the_remote_s_word_the_task_is_held_and_not_claimed(world, reason, spoil):
    """Catches a fall back to the checkout, a claim for a start that can't happen, and a reason
    that is repeated on every pass."""
    spoil(world)
    keeper = world.keeper()
    keeper.tick()
    world.pass_time(keeper, 200)
    assert reasons(world) == [reason]
    assert (world.launches, world.states(keeper), world.holder("t1")) == ([], {}, None)
    assert not clone(world).exists()


def test_a_copy_from_before_does_not_stand_in_for_a_remote_that_is_gone(world):
    world.add_task("t2", "beta")
    keeper = world.keeper(slots=1)
    keeper.tick()
    assert world.launches == [RUN]
    _gone(world)
    world.keeper(slots=2).tick()
    assert (world.launches, reasons(world)) == ([RUN], ["remote-unreachable"])
    world.remote.with_name("gone.git").rename(world.remote)
    world.keeper(slots=2).tick()
    assert world.launches == [RUN, "beta"]


def _turned_down_after_the_clone(world):
    """The terms change during a slow clone, so the claim is given back before any run exists."""
    source = world.source()
    claim = source.claim

    def refuse(*words, keep=None, **terms):
        if keep:
            raise Refused("offer-changed")
        claim(*words, keep=keep, **terms)

    source.claim = refuse
    world.keeper(source=source).tick()
    assert clone(world).is_dir() and not world.root_of(RUN).exists()


def test_a_clone_that_no_run_began_in_is_brought_up_to_date(world):
    """Catches work that landed between the first try and the start, missing from the build."""
    _turned_down_after_the_clone(world)
    tip = lands(world, "landed-later.txt")
    world.keeper().tick()
    assert (head(world), world.launches) == (tip, [RUN])
    assert checkout_state(clone(world))["status"] == ""
    assert git(clone(world), "rev-parse", "origin/HEAD") == tip
    assert world.events("start")[-1]["detail"]["base"] == tip


def test_a_clone_with_work_of_its_own_is_neither_moved_nor_built_on(world):
    _turned_down_after_the_clone(world)
    (clone(world) / "mine.txt").write_text("mine\n")
    git(clone(world), "add", "mine.txt")
    git(clone(world), "commit", "--quiet", "-m", "Mine")
    before = checkout_state(clone(world))
    lands(world, "landed-later.txt")
    world.keeper().tick()
    assert (world.launches, reasons(world)[-1:]) == ([], ["leftover-repo"])
    assert checkout_state(clone(world)) == before
    assert world.holder("t1") is None


def test_a_run_that_is_on_record_goes_on_from_the_commit_in_its_record(world):
    """A sign-in held it back after its record was written, and a record is never rewritten. Its
    `start` event counts what the run lacks."""
    first = git(world.remote, "rev-parse", "main")
    world.signed_out = True
    keeper = world.keeper()
    keeper.tick()
    lands(world, "landed-later.txt")
    world.signed_out = False
    keeper.tick()
    assert (head(world), world.launches) == (first, [RUN])
    record = json.loads((world.root_of(RUN) / "harness.json").read_text())
    assert record["resolved_commit"] == first
    started = world.events("start")[-1]["detail"]
    assert (started["base"], started["newer_on_default_branch"]) == (first, 1)
