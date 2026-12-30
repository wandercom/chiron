"""A repository folder left behind by an earlier start is reused only when it is provably
this task's own untouched clone.

Invariant: a build never starts inside a checkout whose content the keeper cannot vouch
for. A folder already standing where a task's clone would go is used again only when the
keeper itself made it for this same task and this same source repository, it is still on
the task's branch, and nothing in it is modified, staged or untracked. Anything else is
refused with reason ``leftover-repo``: the claim goes back, the folder is left exactly as it
was found (somebody's work may be in it), nothing starts for that task, and the tasks behind
it are not held up.

The leftover is made the way one really arises: a start that was blocked after the keeper
had prepared the clone. Real: the keeper, the file work source, git, the file system.
Double: the run driver, which blocks that first start and records later ones.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.keeper_support import (
    World,
    checkout_state,
    git,
    make_remote,
    make_repository,
    tree_snapshot,
)


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def passes_for_an_hour(world: World, keeper) -> None:
    for _ in range(60):
        world.clock.advance(60)
        keeper.tick()


def blocked_start(world: World, keeper) -> Path:
    """One pass in which the start of alpha is blocked, leaving its prepared clone behind."""
    world.driver.sign_in_needed = True
    keeper.tick()
    world.driver.sign_in_needed = False
    clone = world.home / "repos" / "alpha"
    assert world.driver.started == []
    assert world.ready_ids()[0] == "t1", "the blocked task must be unclaimed again"
    assert clone.is_dir(), "these tests need the clone a blocked start leaves behind"
    assert checkout_state(clone)["branch"] == "keeper/alpha"
    assert checkout_state(clone)["status"] == ""
    return clone


def _untracked(clone: Path, world: World) -> None:
    (clone / "notes.txt").write_text("someone's notes\n", encoding="utf-8")


def _modified(clone: Path, world: World) -> None:
    (clone / "app.py").write_text("print('edited by hand')\n", encoding="utf-8")


def _staged(clone: Path, world: World) -> None:
    (clone / "staged.txt").write_text("added but not committed\n", encoding="utf-8")
    git(clone, "add", "staged.txt")


def _other_branch(clone: Path, world: World) -> None:
    git(clone, "checkout", "--quiet", "-b", "side-work")


def _another_task_of_that_name(clone: Path, world: World) -> None:
    world.entries[:] = [entry for entry in world.entries if entry["id"] != "t1"]
    world.add_task("t9", "alpha")
    world.entries.insert(0, world.entries.pop())
    world.write_tasks()


def _another_source_repository(clone: Path, world: World) -> None:
    other = make_repository(world.root / "origin-two")
    make_remote(other, world.root / "remote-two.git")
    world.entries[0]["repo"] = str(other)
    world.write_tasks()


SPOILED = {
    "an-untracked-file": (_untracked, "t1"),
    "a-modified-file": (_modified, "t1"),
    "a-staged-file": (_staged, "t1"),
    "another-branch": (_other_branch, "t1"),
    "clean-but-made-for-another-task": (_another_task_of_that_name, "t9"),
    "clean-but-made-from-another-repository": (_another_source_repository, "t1"),
}


@pytest.mark.parametrize("case", sorted(SPOILED))
def test_a_leftover_checkout_the_keeper_cannot_vouch_for_is_refused_and_left_alone(
        world, case):
    """Catches a build started on top of somebody's unsaved work or on the wrong code:
    stray files committed into the build, hand edits silently built on or wiped by a fresh
    clone, a build on a branch nobody approved, and a clean-looking checkout that in fact
    belongs to a different task or was cloned from a different repository."""
    spoil, task_id = SPOILED[case]
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper()
    clone = blocked_start(world, keeper)
    spoil(clone, world)
    state_before = checkout_state(clone)
    files_before = tree_snapshot(clone)
    attempts_before = world.driver.start_attempts.count("alpha")

    passes_for_an_hour(world, keeper)

    assert world.driver.started_names() == ["beta"], "only the task behind it may start"
    assert world.driver.start_attempts.count("alpha") == attempts_before
    [refused] = world.events("start-refused")
    assert (refused["task"], refused["workstream"]) == (task_id, "alpha")
    assert refused["detail"]["reason"] == "leftover-repo"
    assert world.ready_ids() == [task_id], "the refused task's claim must be given back"
    assert world.source().holder(task_id) is None
    assert tree_snapshot(clone) == files_before, "the leftover folder was changed"
    assert checkout_state(clone) == state_before
    assert set(world.states(keeper)) == {"beta"}
    assert world.events("failure") == []


def _hand_made_clone(world: World, folder: Path) -> None:
    git(world.root, "clone", "--quiet", str(world.repo), str(folder))
    git(folder, "checkout", "--quiet", "-b", "keeper/alpha")


def _plain_folder(world: World, folder: Path) -> None:
    folder.mkdir()
    (folder / "README.md").write_text("not a checkout at all\n", encoding="utf-8")


UNKNOWN_ORIGIN = {
    "a-clean-clone-on-the-right-branch": _hand_made_clone,
    "a-folder-that-is-no-checkout": _plain_folder,
}


@pytest.mark.parametrize("case", sorted(UNKNOWN_ORIGIN))
def test_a_folder_the_keeper_has_no_record_of_making_is_refused_and_left_alone(world, case):
    """Catches trust by appearance: a folder that was put where a clone would go, however
    clean and however rightly named its branch, was not made by the keeper for this task,
    so nothing may be built in it and nothing in it may be touched."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    folder = world.home / "repos" / "alpha"
    folder.parent.mkdir(parents=True)
    UNKNOWN_ORIGIN[case](world, folder)
    files_before = tree_snapshot(folder)
    keeper = world.keeper()

    keeper.tick()
    keeper.tick()
    keeper.tick()

    assert world.driver.start_attempts == ["beta"]
    [refused] = world.events("start-refused")
    assert (refused["task"], refused["workstream"]) == ("t1", "alpha")
    assert refused["detail"]["reason"] == "leftover-repo"
    assert world.ready_ids() == ["t1"]
    assert tree_snapshot(folder) == files_before, "the folder was changed"
    assert set(world.states(keeper)) == {"beta"}


def test_the_keeper_s_own_clean_clone_for_the_same_task_is_used_again(world):
    """Catches the check refusing everything: after a blocked start the untouched clone the
    keeper made for this very task is the one the build then starts in."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    clone = blocked_start(world, keeper)
    state_before = checkout_state(clone)

    passes_for_an_hour(world, keeper)

    [call] = world.driver.started
    assert call.name == "alpha"
    assert call.repo.resolve() == clone.resolve()
    assert world.events("start-refused") == []
    assert checkout_state(clone) == state_before
    assert world.holder("t1") == world.worker
