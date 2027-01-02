"""A stopped, lost or failed task starts again where its old run ended, when a person says so.

Normative. Source: the contract of ``factory keeper retry``; the ids in the docstrings (D1, C1)
are its done statements and constraints. Invariants: the old run's work stays byte for byte what
it was, a task that is built or being built is never built a second time, a refusal changes
nothing, and an accepted retry survives every failed start under the name that was given out.

Real: the keeper, the file work source, git and the file system. Double: the run driver
(``ScriptedDriver``), which also says what GitHub shows. The tests from ``real`` on use the real
run driver and run record, with a ``gh`` stand-in and scripted seats (``keeper_github``), and the
ticket tests a ledger with the documented rules of a prepared request.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from harness.keeper import (
    FactoryDriver,
    FileSource,
    Keeper,
    PullRequest,
    Refused,
    ReleasePending,
    hold_state,
)
from tests.keeper_github import RealRuns
from tests.keeper_support import (
    APPROVAL,
    ORDER,
    SPECIFICATION,
    DiesAtClaim,
    DroppedReplies,
    OvertakenSource,
    SwitchableSource,
    World,
    git,
    handover_files,
    tree_snapshot,
)
from tests.test_keeper_revisions import FIRST, SECOND, Ticket

URL = "https://github.com/fixture/product/pull/7"
OTHER_WORKER = "host-b:keeper"
LEFTOVERS = ("runs/{}", "repos/{}", "handover/{}", "tasks/{}", "clones/{}.json")


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


@pytest.fixture
def real(tmp_path, fixture_coordinator_env, monkeypatch):
    world = RealRuns(tmp_path, monkeypatch)
    yield world
    world.crash()


@pytest.fixture
def ticket(tmp_path, fixture_coordinator_env, monkeypatch):
    world = Ticket(tmp_path, monkeypatch)
    yield world
    world.crash()


# -- arranging an old run -------------------------------------------------------------------
def clone_of(world: World, name: str) -> Path:
    return world.home / "repos" / name


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(f"{name}\n", encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "--quiet", "-m", f"Add {name}")
    return git(repo, "rev-parse", "HEAD")


def end(world: World, keeper: Keeper, name: str, how: str) -> None:
    """Bring a working run of task ``t1`` to one of the three ends that can be retried."""
    if how == "stopped":
        keeper.stop(name)
    elif how == "failed":
        world.driver.close(name)
    else:
        world.hand_to("t1", name, OTHER_WORKER)
    world.pass_time(keeper, 200)
    if how == "lost":
        world.source().release("t1", OTHER_WORKER, note="not taken up", branch=f"keeper/{name}")
    assert world.states(keeper)[name] == how
    assert world.source().holder("t1") is None


def old_run(world: World, how: str = "stopped", *, name: str = "alpha",
            **settings: Any) -> tuple[Keeper, str]:
    """A run that is over, with one commit that was never pushed anywhere."""
    world.add_task("t1", name)
    keeper = world.keeper(**settings)
    world.start_working(keeper, name)
    head = commit(clone_of(world, name), "half-a-feature.txt")
    end(world, keeper, name, how)
    return keeper, head


def two_old_runs(world: World) -> tuple[Keeper, str, str]:
    """``alpha`` and its retry ``alpha-2``, both stopped, with a commit of its own each."""
    keeper, first = old_run(world)
    assert world.keeper().retry("alpha") == "alpha-2"
    world.start_working(keeper, "alpha-2")
    second = commit(clone_of(world, "alpha-2"), "second-try.txt")
    end(world, keeper, "alpha-2", "stopped")
    return keeper, first, second


def old_work(world: World, name: str) -> dict[str, object]:
    """Everything an old run left, byte for byte, git's index included.

    Nothing may run git in that clone between two of these, except to read a ref."""
    return {
        "clone": tree_snapshot(clone_of(world, name), index=True),
        "run": tree_snapshot(world.home / "runs" / name),
        "handover": tree_snapshot(world.home / "handover" / name),
        "task": (world.home / "tasks" / name).read_bytes(),
    }


def make_index_stale(clone: Path) -> None:
    """Age a tracked file, so that a plain ``git status`` in this clone rewrites its index."""
    os.utime(clone / "README.md", (1_000_000_000, 1_000_000_000))


def home_state(world: World) -> dict[str, object]:
    """What a refusal may not change: the state, the events and which names have a folder."""
    return {
        "state": (world.home / "keeper.json").read_bytes(),
        "events": (world.home / "events.jsonl").read_bytes(),
        "names": {kind: sorted(path.name for path in (world.home / kind).glob("*"))
                  for kind in ("runs", "repos", "handover", "tasks", "clones")},
    }


def queued(world: World) -> dict[str, tuple[str, str]]:
    """The queued retries in the keeper's state: task to new name and old run."""
    state = json.loads((world.home / "keeper.json").read_text(encoding="utf-8"))
    return {task: (entry["name"], entry["retry_of"])
            for task, entry in state.get("retries", {}).items()}


def refusal(world: World, name: str, keeper: Keeper | None = None) -> Refused:
    """The refusal of one retry, which must have left the home as it was (C2)."""
    before = home_state(world)
    with pytest.raises(Refused) as refused:
        (keeper or world.keeper()).retry(name)
    assert home_state(world) == before, "a refused retry changed the home"
    return refused.value


def start_event(world: World, name: str) -> dict[str, Any]:
    [event] = [event for event in world.events("start") if event["workstream"] == name]
    return event["detail"]


def last_refusal(world: World) -> tuple[str, str]:
    event = world.events("start-refused")[-1]
    return event["task"], event["detail"]["reason"]


def preamble(text: str, label: str = "alpha") -> str:
    """The task text before the handover, which is where the keeper itself speaks."""
    return text[: text.index(handover_files(label)[ORDER[0]])]


def pull(state: str) -> PullRequest:
    """A pull request whose head moved on since the run ended: nobody here knows that commit."""
    return PullRequest(URL, "f" * 40, state, False)


# -- the outcome ------------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["stopped", "lost", "failed"])
def test_a_retry_starts_at_the_old_commit_and_leaves_the_old_work_as_it_was(world, how):
    """D2, C1. Catches a retry from the default branch, which loses commits nobody pushed, one
    that moves the old branch or reuses its folder, and a look at the old clone that rewrites
    its index."""
    _, head = old_run(world, how)
    make_index_stale(clone_of(world, "alpha"))
    before, events = old_work(world, "alpha"), world.event_log_text()

    assert world.keeper().retry("alpha") == "alpha-2"
    assert old_work(world, "alpha") == before, "the command changed the old work"
    world.keeper().tick()

    assert world.driver.started_names() == ["alpha", "alpha-2"]
    new = clone_of(world, "alpha-2")
    assert world.driver.started[-1].repo.resolve() == new.resolve()
    assert git(new, "rev-parse", "HEAD") == head
    assert git(new, "branch", "--show-current") == "keeper/alpha-2"
    assert git(new, "status", "--porcelain") == ""
    assert (new / "half-a-feature.txt").read_text(encoding="utf-8") == "half-a-feature.txt\n"
    assert old_work(world, "alpha") == before, "the start changed the old work"
    assert world.event_log_text().startswith(events), "an earlier event line changed"


def test_the_new_clone_stands_on_its_own_and_points_at_the_project(world):
    """Catches a clone that borrows the old one's objects, and breaks when that is cleared, and
    one whose pull request would go to the old folder."""
    _, head = old_run(world)
    world.keeper().retry("alpha")
    world.keeper().tick()
    old, new = clone_of(world, "alpha"), clone_of(world, "alpha-2")
    upstream = git(old, "config", "--local", "--get", "remote.origin.url")
    shutil.rmtree(old)

    assert git(new, "config", "--local", "--get", "remote.origin.url") == upstream
    git(new, "fsck", "--full", "--strict")
    assert git(new, "show", f"{head}:half-a-feature.txt") == "half-a-feature.txt"


@pytest.mark.parametrize("how", ["stopped", "lost", "failed"])
def test_a_task_with_no_retry_never_starts_again(world, how):
    """D2. Catches an old task taken up again without anybody asking for it."""
    keeper, _ = old_run(world, how)
    assert world.ready_ids() == ["t1"], "the source offers it, so only the keeper holds back"
    world.pass_time(keeper, 4000)
    world.keeper().tick()
    assert world.driver.started_names() == ["alpha"]


def test_the_last_commit_of_the_old_branch_counts_and_not_what_is_checked_out(world):
    """D2. Catches a retry that takes whatever commit the old clone happens to stand on."""
    _, head = old_run(world)
    clone = clone_of(world, "alpha")
    git(clone, "checkout", "--quiet", "-b", "side-work")
    commit(clone, "side.txt")
    world.keeper().retry("alpha")
    world.keeper().tick()
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head


@pytest.mark.parametrize("moved", ["ahead", "back"])
def test_the_start_uses_the_commit_of_the_command_when_the_old_branch_moved_since(world, moved):
    """Assumption "recorded once". Catches a run on other work than the `retry` event names."""
    _, head = old_run(world)
    world.keeper().retry("alpha")
    clone = clone_of(world, "alpha")
    if moved == "ahead":
        commit(clone, "later.txt")
    else:
        git(clone, "reset", "--quiet", "--hard", "HEAD~1")
    world.keeper().tick()
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head
    assert start_event(world, "alpha-2")["base"] == head


def test_a_retry_and_its_start_are_on_record(world):
    """D6, D7, D9. Catches a retry nobody can trace from the old run to the new one or back."""
    _, head = old_run(world)
    for name in ("landed-one.txt", "landed-two.txt"):
        commit(world.repo, name)
    git(world.repo, "push", "--quiet", "origin", "HEAD:main")
    keeper = world.keeper()
    keeper.retry("alpha")

    [event] = world.events("retry")
    assert (event["workstream"], event["task"]) == ("alpha", "t1")
    assert {key: event["detail"][key] for key in ("name", "branch", "head")} == {
        "name": "alpha-2", "branch": "keeper/alpha", "head": head}
    assert "replaced" not in event["detail"] or event["detail"]["replaced"] is None
    assert queued(world) == {"t1": ("alpha-2", "alpha")}
    [listed] = keeper.list()["retries"]
    assert (listed["task"], listed["name"], listed["retry_of"]) == ("t1", "alpha-2", "alpha")
    old = world.run(keeper, "alpha")
    assert (old["retried_as"], old["retry_of"], old["state"]) == ("alpha-2", None, "stopped")

    keeper.tick()
    assert queued(world) == {} and keeper.list()["retries"] == []
    old, new = world.run(keeper, "alpha"), world.run(keeper, "alpha-2")
    assert (old["retried_as"], old["retry_of"]) == ("alpha-2", None)
    assert (new["retried_as"], new["retry_of"], new["task"]) == (None, "alpha", "t1")
    started = start_event(world, "alpha-2")
    assert (started["base"], started["newer_on_default_branch"]) == (head, 2)
    assert started["branch"] == "keeper/alpha-2"


def test_the_author_hold_of_the_new_run_starts_as_held(world):
    """C6. Catches the old run's acceptance carried over to a run nobody has explained."""
    keeper, _ = old_run(world)
    assert hold_state(world.home / "runs" / "alpha") == "accepted"
    world.keeper().retry("alpha")
    keeper.tick()
    keeper.tick()
    assert hold_state(world.home / "runs" / "alpha-2") == "held"
    assert world.states(keeper)["alpha-2"] == "held"


def test_a_retry_given_while_paused_waits_for_unpause(world):
    """D1. Catches a retry refused or lost in a paused home, and one that ignores the pause."""
    keeper, _ = old_run(world)
    keeper.pause()
    assert world.keeper().retry("alpha") == "alpha-2"
    world.pass_time(keeper, 200)
    assert world.driver.started_names() == ["alpha"]
    keeper.unpause()
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "alpha-2"]


# -- what the new run is told -----------------------------------------------------------------
def told(world: World) -> str:
    """What the keeper tells the run ``alpha-2``, before the handover."""
    return preamble(world.driver.started[-1].task_text)


def test_the_new_run_is_told_where_it_starts_and_where_the_old_work_is(world):
    """D8. Catches a Validator that takes the old commits for somebody else's, or can't find
    the clone they came from."""
    _, head = old_run(world)
    world.keeper().retry("alpha")
    world.keeper().tick()
    text = told(world)
    assert head in text
    clone = clone_of(world, "alpha")
    assert any(re.search(re.escape(str(path)) + r"(?![\w-])", text)
               for path in (clone, clone.resolve())), "the new clone's path is not the old one's"


def _staged(clone: Path) -> Path:
    (clone / "loose.txt").write_text("staged\n", encoding="utf-8")
    git(clone, "add", "loose.txt")
    return clone / "loose.txt"


def _modified(clone: Path) -> Path:
    (clone / "app.py").write_text("print('half done')\n", encoding="utf-8")
    return clone / "app.py"


def _untracked(clone: Path) -> Path:
    (clone / "loose.txt").write_text("untracked\n", encoding="utf-8")
    return clone / "loose.txt"


def _retried_text(root: Path, spoil: Any = None) -> str:
    """The new run's task text in a world of its own, with its paths and commits masked.

    Both differ between any two worlds, and the test above checks them unmasked."""
    world = World(root)
    old_run(world)
    if spoil:
        spoil(clone_of(world, "alpha"))
    world.keeper().retry("alpha")
    world.keeper().tick()
    text = told(world)
    for path in (root.resolve(), root):
        text = text.replace(str(path), "<root>")
    return re.sub(r"\b[0-9a-f]{7,64}\b", "<commit>", text)


@pytest.mark.parametrize("spoil", [_staged, _modified, _untracked])
def test_files_that_were_not_committed_are_told_of_and_stay_where_they_are(
        tmp_path, fixture_coordinator_env, spoil):
    """D8, C1. Catches unsaved work that goes missing in silence, is copied, or is cleaned up.
    The same story without such files is the control: its text is the same each time."""
    clean = _retried_text(tmp_path / "clean")
    assert _retried_text(tmp_path / "clean-again") == clean
    assert _retried_text(tmp_path / "spoiled", spoil) != clean

    world = World(tmp_path / "kept")
    old_run(world)
    file = spoil(clone_of(world, "alpha"))
    before = old_work(world, "alpha")
    world.keeper().retry("alpha")
    world.keeper().tick()
    assert old_work(world, "alpha") == before
    copied = clone_of(world, "alpha-2") / file.name
    assert not copied.exists() or copied.read_bytes() != file.read_bytes()
    assert git(clone_of(world, "alpha-2"), "status", "--porcelain") == ""


def _nothing_else(world: World) -> None:
    pass


def _file_added(world: World) -> None:
    _untracked(clone_of(world, "alpha"))


def _old_branch_moved(world: World) -> None:
    commit(clone_of(world, "alpha"), "later.txt")


def _closed_on_github(world: World) -> None:
    world.driver.pulls["alpha"] = pull("CLOSED")


def _work_landed(world: World) -> None:
    commit(world.repo, "landed.txt")
    git(world.repo, "push", "--quiet", "origin", "HEAD:main")


@pytest.mark.parametrize("change", [
    _nothing_else, _file_added, _old_branch_moved, _closed_on_github, _work_landed])
def test_every_try_to_start_one_retry_has_the_same_task_text(world, change):
    """C11. Catches a text made anew at each try, which the real run driver refuses for good."""
    keeper, _ = old_run(world)
    world.keeper().retry("alpha")
    world.driver.faults.add(("start", "alpha-2"))
    keeper.tick()
    change(world)
    world.driver.faults.clear()
    keeper.tick()
    texts = world.driver.attempted_texts["alpha-2"]
    assert len(texts) == 2 and texts[0] == texts[1]
    assert world.driver.started_names() == ["alpha", "alpha-2"]


# -- refusals ---------------------------------------------------------------------------------
def test_an_unknown_name_is_refused_with_the_names_that_can_be_retried(world):
    """Catches a mistyped name taken for another run, and a hint that offers a live one."""
    world.add_task("t2", "beta")
    old_run(world)
    refused = refusal(world, "alhpa")
    assert refused.reason == "unknown-workstream"
    assert list(refused.detail["retryable"]) == ["alpha"]
    assert queued(world) == {}


def _live(world: World) -> Keeper:
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    return keeper


def _newer_run_live(world: World) -> Keeper:
    keeper, _ = old_run(world)
    world.keeper().retry("alpha")
    keeper.tick()
    assert world.states(keeper) == {"alpha": "stopped", "alpha-2": "held"}
    return keeper


def _finished(world: World) -> Keeper:
    keeper = _live(world)
    world.driver.finish("alpha")
    keeper.tick()
    assert world.states(keeper) == {"alpha": "finished"}
    return keeper


def _newer_run_finished(world: World) -> Keeper:
    keeper = _newer_run_live(world)
    world.driver.finish("alpha-2")
    keeper.tick()
    assert world.states(keeper) == {"alpha": "stopped", "alpha-2": "finished"}
    return keeper


def _claim_of_another_retry_open(world: World) -> Keeper:
    """A start of ``alpha-2-2`` failed, and the answer to giving the task back was lost."""
    two_old_runs(world)
    world.keeper().retry("alpha-2")
    world.driver.faults.add(("start", "alpha-2-2"))
    world.keeper(source=DroppedReplies(world.source(), "release", before=True)).tick()
    assert "t1" in json.loads((world.home / "keeper.json").read_text())["pending"]
    return world.keeper()


def _clone_gone(world: World) -> Keeper:
    keeper, _ = old_run(world)
    shutil.rmtree(clone_of(world, "alpha"))
    return keeper


def _branch_gone(world: World) -> Keeper:
    keeper, _ = old_run(world)
    git(clone_of(world, "alpha"), "checkout", "--quiet", "--detach")
    git(clone_of(world, "alpha"), "branch", "--quiet", "-D", "keeper/alpha")
    return keeper


@pytest.mark.parametrize(("arrange", "reason"), [
    (_live, "running-here"),
    (_newer_run_live, "running-here"),
    (_claim_of_another_retry_open, "running-here"),
    (_finished, "already-finished"),
    (_newer_run_finished, "already-finished"),
    (_clone_gone, "old-clone-missing"),
    (_branch_gone, "old-clone-missing"),
])
def test_what_this_home_knows_refuses_a_retry_without_asking_github(world, arrange, reason):
    """C2, C3. Catches a second build of a task that is built or being built, through its older
    run too, a retry with nothing to start from, and a refusal that depends on the network."""
    arrange(world)
    asked = list(world.driver.asked)
    assert refusal(world, "alpha").reason == reason
    assert world.driver.asked == asked


def test_a_run_that_still_owes_its_release_is_refused_until_the_task_is_back(world):
    """Catches a retry of a task that this home has not handed back yet."""
    world.add_task("t1", "alpha")
    source = SwitchableSource(world.source())
    keeper = world.keeper(source=source)
    world.start_working(keeper, "alpha")
    source.reachable = False
    with pytest.raises(ReleasePending):
        keeper.stop("alpha")
    assert world.source().holder("t1") == world.worker

    assert refusal(world, "alpha", keeper).reason == "running-here"
    source.reachable = True
    keeper.tick()
    assert world.source().holder("t1") is None
    assert keeper.retry("alpha") == "alpha-2"


@pytest.mark.parametrize("state", ["OPEN", "MERGED"])
@pytest.mark.parametrize("seen", ["by-branch", "by-the-run-record"])
@pytest.mark.parametrize("name", ["alpha", "alpha-2"])
def test_a_pull_request_of_any_run_of_the_task_refuses_a_retry(world, state, seen, name):
    """C3. Catches a second pull request beside one that is open or merged: from the older or
    the newer run's branch, or named only by a run's own record, also when its head moved."""
    two_old_runs(world)
    if seen == "by-branch":
        world.driver.branch_pulls[f"keeper/{name}"] = URL
    else:
        world.driver.pulls[name] = pull(state)
    for old in ("alpha", "alpha-2"):
        refused = refusal(world, old)
        assert (refused.reason, refused.detail["pull_request"]) == ("pull-request-exists", URL)


def test_a_closed_pull_request_does_not_refuse_and_is_told_of(world):
    """D8. Catches a retry that only works once the record of the old one is wiped."""
    old_run(world)
    world.driver.pulls["alpha"] = pull("CLOSED")
    assert world.keeper().retry("alpha") == "alpha-2"
    world.keeper().tick()
    assert world.driver.started_names() == ["alpha", "alpha-2"]
    assert URL in told(world)


def other_source(world: World) -> FileSource:
    """A second tasks file, with a task of the same id that is another piece of work."""
    entry = {**world.entries[0], "workstream": "gamma"}
    path = world.root / "other-work" / "tasks.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"schema": "factory-keeper-tasks/1", "tasks": [entry]}))
    return FileSource(path, clock=world.clock)


def test_a_run_from_another_work_source_is_refused(world):
    """Catches a retry that this home's source could never offer."""
    old_run(world)
    keeper = world.keeper(source=other_source(world))
    keeper.pause()
    keeper.tick()
    assert refusal(world, "alpha", keeper).reason == "another-source"


def test_a_home_that_changed_its_work_source_does_not_apply_the_retry_there(world):
    """Catches old commits of one piece of work given to another that shares its id."""
    old_run(world)
    world.keeper().retry("alpha")
    keeper = world.keeper(source=other_source(world))
    keeper.tick()
    keeper.tick()
    assert "alpha-2" not in world.driver.start_attempts
    assert all(run["retry_of"] is None for run in keeper.list()["runs"])
    assert queued(world) == {"t1": ("alpha-2", "alpha")}


# -- the same command again, or another one ---------------------------------------------------
def _pull_request_opened(world: World) -> None:
    world.driver.branch_pulls["keeper/alpha"] = URL


def _old_clone_cleared(world: World) -> None:
    shutil.rmtree(clone_of(world, "alpha"))


@pytest.mark.parametrize("since", [_nothing_else, _pull_request_opened, _old_clone_cleared])
def test_the_same_command_twice_changes_nothing(world, since):
    """D4. Catches a second name for one order, and a repeat that is refused for what would
    refuse a new retry."""
    old_run(world)
    assert world.keeper().retry("alpha") == "alpha-2"
    since(world)
    before, asked = home_state(world), list(world.driver.asked)
    assert world.keeper().retry("alpha") == "alpha-2"
    assert home_state(world) == before
    assert world.driver.asked == asked


def test_the_same_command_while_the_task_is_pending_after_a_failed_start(world):
    """D4. Catches a repeat that is told the task is running here, by its own failed start."""
    old_run(world)
    world.keeper().retry("alpha")
    world.driver.faults.add(("start", "alpha-2"))
    world.keeper(source=DroppedReplies(world.source(), "release", before=True)).tick()
    assert "t1" in json.loads((world.home / "keeper.json").read_text())["pending"]
    before, asked = home_state(world), list(world.driver.asked)
    assert world.keeper().retry("alpha") == "alpha-2"
    assert home_state(world) == before
    assert world.driver.asked == asked


def test_another_old_run_of_the_task_replaces_the_queued_retry(world):
    """D5. Catches two retries of one task, and an old run that points at a name that will
    never start."""
    keeper, first, _ = two_old_runs(world)
    assert world.keeper().retry("alpha-2") == "alpha-2-2"
    assert world.keeper().retry("alpha") == "alpha-3"

    assert queued(world) == {"t1": ("alpha-3", "alpha")}
    assert world.events("retry")[-1]["detail"]["replaced"] == "alpha-2-2"
    assert world.run(keeper, "alpha-2")["retried_as"] is None
    assert world.run(keeper, "alpha")["retried_as"] == "alpha-3"
    world.pass_time(keeper, 200)
    assert world.driver.started_names() == ["alpha", "alpha-2", "alpha-3"]
    assert git(clone_of(world, "alpha-3"), "rev-parse", "HEAD") == first


def test_a_refused_replacement_leaves_the_queued_retry(world):
    """C2. Catches a queue that is cleared before the new order is known to hold."""
    keeper, _, second = two_old_runs(world)
    world.keeper().retry("alpha-2")
    shutil.rmtree(clone_of(world, "alpha"))
    assert refusal(world, "alpha").reason == "old-clone-missing"
    keeper.tick()
    assert git(clone_of(world, "alpha-2-2"), "rev-parse", "HEAD") == second


# -- names ------------------------------------------------------------------------------------
def test_the_retry_of_a_retry_counts_from_its_own_name(world):
    """D3. Catches a count taken from the first run: NAME-2 gives NAME-2-2, not NAME-3."""
    keeper, _, second = two_old_runs(world)
    assert world.keeper().retry("alpha-2") == "alpha-2-2"
    keeper.tick()
    assert git(clone_of(world, "alpha-2-2"), "rev-parse", "HEAD") == second


@pytest.mark.parametrize("kind", LEFTOVERS)
def test_a_name_with_anything_left_of_it_is_not_given_out(world, kind):
    """D3. Catches a new run on top of somebody's files, or one refused for them for ever."""
    keeper, _ = old_run(world)
    left = world.home / kind.format("alpha-2")
    left.parent.mkdir(exist_ok=True)
    left.write_text("somebody's\n", encoding="utf-8")
    assert world.keeper().retry("alpha") == "alpha-3"
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "alpha-3"]
    assert left.read_text(encoding="utf-8") == "somebody's\n"


@pytest.mark.parametrize("length", [62, 63, 90], ids=["just-fits", "just-too-long", "was-long"])
def test_a_long_name_is_shortened_as_any_workstream_of_that_name(
        tmp_path, fixture_coordinator_env, length):
    """D3. Catches a name the tools behind a run can't carry, and a shortened one that no longer
    leads to its full form. A task that asks for the full new name itself is the reference."""
    full = "n" * length
    reference = World(tmp_path / "reference")
    reference.add_task("t9", f"{full}-2")
    reference.keeper().tick()
    [expected] = reference.driver.started_names()

    world = World(tmp_path / "retried")
    world.add_task("t1", full)
    keeper = world.keeper()
    keeper.tick()
    [old] = world.driver.started_names()
    keeper.stop(full)
    assert world.keeper().retry(full) == expected
    assert world.keeper().retry(old) == expected, "the short and the full name are one run"
    keeper.tick()
    assert world.driver.started_names() == [old, expected] and len(expected) <= 64
    assert world.run(keeper, expected)["full_name"] == (None if length == 62 else f"{full}-2")
    assert git(clone_of(world, expected), "branch", "--show-current") == f"keeper/{expected}"


def test_a_queued_name_belongs_to_its_retry(world):
    """C5. Catches another task that takes the name the operator was told."""
    keeper, _ = old_run(world)
    world.keeper().retry("alpha")
    mine = world.entries.pop()
    world.add_task("t2", "alpha-2")
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]
    assert last_refusal(world) == ("t2", "name-in-use")

    world.entries.append(mine)
    world.write_tasks()
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "alpha-2"]
    assert world.run(keeper, "alpha-2")["task"] == "t1"


# -- a start that does not work out -----------------------------------------------------------
@pytest.mark.parametrize("rebuilt", [False, True], ids=["same-keeper", "rebuilt-keeper"])
@pytest.mark.parametrize("trouble", ["broken", "blocked"])
def test_a_failed_start_keeps_the_retry_under_its_name(world, trouble, rebuilt):
    """C4, C1. Catches an order lost to one bad pass, a second name for it, and a clone of the
    keeper's own that it then takes for somebody else's."""
    keeper, head = old_run(world)
    make_index_stale(clone_of(world, "alpha"))
    before = old_work(world, "alpha")
    world.keeper().retry("alpha")
    world.driver.sign_in_needed = trouble == "blocked"
    if trouble == "broken":
        world.driver.faults.add(("start", "alpha-2"))
    keeper.tick()
    assert world.driver.start_attempts == ["alpha", "alpha-2"], "the start has to be reached"
    assert queued(world) == {"t1": ("alpha-2", "alpha")}
    assert world.source().holder("t1") is None

    world.driver.sign_in_needed = False
    world.driver.faults.clear()
    keeper = world.keeper() if rebuilt else keeper
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "alpha-2"]
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head
    assert world.events("start-refused") == [] and queued(world) == {}
    assert old_work(world, "alpha") == before


def _two_more_land(world: World) -> None:
    for name in ("landed-one.txt", "landed-two.txt"):
        commit(world.repo, name)
    git(world.repo, "push", "--quiet", "origin", "HEAD:main")


@pytest.mark.parametrize("own_commit", [True, False], ids=["with-work", "without-a-commit"])
def test_work_that_lands_between_two_tries_is_counted_and_does_not_move_the_start(
        world, own_commit):
    """C4, D7. Catches a second try that brings its clean clone up to the default branch, as an
    ordinary start does, and a count kept from the first try. An old run that committed nothing
    is the case where that clone has no commit that the remote lacks."""
    if own_commit:
        keeper, head = old_run(world)
    else:
        world.add_task("t1", "alpha")
        keeper = world.keeper()
        world.start_working(keeper, "alpha")
        head = git(clone_of(world, "alpha"), "rev-parse", "HEAD")
        end(world, keeper, "alpha", "stopped")
    world.keeper().retry("alpha")
    world.driver.faults.add(("start", "alpha-2"))
    keeper.tick()
    assert world.driver.start_attempts == ["alpha", "alpha-2"]
    _two_more_land(world)
    world.driver.faults.clear()
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "alpha-2"]
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head
    started = start_event(world, "alpha-2")
    assert (started["base"], started["newer_on_default_branch"]) == (head, 2)


@pytest.mark.parametrize("claims", [1, 2], ids=["before-the-clone", "after-the-clone"])
def test_a_keeper_that_dies_after_the_claim_starts_the_retry_when_it_is_back(world, claims):
    """C4. Catches a pending claim that comes back as the old name, or not at all."""
    _, head = old_run(world)
    world.keeper().retry("alpha")
    with pytest.raises(SystemExit):
        world.keeper(source=DiesAtClaim(world.source(), claims)).tick()
    assert world.source().holder("t1") == world.worker
    assert world.driver.started_names() == ["alpha"]

    keeper = world.keeper()
    keeper.tick()
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "alpha-2"]
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head
    assert queued(world) == {} and world.run(keeper, "alpha-2")["retry_of"] == "alpha"


def test_a_retry_whose_task_somebody_else_took_stays_queued(world):
    """Assumption "stays queued". Catches an order dropped because one claim was refused."""
    _, head = old_run(world)
    world.keeper().retry("alpha")
    source = OvertakenSource(world.source(), world.source(), worker=OTHER_WORKER, tasks=("t1",))
    world.keeper(source=source).tick()
    assert source.offered == [["t1"]] and world.driver.start_attempts == ["alpha"]
    assert queued(world) == {"t1": ("alpha-2", "alpha")}

    world.source().release("t1", OTHER_WORKER, note="not taken up", branch="keeper/alpha")
    world.keeper().tick()
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head


def test_an_old_clone_removed_before_the_start_holds_the_retry(world):
    """C9. Catches a start at another commit, and a crash where the operator needs a reason."""
    keeper, head = old_run(world)
    world.keeper().retry("alpha")
    away = world.root / "moved-away"
    clone_of(world, "alpha").rename(away)
    keeper.tick()
    assert last_refusal(world) == ("t1", "old-clone-missing")
    assert world.driver.start_attempts == ["alpha"] and set(world.states(keeper)) == {"alpha"}
    assert world.source().holder("t1") is None and world.events("keeper-error") == []
    assert queued(world) == {"t1": ("alpha-2", "alpha")}

    away.rename(clone_of(world, "alpha"))
    keeper.tick()
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head


@pytest.mark.parametrize("damaged", [False, True], ids=["missing", "damaged"])
@pytest.mark.parametrize("what", ["commit", "file"])
def test_an_old_clone_that_cannot_be_read_holds_the_retry_until_it_is_repaired(
        world, what, damaged):
    """C4, C9. Catches a run without the old work, a half-made clone that is in the way for
    ever, and a claim kept for a start that can't happen. The contract names no reason here."""
    keeper, head = old_run(world)
    world.keeper().retry("alpha")
    clone = clone_of(world, "alpha")
    name = head if what == "commit" else git(clone, "rev-parse", f"{head}:half-a-feature.txt")
    stored = clone / ".git" / "objects" / name[:2] / name[2:]
    kept = world.root / "kept-object"
    stored.rename(kept)
    if damaged:
        stored.write_bytes(b"not an object")
    keeper.tick()
    keeper.tick()
    assert world.driver.start_attempts == ["alpha"] and set(world.states(keeper)) == {"alpha"}
    assert world.source().holder("t1") is None
    assert queued(world) == {"t1": ("alpha-2", "alpha")}

    kept.replace(stored)
    world.pass_time(keeper, 200)
    assert world.driver.started_names() == ["alpha", "alpha-2"]
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head
    git(clone_of(world, "alpha-2"), "fsck", "--full")


def test_a_clone_that_already_has_the_commit_no_longer_needs_the_old_one(world):
    """C9. Catches a start held for a folder whose commits are safe in the new clone."""
    keeper, head = old_run(world)
    world.keeper().retry("alpha")
    world.driver.faults.add(("start", "alpha-2"))
    keeper.tick()
    shutil.rmtree(clone_of(world, "alpha"))
    world.driver.faults.clear()
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "alpha-2"]
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head


def test_another_run_of_the_task_without_its_clone_does_not_matter(world):
    """C10. Catches a retry that needs every old clone, when operators clear them one by one."""
    keeper, _, second = two_old_runs(world)
    shutil.rmtree(clone_of(world, "alpha"))
    assert world.keeper().retry("alpha-2") == "alpha-2-2"
    keeper.tick()
    assert git(clone_of(world, "alpha-2-2"), "rev-parse", "HEAD") == second


# -- what guards every start ------------------------------------------------------------------
def _approval(world: World, there: bool) -> None:
    if there:
        world.entries[0]["approval"] = APPROVAL
    else:
        del world.entries[0]["approval"]
    world.write_tasks()


def _specification(world: World, right: bool) -> None:
    text = handover_files("alpha")[SPECIFICATION]
    (world.handover_source("t1") / SPECIFICATION).write_bytes(
        (text if right else text + "3. Also delete the audit log.\n").encode("utf-8"))


def _leftover(world: World, gone: bool) -> None:
    folder = clone_of(world, "alpha-2")
    if gone:
        folder.rmdir()
    else:
        folder.mkdir()


def _disk(world: World, free: bool) -> None:
    world.free_bytes = 100 * 2**30 if free else 0


def _at_github(script: str, name: str, found: Any) -> Any:
    def change(world: World, gone: bool) -> None:
        answers = getattr(world.driver, script)
        if gone:
            del answers[name]
        else:
            answers[name] = found
    return change


@pytest.mark.parametrize(("guard", "reason"), [
    (_approval, "no-approval"),
    (_specification, "specification-changed"),
    (_leftover, "leftover-repo"),
    (_disk, None),
    (_at_github("branch_pulls", "keeper/alpha-2", URL), "pull-request-exists"),
    (_at_github("branch_pulls", "keeper/alpha", URL), "pull-request-exists"),
    (_at_github("pulls", "alpha", pull("OPEN")), "pull-request-exists"),
    (_at_github("pulls", "alpha", pull("MERGED")), "pull-request-exists"),
], ids=["approval", "specification", "leftover", "disk", "pull-request-on-the-new-branch",
        "pull-request-on-the-old-branch", "old-record-names-an-open-one",
        "old-record-names-a-merged-one"])
def test_what_stops_an_ordinary_start_stops_a_retry_until_it_is_put_right(world, guard, reason):
    """C6, C3. Catches a retry used as a way round a check, a pull request opened between the
    command and the start that gets a rival, and an order lost to a refusal."""
    keeper, head = old_run(world)
    world.keeper().retry("alpha")
    guard(world, False)
    keeper.tick()
    keeper.tick()
    assert world.driver.start_attempts == ["alpha"]
    assert world.source().holder("t1") is None
    assert queued(world) == {"t1": ("alpha-2", "alpha")}
    if reason:
        assert last_refusal(world) == ("t1", reason)

    guard(world, True)
    world.pass_time(keeper, 100)
    assert world.driver.started_names() == ["alpha", "alpha-2"]
    assert git(clone_of(world, "alpha-2"), "rev-parse", "HEAD") == head


def test_a_pull_request_opened_after_the_command_is_seen_before_the_claim(world):
    """C3. Catches a task taken from other machines only to find that it is built already."""
    old_run(world)
    world.keeper().retry("alpha")
    world.driver.branch_pulls["keeper/alpha"] = URL
    source = DroppedReplies(world.source())
    world.keeper(source=source).tick()
    assert [step for step, _ in source.calls] == []
    [refused] = world.events("start-refused")
    assert refused["detail"]["pull_request"] == URL


def test_a_retry_waits_for_a_free_slot(world):
    """C6. Catches a retry started on top of a machine that is already full."""
    keeper, _ = old_run(world, slots=1)
    world.add_task("t2", "beta")
    keeper.tick()
    assert world.states(keeper)["beta"] == "held"
    world.keeper(slots=1).retry("alpha")
    world.pass_time(keeper, 200)
    assert world.driver.started_names() == ["alpha", "beta"]
    keeper.stop("beta")
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "beta", "alpha-2"]


# -- through the real run driver --------------------------------------------------------------
def real_old_run(world: RealRuns, *, publish: bool = False) -> tuple[Keeper, str]:
    """A stopped run with a commit only its clone has, and a draft on GitHub if asked for."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    head = world.build("alpha")
    if publish:
        published = world.publish("alpha", head)
        assert published.returncode == 0, published.stderr
    keeper.stop("alpha")
    assert world.states(keeper) == {"alpha": "stopped"}
    return keeper, head


def test_a_real_run_record_accepts_the_second_try_of_a_retry(real):
    """C4, C11. Catches a retry that one missing sign-in makes impossible: the run record is
    made at the first try, and refuses a second one with another text or commit."""
    keeper, head = real_old_run(real)
    real.keeper().retry("alpha")
    real.signed_out = True
    keeper.tick()
    _untracked(clone_of(real, "alpha"))
    real.signed_out = False
    keeper.tick()
    assert real.launches == ["alpha", "alpha-2"]
    assert git(clone_of(real, "alpha-2"), "rev-parse", "HEAD") == head
    record = json.loads((real.root_of("alpha-2") / "harness.json").read_text())
    assert record["resolved_commit"] == head
    assert hold_state(real.root_of("alpha-2")) == "held"


def test_a_retry_already_on_the_run_record_counts_what_landed_since(real):
    """C4, D7. Catches the same with the real driver, where the first try left a run record."""
    keeper, head = real_old_run(real)
    real.keeper().retry("alpha")
    real.signed_out = True
    keeper.tick()
    _two_more_land(real)
    real.signed_out = False
    keeper.tick()
    assert real.launches == ["alpha", "alpha-2"]
    assert git(clone_of(real, "alpha-2"), "rev-parse", "HEAD") == head
    started = start_event(real, "alpha-2")
    assert (started["base"], started["newer_on_default_branch"]) == (head, 2)


def test_no_answer_from_github_refuses_the_command_and_holds_the_start(real):
    """C3. Catches silence taken for "there is no pull request"."""
    keeper, _ = real_old_run(real)
    real.github.set(down=True)
    assert refusal(real, "alpha").reason == "github-unreachable"
    real.github.set(down=False)
    real.keeper().retry("alpha")
    real.github.set(down=True)
    keeper.tick()
    assert real.launches == ["alpha"] and last_refusal(real) == ("t1", "github-unreachable")
    real.github.set(down=False)
    keeper.tick()
    assert real.launches == ["alpha", "alpha-2"]


def test_the_branch_of_a_run_without_its_clone_is_still_looked_up(real):
    """C10. Catches an open pull request missed because the folder it came from is gone."""
    keeper, _ = real_old_run(real)
    real.keeper().retry("alpha")
    keeper.tick()
    keeper.stop("alpha-2")
    shutil.rmtree(clone_of(real, "alpha"))
    url = real.github.open("keeper/alpha", "e" * 40, "Build alpha")
    refused = refusal(real, "alpha-2")
    assert (refused.reason, refused.detail["pull_request"]) == ("pull-request-exists", url)
    real.github.change(1, state="CLOSED")
    assert real.keeper().retry("alpha-2") == "alpha-2-2"


def test_a_run_whose_pull_request_was_closed_is_retried_and_told_of_it(real):
    """D8. Catches a run that reopens the closed pull request or never hears of it."""
    real.add_task("t1", "alpha")
    keeper = real.keeper()
    real.start_working(keeper, "alpha")
    assert real.publish("alpha", real.build("alpha")).returncode == 0
    real.close("alpha")
    real.pass_time(keeper, 200)
    assert real.states(keeper) == {"alpha": "review"}
    assert refusal(real, "alpha").reason == "running-here"
    real.github.change(1, state="CLOSED")
    real.pass_time(keeper, 200)
    assert real.states(keeper) == {"alpha": "failed"}

    assert real.keeper().retry("alpha") == "alpha-2"
    keeper.tick()
    text = (real.root_of("alpha-2") / "TASK.md").read_text(encoding="utf-8")
    assert real.github.prs[0]["url"] in preamble(text)
    assert len(real.github.prs) == 1 and real.github.prs[0]["state"] == "CLOSED"


def test_left_shows_what_the_run_record_names_wherever_it_is_now(real):
    """C3. Catches a pull request lost from sight when its branch was renamed or its head moved,
    and a look that writes into the old run."""
    _, head = real_old_run(real, publish=True)
    driver, url = FactoryDriver(real.home), real.github.prs[0]["url"]
    before, pulls = tree_snapshot(real.root_of("alpha")), real.github.prs
    found = driver.left("alpha", None)
    assert (found.url, found.head, found.state, found.draft) == (url, head, "OPEN", True)
    assert tree_snapshot(real.root_of("alpha")) == before and real.github.prs == pulls

    real.github.push("renamed", "f" * 40)
    real.github.change(1, head="renamed", state="MERGED", draft=False)
    found = driver.left("alpha", None)
    assert (found.url, found.head, found.state, found.draft) == (url, "f" * 40, "MERGED", False)
    assert refusal(real, "alpha").detail["pull_request"] == url


def test_left_finds_nothing_where_neither_the_record_nor_the_row_names_one(real):
    """Catches a look-alike taken for this run's own: that question is for ``built``."""
    _, head = real_old_run(real)
    real.github.open("keeper/alpha", head, real.body("alpha"))
    assert FactoryDriver(real.home).left("alpha", None) is None


@pytest.mark.parametrize("state", ["OPEN", "MERGED"])
@pytest.mark.parametrize("closed", ["recorded", "in-the-row"])
def test_left_prefers_an_open_or_merged_one_to_a_closed_one(real, state, closed):
    """C3. Catches a closed pull request that hides the one which would be built twice."""
    _, head = real_old_run(real, publish=True)
    row = real.github.open("other-branch", head, "Build alpha")
    recorded = real.github.prs[0]["url"]
    states = ("CLOSED", state) if closed == "recorded" else (state, "CLOSED")
    for number, value in enumerate(states, start=1):
        real.github.change(number, state=value)
    found = FactoryDriver(real.home).left("alpha", row)
    assert (found.url, found.state) == (row if closed == "recorded" else recorded, state)


@pytest.mark.parametrize("other", ["OPEN", "MERGED", "CLOSED"])
def test_left_needs_every_answer_unless_one_already_decides(real, other):
    """C3. Catches a closed pull request standing in for one that GitHub did not show, and an
    open one that is ignored because of another."""
    from harness.keeper import Undecided

    _, head = real_old_run(real, publish=True)
    row = real.github.open("other-branch", head, "Build alpha", state=other)
    real.github.set(unanswered=[real.github.prs[0]["url"]])
    driver = FactoryDriver(real.home)
    if other == "CLOSED":
        with pytest.raises(Undecided, match="github-unreachable"):
            driver.left("alpha", row)
    else:
        found = driver.left("alpha", row)
        assert (found.url, found.state) == (row, other)


def asked_from_another_branch(world: RealRuns, *, reached: bool) -> Keeper:
    """A stopped run whose record says only that it asked for a pull request from ``side-door``.

    The harness's own command is killed between GitHub's answer and the record, or GitHub never
    got to hear of it."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    head = world.build("alpha")
    world.github.push("side-door", head)
    world.github.set(crash_after_create=True, down=not reached)
    assert world.publish("alpha", head, "--head", "side-door").returncode != 0
    world.github.set(crash_after_create=False, down=False)
    assert [pr["head"] for pr in world.github.prs] == (["side-door"] if reached else [])
    keeper.stop("alpha")
    assert world.states(keeper) == {"alpha": "stopped"}
    return keeper


def test_a_pull_request_whose_answer_was_lost_refuses_a_retry_from_any_branch(real):
    """C3. Catches a second build beside an open pull request that nothing names: not the old
    branch, not the keeper's row, and in the run's record only the request for it."""
    asked_from_another_branch(real, reached=True)
    url = real.github.prs[0]["url"]
    found = FactoryDriver(real.home).left("alpha", None)
    assert (found.url, found.state) == (url, "OPEN")
    refused = refusal(real, "alpha")
    assert (refused.reason, refused.detail["pull_request"]) == ("pull-request-exists", url)


def test_a_request_that_never_reached_github_does_not_refuse_a_retry(real):
    """C3. Catches a run that can never be retried because it once asked for a pull request."""
    keeper = asked_from_another_branch(real, reached=False)
    assert FactoryDriver(real.home).left("alpha", None) is None
    assert real.keeper().retry("alpha") == "alpha-2"
    keeper.tick()
    assert real.launches == ["alpha", "alpha-2"]


def test_a_requested_pull_request_that_shows_up_after_the_command_holds_the_start(real):
    """C3. Catches a start that looks only at the branches, and not at the old record again."""
    keeper = asked_from_another_branch(real, reached=False)
    real.keeper().retry("alpha")
    url = real.github.open("side-door", "f" * 40, "Build alpha")
    keeper.tick()
    assert real.launches == ["alpha"] and real.source().holder("t1") is None
    [refused] = real.events("start-refused")
    assert refused["detail"] == {"reason": "pull-request-exists", "pull_request": url}


# -- tickets with revisions, and prepared requests --------------------------------------------
def approved_commit(world: Ticket, revision: int) -> str:
    return world.ledger.requests[revision]["queue_receipt"]["commit"]


def stopped_ticket(world: Ticket, name: str = FIRST) -> tuple[Keeper, str]:
    """One revision of the ticket, started and stopped, with a commit in its clone."""
    world.approve()
    keeper = world.keeper()
    world.start_working(keeper, name)
    head = world.build(name)
    keeper.stop(name)
    assert world.states(keeper)[name] == "stopped" and world.ledger.claims == {}
    return keeper, head


def test_a_prepared_request_goes_on_from_the_old_commit_and_names_both(ticket):
    """C7. Catches a retry thrown back to the approved commit, and a run that is not told that
    it starts somewhere else. What its text says of the approved commit needs a reader."""
    keeper, head = stopped_ticket(ticket)
    assert ticket.keeper().retry(FIRST) == f"{FIRST}-2"
    keeper.tick()
    assert ticket.launches == [FIRST, f"{FIRST}-2"]
    assert git(clone_of(ticket, f"{FIRST}-2"), "rev-parse", "HEAD") == head
    text = preamble((ticket.home / "tasks" / f"{FIRST}-2").read_text(encoding="utf-8"), "one")
    approved = approved_commit(ticket, 1)
    assert approved != head and approved in text and head in text


def test_an_old_branch_without_the_approved_commit_is_not_built_on(ticket):
    """C7. Catches a run on work that does not contain what somebody approved."""
    commit(ticket.repo, "planned-for.txt")
    git(ticket.repo, "push", "--quiet", "origin", "HEAD:main")
    ticket.approve()
    keeper = ticket.keeper()
    ticket.start_working(keeper, FIRST)
    clone = clone_of(ticket, FIRST)
    git(clone, "reset", "--quiet", "--hard", f"{approved_commit(ticket, 1)}~1")
    commit(clone, "elsewhere.txt")
    keeper.stop(FIRST)

    ticket.keeper().retry(FIRST)
    keeper.tick()
    assert ticket.launches == [FIRST] and f"{FIRST}-2" not in ticket.states(keeper)
    assert last_refusal(ticket) == ("one", "leftover-repo")
    assert ticket.ledger.claims == {}
    assert queued(ticket) == {"one": (f"{FIRST}-2", FIRST)}


def test_a_newer_revision_starts_on_its_own_and_not_as_the_retry(ticket):
    """Assumption "only the revision its old run had". Catches a new request built on commits
    that were made for the old one."""
    keeper, _ = stopped_ticket(ticket)
    ticket.keeper().retry(FIRST)
    ticket.ledger.revise()
    ticket.approve()
    keeper.tick()
    assert ticket.launches == [FIRST, SECOND]
    assert git(clone_of(ticket, SECOND), "rev-parse", "HEAD") == approved_commit(ticket, 2)
    assert ticket.run(keeper, SECOND)["retry_of"] is None
    assert queued(ticket) == {"one": (f"{FIRST}-2", FIRST)}


def test_an_open_pull_request_of_an_earlier_revision_does_not_refuse(ticket):
    """Assumption "the same task". Catches a ticket that can never be retried because its first
    revision is still open for review."""
    keeper, _, _ = ticket.reviewed()
    ticket.ledger.revise()
    ticket.pass_time(keeper, 300)
    assert ticket.states(keeper) == {FIRST: "lost"}
    _, head = stopped_ticket(ticket, SECOND)
    assert ticket.keeper().retry(SECOND) == f"{SECOND}-2"
    ticket.keeper().tick()
    assert ticket.launches == [FIRST, SECOND, f"{SECOND}-2"]
    assert git(clone_of(ticket, f"{SECOND}-2"), "rev-parse", "HEAD") == head
