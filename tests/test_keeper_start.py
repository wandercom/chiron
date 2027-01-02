"""What the keeper checks before a build starts, and what it prepares for one.

Invariant: nothing starts that was not approved as written. A task with no recorded
approval, a specification that no longer matches its fingerprint, or a handover with a file
missing is refused with its own reason, is not claimed, gets nothing prepared, and does not
hold up the tasks behind it. A task that passes gets a clean clone of its own (the owner's
checkout is never changed), a private copy of the handover beside the run, and a task text
that carries the handover whole and in order. The build is held until its Validator's
explanation is accepted.

Real: the keeper, the file work source, git, the file system. Double: the run driver, which
records the start the keeper asked for and the task text as it stood at that moment.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from harness.keeper import Keeper, Refused, hold_state
from tests.keeper_support import (
    NO_KEY,
    ORDER,
    SPECIFICATION,
    TIMESTAMP,
    DroppedReplies,
    World,
    git,
    handover_files,
    is_temporary,
    iso,
)


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


def _change_specification(world: World, task_id: str) -> None:
    spec = world.handover_source(task_id) / SPECIFICATION
    spec.write_text(spec.read_text(encoding="utf-8") + "3. Also delete the audit log.\n",
                    encoding="utf-8")


def _drop_handover_file(world: World, task_id: str, name: str = "0-read-me-first.md") -> None:
    (world.handover_source(task_id) / name).unlink()


def mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


CASES = {
    "approval-key-absent": (NO_KEY, None, "no-approval"),
    "approval-null": (None, None, "no-approval"),
    "approval-without-by": ({"at": "2026-12-28T20:48:00Z", "source": "a chat"}, None,
                            "no-approval"),
    "specification-edited-after-approval": (..., _change_specification,
                                            "specification-changed"),
    "handover-file-missing": (..., _drop_handover_file, "handover-incomplete"),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_task_that_fails_its_check_is_refused_with_its_reason_and_nothing_is_taken(
        world, case):
    """Catches unapproved or altered work being started, a refusal that hides which check
    failed, a refused task left claimed or half prepared, a bad task blocking the good one
    behind it, and the refusal being repeated on every pass."""
    approval, damage, reason = CASES[case]
    if approval is ...:
        world.add_task("t-bad", "bad")
    else:
        world.add_task("t-bad", "bad", approval=approval)
    if damage is not None:
        damage(world, "t-bad")
    world.add_task("t-good", "good")
    keeper = world.keeper()

    keeper.tick()
    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["good"]
    refused = world.events("start-refused")
    assert len(refused) == 1, refused
    assert (refused[0]["task"], refused[0]["workstream"]) == ("t-bad", "bad")
    assert refused[0]["detail"]["reason"] == reason
    if reason == "handover-incomplete":
        assert list(refused[0]["detail"]["missing"]) == ["0-read-me-first.md"]
    assert world.ready_ids() == ["t-bad"], "the refused task must stay unclaimed"
    for folder in ("repos", "handover", "runs"):
        assert not (world.home / folder / "bad").exists(), f"{folder}/bad was prepared"
    assert set(world.states(keeper)) == {"good"}
    assert [event["workstream"] for event in world.events("start")] == ["good"]


def test_the_first_failing_check_names_the_refusal(world):
    """Catches the checks running in another order, so the owner is told to fix the wrong
    thing: approval is checked before the fingerprint, the fingerprint before the files."""
    world.add_task("t-all", "all-three", approval=NO_KEY)
    _change_specification(world, "t-all")
    _drop_handover_file(world, "t-all")
    world.add_task("t-two", "last-two")
    _change_specification(world, "t-two")
    _drop_handover_file(world, "t-two")

    world.keeper().tick()

    reasons = {event["task"]: event["detail"]["reason"]
               for event in world.events("start-refused")}
    assert reasons == {"t-all": "no-approval", "t-two": "specification-changed"}
    assert world.driver.started == []


def test_a_refused_task_starts_once_its_handover_is_complete(world):
    """Catches a refusal that sticks after the owner has put the missing file back."""
    world.add_task("t1", "alpha")
    missing = world.handover_source("t1") / "0-read-me-first.md"
    kept = missing.read_bytes()
    missing.unlink()
    keeper = world.keeper()
    keeper.tick()
    assert world.driver.started == []

    missing.write_bytes(kept)
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert len(world.events("start-refused")) == 1


def test_a_task_for_a_workstream_name_already_live_is_refused(world):
    """Catches two builds answering to one name, so a message or a stop meant for one
    reaches the other."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "alpha")
    keeper = world.keeper()

    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert [event["task"] for event in world.events("start")] == ["t1"]
    refused = world.events("start-refused")
    assert [(event["task"], event["detail"]["reason"]) for event in refused] == [
        ("t2", "name-in-use")]
    assert world.ready_ids() == ["t2"]


def _checkout_snapshot(repo) -> dict[str, object]:
    return {
        "head": git(repo, "rev-parse", "HEAD"),
        "branch": git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "refs": git(repo, "for-each-ref"),
        "status": git(repo, "status", "--porcelain"),
        "files": {path.name: path.read_bytes() for path in sorted(repo.iterdir())
                  if path.is_file()},
    }


def test_the_run_gets_a_clean_clone_of_its_own_and_the_checkout_is_untouched(world):
    """Catches a build started inside the owner's own checkout, a clone that carries the
    owner's unsaved edits, one on the wrong branch, one that still leans on the owner's
    repository, and any change at all to that repository."""
    committed = (world.repo / "README.md").read_bytes()
    (world.repo / "README.md").write_text("the owner's unsaved edit\n", encoding="utf-8")
    (world.repo / "scratch.txt").write_text("untracked notes\n", encoding="utf-8")
    before = _checkout_snapshot(world.repo)
    world.add_task("t1", "alpha")
    keeper = world.keeper()

    keeper.tick()

    clone = world.home / "repos" / "alpha"
    assert git(clone, "rev-parse", "--abbrev-ref", "HEAD") == "keeper/alpha"
    assert git(clone, "rev-parse", "HEAD") == before["head"]
    assert git(clone, "status", "--porcelain") == ""
    assert (clone / "README.md").read_bytes() == committed
    assert not (clone / "scratch.txt").exists()
    common = git(clone, "rev-parse", "--path-format=absolute", "--git-common-dir")
    assert clone.resolve() in Path(common).resolve().parents, (
        "the clone must own its git directory, not share the owner's")
    alternates = Path(common) / "objects" / "info" / "alternates"
    assert not alternates.exists() or not alternates.read_text(encoding="utf-8").strip()
    assert _checkout_snapshot(world.repo) == before

    [call] = world.driver.started
    assert call.name == "alpha"
    assert call.repo.resolve() == clone.resolve()


def test_the_handover_is_copied_private_beside_the_run_and_carried_whole_in_order(world):
    """Catches a Validator that never gets the conversation, gets it cut or reordered, or
    gets it from a folder others can read or that sits inside the repository."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()

    keeper.tick()

    texts = handover_files("alpha")
    copy = world.home / "handover" / "alpha"
    clone = world.home / "repos" / "alpha"
    assert mode(world.home) == 0o700
    assert mode(copy) == 0o700
    for name in ORDER:
        assert (copy / name).read_bytes() == texts[name].encode("utf-8")
        assert mode(copy / name) == 0o600
        assert not (clone / name).exists()

    [call] = world.driver.started
    places = []
    for name in ORDER:
        assert texts[name] in call.task_text, f"{name} is not carried whole and unchanged"
        places.append(call.task_text.index(texts[name]))
    assert places == sorted(places), "conversation first, then the specification, then the rest"
    preamble = call.task_text[: places[0]]
    assert str(copy) in preamble or str(copy.resolve()) in preamble, (
        "the text before the handover must point the Validator at the copied folder")

    [started] = world.events("start")
    assert (started["workstream"], started["task"]) == ("alpha", "t1")
    assert started["ts"] == iso(world.clock.now)
    assert started["detail"]["branch"] == "keeper/alpha"
    run_root = world.home / "runs" / "alpha"
    assert Path(started["detail"]["run_root"]).resolve() == run_root.resolve()

    listing = keeper.list()
    assert (listing["slots"], listing["occupied"], listing["paused"]) == (3, 1, False)
    listed = world.run(keeper, "alpha")
    assert (listed["task"], listed["state"], listed["restarts"]) == ("t1", "held", 0)
    assert (listed["branch"], listed["question"]) == ("keeper/alpha", None)
    assert Path(listed["run_root"]).resolve() == run_root.resolve()
    assert TIMESTAMP.match(listed["since"])


def test_a_specification_changed_after_the_start_does_not_touch_the_running_build(world):
    """Catches a running build being stopped, refused or handed the unapproved new text
    when the owner edits the specification mid-run; it keeps the version it was approved
    with, and is still resumed if it dies."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    approved = handover_files("alpha")[SPECIFICATION].encode("utf-8")

    _change_specification(world, "t1")
    world.pass_time(keeper, 300)
    world.driver.kill("alpha")
    keeper.tick()

    assert (world.home / "handover" / "alpha" / SPECIFICATION).read_bytes() == approved
    assert world.driver.stopped == []
    assert world.events("start-refused") == []
    assert world.driver.started_names() == ["alpha"]
    assert world.driver.resumed == ["alpha"]


def test_a_kept_run_is_held_until_its_own_explanation_is_accepted(world, tmp_path):
    """Catches a Coder or Tester being allowed to start before the Validator's explanation
    was accepted, one build's acceptance releasing another, an acceptance forgotten when
    the keeper is rebuilt, and a run the keeper never started being held."""
    elsewhere = tmp_path / "someone-elses-run"
    elsewhere.mkdir()
    (elsewhere / "task.md").write_text("started by hand\n", encoding="utf-8")
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper()

    keeper.tick()

    alpha, beta = world.home / "runs" / "alpha", world.home / "runs" / "beta"
    assert hold_state(elsewhere) == "none"
    assert (hold_state(alpha), hold_state(beta)) == ("held", "held")
    assert world.states(keeper) == {"alpha": "held", "beta": "held"}

    keeper.accept("alpha", by="owner", source="the planning talk, 21:05")
    keeper.tick()

    assert (hold_state(alpha), hold_state(beta)) == ("accepted", "held")
    assert world.states(keeper) == {"alpha": "working", "beta": "held"}
    [accepted] = world.events("accepted")
    assert accepted["workstream"] == "alpha"
    assert (accepted["detail"]["by"], accepted["detail"]["source"]) == (
        "owner", "the planning talk, 21:05")

    with pytest.raises(Refused) as unknown:
        keeper.accept("gamma", by="owner", source="the planning talk")
    assert unknown.value.reason == "unknown-workstream"
    assert sorted(unknown.value.detail["live"]) == ["alpha", "beta"]

    rebuilt = world.keeper()
    rebuilt.tick()
    assert (hold_state(alpha), hold_state(beta)) == ("accepted", "held")
    assert world.states(rebuilt) == {"alpha": "working", "beta": "held"}
    assert elsewhere.is_dir() and hold_state(elsewhere) == "none"


def test_a_temporary_home_is_refused_unless_it_is_allowed(world):
    """Catches builds kept in a folder the machine clears on reboot, where a restart would
    lose every run's work."""
    if not is_temporary(world.home.parent):
        pytest.skip("this check needs pytest's tmp_path to be inside a temporary folder")
    world.add_task("t1", "alpha")

    with pytest.raises(Refused) as refusal:
        keeper = Keeper(world.home, world.source(), world.driver, worker=world.worker,
                        clock=world.clock, disk_free=lambda _path: world.free_bytes)
        keeper.tick()

    assert refusal.value.reason == "temporary-home"
    assert world.driver.started == []
    assert world.ready_ids() == ["t1"]
    assert not world.home.exists(), "a refused home must not be created"


UPSTREAM = "https://unreachable.invalid/team/project.git"


def test_the_clone_points_at_the_repository_s_own_upstream(world, monkeypatch):
    """Catches a build whose pull request would go to the owner's local checkout, or to the
    keeper's own copy, instead of the project's real upstream. The operator's Git settings lead
    to it, as a sign-in would, and only the plain address is carried into the clone."""
    config = world.root / "operator-gitconfig"
    config.write_text(f'[url "{world.remote}"]\n\tinsteadOf = {UPSTREAM}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    git(world.repo, "remote", "set-url", "origin", UPSTREAM)
    before = _checkout_snapshot(world.repo)
    world.add_task("t1", "alpha")

    world.keeper().tick()

    assert world.driver.started_names() == ["alpha"]
    clone = world.home / "repos" / "alpha"
    assert git(clone, "config", "--local", "--get", "remote.origin.url") == UPSTREAM
    assert git(clone, "rev-parse", "HEAD") == before["head"]
    assert git(world.repo, "config", "--local", "--get", "remote.origin.url") == UPSTREAM
    assert _checkout_snapshot(world.repo) == before


CONVERSATION, READ_ME = ORDER[0], ORDER[2]
BAD_ORDERS = {
    "only-the-specification": ((SPECIFICATION,), None),
    "specification-first": ((SPECIFICATION, CONVERSATION, READ_ME), None),
    "an-entry-twice": ((CONVERSATION, SPECIFICATION, CONVERSATION), None),
    "specification-third": ((CONVERSATION, READ_ME, SPECIFICATION), None),
    "specification-first-and-a-file-missing": ((SPECIFICATION, CONVERSATION, READ_ME),
                                               READ_ME),
}


@pytest.mark.parametrize("case", sorted(BAD_ORDERS))
def test_a_handover_whose_order_does_not_put_the_conversation_first_is_refused(world, case):
    """Catches a Validator started without the conversation, with the specification ahead
    of it, or with one file standing in twice: the build would begin from the wrong text.
    Every file may be present and the order still be wrong, so the refusal has to say it
    is the order, and list as missing only what really is."""
    order, dropped = BAD_ORDERS[case]
    world.add_task("t-bad", "bad", order=order)
    if dropped:
        _drop_handover_file(world, "t-bad", dropped)
    world.add_task("t-good", "good")
    keeper = world.keeper()

    keeper.tick()
    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["good"]
    [refused] = world.events("start-refused")
    assert (refused["task"], refused["workstream"]) == ("t-bad", "bad")
    assert refused["detail"]["reason"] == "handover-incomplete"
    assert refused["detail"]["order"] == "invalid"
    assert list(refused["detail"]["missing"]) == ([dropped] if dropped else [])
    assert world.ready_ids() == ["t-bad"], "the refused task must stay unclaimed"
    for folder in ("repos", "handover", "runs"):
        assert not (world.home / folder / "bad").exists(), f"{folder}/bad was prepared"


def test_a_task_that_asks_for_the_reserved_name_is_refused(world):
    """Catches a build answering to the word that means every build, so that stopping
    everything and stopping that one build could no longer be told apart. A second task
    with the same name gets the same reason, not the one for a name already in use."""
    world.add_task("t1", "all")
    world.add_task("t2", "all")
    world.add_task("t3", "alpha")
    keeper = world.keeper()

    keeper.tick()
    keeper.tick()
    keeper.tick()

    assert world.driver.start_attempts == ["alpha"]
    refused = world.events("start-refused")
    assert sorted((event["task"], event["workstream"], event["detail"]["reason"])
                  for event in refused) == [("t1", "all", "reserved-name"),
                                            ("t2", "all", "reserved-name")]
    assert world.ready_ids() == ["t1", "t2"]
    for folder in ("repos", "handover", "runs"):
        assert not (world.home / folder / "all").exists(), f"{folder}/all was prepared"
    assert set(world.states(keeper)) == {"alpha"}


TASK_ENDING = ("Finish when the checks are green; say \"done\" \u2014 nothing more.\n"
               "Leave the branch `as it is` and open nothing.")
FILE_ENDING = "Hand the branch to the reviewers' queue and end there."
ENDINGS = {
    "the-task-says": (TASK_ENDING, None, TASK_ENDING),
    "the-file-says": (NO_KEY, FILE_ENDING, FILE_ENDING),
    "both-say-and-the-task-wins": (TASK_ENDING, FILE_ENDING, TASK_ENDING),
    "neither-says": (NO_KEY, None, None),
}


@pytest.mark.parametrize("case", sorted(ENDINGS))
def test_the_prepared_task_text_ends_where_the_task_says_and_nowhere_else(world, case):
    """Catches a keeper that decides for every team where a build ends: an ending of its
    own written into the task text, the task's ending dropped or reworded, or the
    file-wide ending overriding a task's own. Neither these endings nor this handover
    mention a pull request, so those words must not turn up in the text at all."""
    own, shared, expected = ENDINGS[case]
    world.completion = shared
    world.add_task("t1", "alpha", completion=own)
    keeper = world.keeper()

    keeper.tick()

    [call] = world.driver.started
    texts = handover_files("alpha")
    preamble = call.task_text[: min(call.task_text.index(texts[name]) for name in ORDER)]
    for ending in (TASK_ENDING, FILE_ENDING):
        if ending == expected:
            assert ending in preamble, "the ending must come before the handover, unchanged"
        else:
            assert ending not in call.task_text
    assert "pull request" not in call.task_text.casefold()
    assert all("pull request" not in text.casefold() for text in texts.values()), (
        "this fixture's handover must not mention one, or the check above proves nothing")


@pytest.mark.parametrize("before", [False, True], ids=["reply-lost", "request-lost"])
@pytest.mark.parametrize("rebuilt", [False, True], ids=["same-keeper", "rebuilt-keeper"])
def test_a_claim_with_no_answer_becomes_one_claim_and_one_run(world, before, rebuilt):
    """Catches a task held for good with nothing building it: the source recorded the
    claim, its answer never came, and nobody offers a held task again. The keeper cannot
    tell that from a claim that never arrived, so both must end the same way."""
    world.add_task("t1", "alpha")
    source = DroppedReplies(world.source(), "claim", before=before)
    keeper = world.keeper(source=source)
    keeper.tick()
    assert world.driver.started == []

    if rebuilt:
        keeper = world.keeper(source=source)
    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert world.source().holder("t1") == world.worker
    assert world.states(keeper) == {"alpha": "held"}
    # Asked for, asked for once more, and confirmed once the clone is there.
    assert source.calls == [("claim", "t1")] * 3 and len(set(source.revisions)) == 1
    assert world.events("claim-lost") == []


def test_a_keeper_killed_while_it_claims_starts_that_task_once_when_it_is_back(world):
    """Catches a claim remembered only in memory, which dies with the keeper."""
    world.add_task("t1", "alpha")
    source = DroppedReplies(world.source(), "claim", killed=True)
    with pytest.raises(SystemExit):
        world.keeper(source=source).tick()
    assert world.holder("t1") == world.worker

    rebuilt = world.keeper(source=source)
    rebuilt.tick()
    rebuilt.tick()
    assert world.driver.started_names() == ["alpha"]
    assert source.calls == [("claim", "t1")] * 3


def test_a_claim_with_no_answer_is_left_to_the_worker_who_got_the_task(world):
    world.add_task("t1", "alpha")
    source = DroppedReplies(world.source(), "claim", before=True)
    keeper = world.keeper(source=source)
    keeper.tick()
    world.source().claim("t1", "host-b:keeper", branch="keeper/alpha", lease_seconds=10**6)
    world.pass_time(keeper, 300)

    assert world.driver.started == []
    assert world.holder("t1") == "host-b:keeper"
    assert source.calls == [("claim", "t1")] * 2, "one retry, and no release of their claim"


def test_a_claim_with_no_answer_is_handed_back_when_nothing_may_start(world):
    """Catches a paused machine sitting on a task that another machine could build."""
    world.add_task("t1", "alpha")
    keeper = world.keeper(source=DroppedReplies(world.source(), "claim"))
    keeper.tick()
    assert world.holder("t1") == world.worker
    keeper.pause()
    keeper.tick()

    assert world.holder("t1") is None
    assert world.driver.started == []
    keeper.unpause()
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]


def test_a_claim_with_no_answer_is_not_started_on_terms_that_changed_since(world):
    """Catches a build of instructions the task no longer carries. The old claim is
    dropped, and the task is claimed again as it now stands."""
    entry = world.add_task("t1", "alpha")
    source = DroppedReplies(world.source(), "claim", before=True)
    keeper = world.keeper(source=source)
    keeper.tick()
    entry["title"] = "Build something else"
    world.write_tasks()
    keeper.tick()
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    lost, retried, fresh, confirmed = source.revisions
    assert lost == retried != fresh == confirmed


@pytest.mark.parametrize("before", [False, True], ids=["reply-lost", "request-lost"])
def test_a_task_whose_build_would_not_start_is_handed_back_even_if_that_answer_is_lost(
        world, before):
    """Catches the same orphan one step later: the start failed, and giving the task back
    went unanswered."""
    world.add_task("t1", "alpha")
    source = DroppedReplies(world.source(), "release", before=before)
    keeper = world.keeper(source=source)
    world.driver.faults.add(("start", "alpha"))
    keeper.tick()
    keeper.pause()
    keeper.tick()
    assert world.holder("t1") is None

    world.driver.faults.clear()
    keeper.unpause()
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]
    assert world.holder("t1") == world.worker
