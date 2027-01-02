"""A run whose pull request is open waits for a review. It has not failed, and is not done.

Normative. Source: the approved plan of 2026-12-29, item 13, "The keeper records a draft as
awaiting review, not failed", with its two limits: a draft is not completed work, and it must
not free what depends on it.

Real: the keeper, its work file, the run driver, the run record with its ``pr`` command, git and
process teardown. Doubles: the ``gh`` executable, the seats and the clock (``keeper_github``).
"""

from __future__ import annotations

import pytest

from harness.keeper import SourceUnavailable
from tests.keeper_github import RealRuns
from tests.keeper_support import SwitchableSource


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch):
    world = RealRuns(tmp_path, monkeypatch)
    yield world
    world.crash()


def opened_a_draft(world, *extra, **settings):
    """One accepted run has opened its draft, and another task waits for that work."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta", after=("t1",))
    keeper = world.keeper(slots=1, **settings)
    world.start_working(keeper, "alpha")
    commit = world.build("alpha")
    published = world.publish("alpha", commit, *extra)
    assert published.returncode == 0, published.stderr
    return keeper, commit


def test_a_run_that_ends_at_its_draft_awaits_review_and_frees_nothing(world):
    """Catches the draft written off as a failure and its task handed to someone who builds it
    again, and the opposite mistake: a draft counted as done, so dependent work starts."""
    keeper, commit = opened_a_draft(world)
    world.close("alpha")
    world.pass_time(keeper, 8000, step=250)

    assert world.events("failure") == [] == world.events("finished")
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["pull_request"]) == ("review", world.github.prs[0]["url"])
    [waits] = world.events("awaiting-review")
    assert (waits["task"], waits["detail"]) == (
        "t1", {"pull_request": world.github.prs[0]["url"], "head": commit})
    assert world.holder("t1") == world.worker, "nobody else may build it again"
    assert world.launches == ["alpha"], "beta depends on work nobody has reviewed"
    assert world.ready_ids() == []


def test_a_draft_that_awaits_review_leaves_its_slot_to_other_work(world):
    """Catches a machine that stops building because its slots are full of finished drafts."""
    keeper, _ = opened_a_draft(world)
    world.add_task("t3", "gamma")
    world.close("alpha")
    world.pass_time(keeper, 200)
    assert world.launches == ["alpha", "gamma"]
    assert keeper.list()["occupied"] == 1


def test_a_reviewed_draft_whose_checks_turn_green_completes_its_task(world):
    """Catches a wait that never ends: only the review was missing, and dependents start then."""
    keeper, commit = opened_a_draft(world)
    world.close("alpha")
    world.pass_time(keeper, 200)
    world.github.change(1, draft=False)
    world.pass_time(keeper, 200)
    assert world.run(keeper, "alpha")["state"] == "review", "its checks have not passed yet"

    world.github.change(1, checks="SUCCESS")
    world.pass_time(keeper, 200)
    [finished] = world.events("finished")
    assert commit in finished["detail"]["evidence"]
    assert world.holder("t1") == "<already-done>"
    assert world.launches == ["alpha", "beta"]


def test_a_draft_somebody_closed_is_a_failure(world):
    """Catches a rejected draft that keeps its task and its paths for ever."""
    keeper, _ = opened_a_draft(world)
    world.close("alpha")
    world.pass_time(keeper, 200)
    world.github.change(1, state="CLOSED")
    world.pass_time(keeper, 200)
    [failure] = world.events("failure")
    assert "closed" in failure["detail"]["note"]
    assert world.holder("t1") is None
    assert world.launches == ["alpha"]


def test_a_run_out_of_restarts_with_an_open_draft_awaits_review(world):
    keeper, _ = opened_a_draft(world, max_restarts=0)
    world.crash()
    world.pass_time(keeper, 400)
    assert world.events("failure") == [] == world.events("restart")
    assert world.run(keeper, "alpha")["state"] == "review"
    assert len(world.events("awaiting-review")) == 1


@pytest.mark.parametrize(("change", "reason", "then"), [
    ({"down": True}, "github-unreachable", {"down": False}),
    ({"branches": {"keeper/alpha": "f" * 40}}, "pull-request-head-changed", None),
], ids=["outage", "moved"])
def test_what_github_does_not_settle_is_held_by_name(world, change, reason, then):
    """Catches an outage, or a branch somebody pushed to, reported as a failed build."""
    keeper, commit = opened_a_draft(world)
    world.close("alpha")
    world.github.set(**change)
    world.pass_time(keeper, 400)
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["reason"]) == ("undecided", reason)
    assert [event["detail"]["reason"] for event in world.events("undecided")] == [reason]
    assert world.events("failure") == [] and world.holder("t1") == world.worker

    world.github.set(**(then or {"branches": {"keeper/alpha": commit}}))
    world.pass_time(keeper, 200)
    listed = world.run(keeper, "alpha")
    assert (listed["state"], listed["reason"]) == ("review", None)


def test_an_outage_does_not_announce_a_known_draft_again(world):
    keeper, _ = opened_a_draft(world)
    world.close("alpha")
    world.pass_time(keeper, 200)
    for down in (True, False, True, False):
        world.github.set(down=down)
        world.pass_time(keeper, 200)
        assert world.run(keeper, "alpha")["state"] == "review"
    assert len(world.events("awaiting-review")) == 1 and world.events("undecided") == []


def test_a_merge_without_seen_checks_is_held_and_not_counted_as_done(world):
    """A merge alone proves nothing, and building merged work again helps nobody."""
    keeper, _ = opened_a_draft(world)
    world.close("alpha")
    world.github.change(1, state="MERGED", draft=False)
    world.pass_time(keeper, 200)
    assert world.run(keeper, "alpha")["reason"] == "merged-without-green-checks"
    assert world.events("finished") == [] == world.events("failure")
    assert world.launches == ["alpha"]


def test_a_merge_with_its_named_checks_green_completes_the_task(world):
    keeper, _ = opened_a_draft(world, "--shutdown-check", "gate/ci")
    world.close("alpha")
    world.github.change(1, state="MERGED", draft=False, checks="SUCCESS")
    world.pass_time(keeper, 200)
    assert len(world.events("finished")) == 1


def test_a_long_outage_of_the_work_source_restarts_no_draft(world):
    """Nothing runs for it, so the end of its claim has nothing to stop or start again."""
    source = SwitchableSource(world.source())
    keeper, _ = opened_a_draft(world, source=source)
    world.close("alpha")
    world.pass_time(keeper, 200)
    source.reachable = False
    world.pass_time(keeper, 8000, step=250)
    with pytest.raises(SourceUnavailable):
        source.holder("t1")
    source.reachable = True
    world.pass_time(keeper, 200)
    assert world.run(keeper, "alpha")["state"] == "review"
    assert world.launches == ["alpha"]
    assert len(world.events("awaiting-review")) == 1


def test_an_operator_can_give_up_a_draft(world):
    keeper, _ = opened_a_draft(world)
    world.close("alpha")
    world.pass_time(keeper, 200)
    keeper.stop("alpha")
    assert world.run(keeper, "alpha")["state"] == "stopped"
    assert world.holder("t1") is None
