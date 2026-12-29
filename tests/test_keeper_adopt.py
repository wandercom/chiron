"""A pull request whose receipt was lost is found again, and only its own run adopts it.

Normative. Source: the approved plan of 2026-12-29, item 12, "After a crash the keeper finds
and adopts the pull request it already opened": one build, one draft, one question. A pull
request is adopted only on the run's own trailer, branch and head, never for looking alike. What
cannot be decided is held under a name, neither built again nor called failed.

Real: the keeper, its work file, the run driver, the run record with its ``pr`` command (killed
for real between GitHub's answer and the record), git and process teardown. Doubles: the
``gh`` executable, the seats and the clock (``keeper_github``).
"""

from __future__ import annotations

import signal

import pytest

from harness import run_lifecycle, run_record
from tests.keeper_github import RealRuns
from tests.keeper_support import git

QUESTION = "I explained the job back. May I start?"


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch):
    world = RealRuns(tmp_path, monkeypatch)
    yield world
    world.crash()


def at_work(world, **settings):
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta", after=("t1",))
    keeper = world.keeper(slots=1, **settings)
    keeper.tick()
    world.ask("alpha", QUESTION)
    keeper.tick()
    keeper.accept("alpha", by="owner", source="explained back in the planning talk")
    world.answer("alpha")
    keeper.tick()
    return keeper


def loses_the_receipt(world):
    """GitHub opens the draft, and the machine dies before the run could write that down."""
    commit = world.build("alpha")
    world.github.set(crash_after_create=True)
    assert world.publish("alpha", commit).returncode == -signal.SIGKILL
    world.github.set(crash_after_create=False)
    assert len(world.github.prs) == 1
    assert not (world.root_of("alpha") / run_lifecycle.TRACK).exists()
    return commit


def one_build_one_draft_one_question(world):
    assert [event["workstream"] for event in world.events("start")] == ["alpha"]
    assert len(world.github.prs) == 1
    assert [event["detail"]["text"] for event in world.events("question")] == [QUESTION]
    assert world.events("failure") == [] == world.events("finished")


def test_a_closed_run_adopts_the_draft_it_lost_the_receipt_of(world):
    """Catches the draft called a failure, so its task is given away and built twice."""
    at_work(world)
    commit = loses_the_receipt(world)
    world.close("alpha")
    keeper = world.keeper(slots=1)
    world.pass_time(keeper, 400)

    one_build_one_draft_one_question(world)
    url = world.github.prs[0]["url"]
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["pull_request"]) == ("review", url)
    [adopted] = world.events("adopted")
    assert adopted["detail"] == {"pull_request": url, "head": commit}
    assert world.holder("t1") == world.worker
    assert world.launches == ["alpha"]


def test_a_dead_run_is_told_of_its_draft_when_it_is_resumed(world):
    """Catches a resumed Validator that does not know of its draft and opens another."""
    at_work(world)
    loses_the_receipt(world)
    world.crash()
    keeper = world.keeper(slots=1)
    keeper.tick()
    assert world.launches == ["alpha", "alpha"]
    assert world.github.prs[0]["url"] in world.inbox("alpha")[-1]

    world.close("alpha")
    world.pass_time(keeper, 200)
    one_build_one_draft_one_question(world)
    assert world.run(keeper, "alpha")["state"] == "review"
    assert len(world.events("adopted")) == 1


def test_checks_named_for_the_lost_draft_still_decide(world):
    at_work(world)
    commit = world.build("alpha")
    world.github.set(crash_after_create=True)
    world.publish("alpha", commit, "--shutdown-check", "gate/ci")
    world.close("alpha")
    world.github.change(1, state="MERGED", draft=False, checks="SUCCESS")
    world.pass_time(world.keeper(), 200)
    [finished] = world.events("finished")
    assert commit in finished["detail"]["evidence"]


def test_a_draft_opened_without_the_harness_is_found_by_branch_and_proof(world):
    """A run from an older version, or a Validator that used GitHub's own command."""
    at_work(world)
    commit = world.build("alpha")
    url = world.github.open("keeper/alpha", commit, world.body("alpha"))
    world.close("alpha")
    keeper = world.keeper()
    world.pass_time(keeper, 200)
    assert world.run(keeper, "alpha")["pull_request"] == url
    assert world.run(keeper, "alpha")["state"] == "review"


@pytest.mark.parametrize("flaw", ["other-run", "other-head", "no-trailers", "no-body"])
def test_a_draft_that_does_not_prove_itself_is_held_and_not_adopted(world, flaw):
    """Catches somebody else's pull request on the same branch taken for this run's work."""
    at_work(world)
    commit = world.build("alpha", trailers=flaw != "no-trailers")
    body = world.body("alpha")
    if flaw == "other-run":
        body = body.replace("FactoryRun: alpha", "FactoryRun: alpha-2")
    if flaw == "no-body":
        body = "Build alpha"
    url = world.github.open(
        "keeper/alpha", "e" * 40 if flaw == "other-head" else commit, body)
    world.close("alpha")
    keeper = world.keeper()
    world.pass_time(keeper, 400)
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["reason"], listed["pull_request"]) == (
        "undecided", "pull-request-not-proven", url)
    assert world.events("adopted") == [] == world.events("failure")
    assert world.holder("t1") == world.worker
    assert not (world.root_of("alpha") / run_lifecycle.TRACK).exists()


def test_a_pull_request_with_no_commit_of_this_run_proves_nothing(world):
    """An earlier run of the same name can have left one whose head this clone started from."""
    at_work(world)
    clone = world.home / "repos" / "alpha"
    world.github.open("keeper/alpha", git(clone, "rev-parse", "HEAD"), world.body("alpha"))
    world.close("alpha")
    keeper = world.keeper()
    world.pass_time(keeper, 200)
    assert world.run(keeper, "alpha")["reason"] == "pull-request-not-proven"
    assert world.events("adopted") == []


def test_a_look_alike_on_another_branch_or_fork_is_not_this_runs(world):
    at_work(world)
    commit = world.build("alpha")
    world.github.open("alpha", commit, world.body("alpha"))
    world.github.open("stranger:keeper/alpha", commit, world.body("alpha"))
    world.close("alpha")
    keeper = world.keeper()
    world.pass_time(keeper, 200)
    [failure] = world.events("failure")
    assert failure["detail"]["note"] == "closed without completion evidence"
    assert world.events("adopted") == []


def test_two_drafts_that_both_prove_themselves_are_held(world):
    at_work(world)
    commit = world.build("alpha")
    for _ in range(2):
        world.github.open("keeper/alpha", commit, world.body("alpha"))
    world.close("alpha")
    keeper = world.keeper()
    world.pass_time(keeper, 200)
    assert world.run(keeper, "alpha")["reason"] == "several-pull-requests"
    assert world.events("adopted") == []


@pytest.mark.parametrize("reached", [True, False], ids=["draft-exists", "never-reached-github"])
def test_a_lost_receipt_during_an_outage_restarts_nothing_until_github_answers(world, reached):
    at_work(world)
    commit = world.build("alpha")
    world.github.set(crash_after_create=True, down=not reached)
    world.publish("alpha", commit)
    world.github.set(crash_after_create=False, down=True)
    world.crash()
    keeper = world.keeper(slots=1)
    world.pass_time(keeper, 8000, step=250)
    assert world.launches == ["alpha"]
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["reason"]) == ("undecided", "github-unreachable")
    assert len(world.events("undecided")) == 1 and world.events("failure") == []

    world.github.set(down=False)
    world.pass_time(keeper, 200)
    assert world.launches == ["alpha", "alpha"]
    assert world.run(keeper, "alpha")["state"] == "working"
    assert len(world.events("adopted")) == reached == len(world.github.prs)


def test_a_held_restart_survives_a_sign_in_and_repeats_no_question(world):
    """Catches a run that is only waiting to be resumed taken for one that is over, and its
    open question put to the owner a second time."""
    at_work(world)
    world.ask("alpha", "Which port?")
    keeper = world.keeper(slots=1)
    keeper.tick()
    loses_the_receipt(world)
    world.crash()
    world.github.set(down=True)
    world.pass_time(keeper, 200)
    world.github.set(down=False)
    world.signed_out = True
    world.pass_time(keeper, 400)
    assert world.launches == ["alpha"]
    assert world.events("failure") == [] and world.run(keeper, "alpha")["state"] == "dead"

    world.signed_out = False
    world.pass_time(keeper, 400)
    assert world.launches == ["alpha", "alpha"]
    assert world.run(keeper, "alpha")["state"] == "waiting"
    assert [event["detail"]["text"] for event in world.events("question")] == [
        QUESTION, "Which port?"]


def test_a_run_that_never_asked_for_a_pull_request_restarts_without_github(world):
    at_work(world)
    world.crash()
    calls = len(world.github.read()["calls"])
    world.github.set(down=True)
    keeper = world.keeper(slots=1)
    keeper.tick()
    assert world.launches == ["alpha", "alpha"]
    assert len(world.github.read()["calls"]) == calls


@pytest.mark.parametrize("state", ["OPEN", "MERGED"])
def test_a_task_that_already_has_a_pull_request_is_not_built_again(world, state):
    """Another machine, or a lost home, left it. Nothing here can prove whose it is."""
    world.add_task("t1", "alpha")
    url = world.github.open("keeper/alpha", "e" * 40, "Build alpha", state=state)
    keeper = world.keeper()
    world.pass_time(keeper, 300)
    assert world.launches == [] and world.holder("t1") is None
    [refused] = world.events("start-refused")
    assert refused["detail"] == {"reason": "pull-request-exists", "pull_request": url}

    world.github.change(1, state="CLOSED")
    keeper.tick()
    assert world.launches == ["alpha"]


def test_nothing_is_built_while_github_cannot_say_whether_it_was_built_before(world):
    world.add_task("t1", "alpha")
    world.github.set(down=True)
    keeper = world.keeper()
    world.pass_time(keeper, 300)
    assert world.launches == []
    [refused] = world.events("start-refused")
    assert refused["detail"]["reason"] == "github-unreachable"
    world.github.set(down=False)
    keeper.tick()
    assert world.launches == ["alpha"]


def test_a_recorded_draft_needs_no_adoption(world):
    keeper = at_work(world)
    assert world.publish("alpha", world.build("alpha")).returncode == 0
    world.crash()
    calls = len(world.github.read()["calls"])
    keeper.tick()
    assert world.launches == ["alpha", "alpha"]
    assert len(world.github.read()["calls"]) == calls
    assert run_record.load(world.home / "runs", "alpha")
    assert world.events("adopted") == []
