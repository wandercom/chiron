"""A ticket revised while its first revision is built, through the real ledger.

Real: the ledger's service over loopback on a throwaway store, the producer of the prepared
requests, the keepers of two homes, their driver, the run record and git. Doubles: ``gh``, the
seats and the keepers' clock. Set FACTORY_TEST_SYNEDRION to a Synedrion checkout to run it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from factory_runtime.prepared_request import prepare_queue_handoff
from harness import keeper_synedrion
from tests.keeper_github import RealRuns
from tests.keeper_support import SPECIFICATION, git, sha256_file
from tests.test_keeper_receipts import GOOD
from tests.test_keeper_receipts_ledger import independently, keeper_for, offered, receipts
from tests.test_keeper_two_machines import ledger  # noqa: F401 - the shared service fixture

TICKET = "ticket-01"
FIRST, SECOND = f"{TICKET}-r1", f"{TICKET}-r2"


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch, ledger):  # noqa: F811
    synedrion, settings, _ = ledger
    world = RealRuns(tmp_path, monkeypatch)
    world.worker, world.synedrion = "mac-1", synedrion
    world.mine, world.checker = settings(world, "mac-1"), settings(world, "mac-2")
    # The fixture's own task is somebody else's here.
    assert synedrion("claim", "alpha", "--worker", "somebody", "--engineer", "ada")["ok"]
    yield world
    world.crash()


def arrives(world, revision):
    """The producer's own output for a revision, as a planner hands it to the ledger."""
    repo, path = world.repo, f"requests/{TICKET}-{revision}.json"
    core = dict(
        request=dict(id=TICKET, revision=revision, source_ref="thread-7",
                     source_state="verified", evidence_sha256="a" * 64),
        target=dict(repository_id="shop", commit=git(repo, "rev-parse", "HEAD"),
                    tree=git(repo, "rev-parse", "HEAD^{tree}")),
        plan=dict(capability=f"Show the fee, take {revision}.", architecture="Only the app.",
                  testing="With and without a fee."),
        spec_identity=dict(goal="See the fee.", contract="Same total.", risk="None known."))
    (repo / "requests").mkdir(exist_ok=True)
    (repo / path).write_text(json.dumps(
        dict(core, schema="factory-prepared-task-document/1")))
    git(repo, "add", path)
    git(repo, "commit", "--quiet", "-m", f"Request revision {revision}")
    document = dict(repository_id="shop", commit=git(repo, "rev-parse", "HEAD"), path=path,
                    sha256=sha256_file(repo / path))
    handoff = prepare_queue_handoff(
        dict(core, schema="factory-prepared-request/3", task_document_ref=document),
        repository=repo, repository_id="shop")
    answer = world.synedrion("prepared", "add", "--receipt", json.dumps(handoff))
    assert answer["ok"], answer


def approve(world, revision):
    """What a person says, naming the revision."""
    spec = world.root / "handover" / SPECIFICATION
    answer = world.synedrion(
        "goal", "approve", "g", "--by", "ada", "--words", "Yes", "--where", "talk",
        "--said-at", datetime.now(UTC).isoformat(), "--spec", str(spec),
        "--spec-sha256", sha256_file(spec), "--finish", '["Guests see the fee"]',
        "--repos", "shop", "--handover", str(spec.parent), "--replaces", str(revision - 1),
        "--requests", json.dumps([dict(task=TICKET, revision=revision, item=1)]))
    assert answer["ok"], answer


def tie(world, revision):
    answer = world.synedrion("task", "tie", TICKET, "--item", "1", "--revision", str(revision),
                             "--contribution", "c")
    if answer["ok"]:
        assert world.synedrion("task", "recut", TICKET, "--paths", "app.py")["ok"]
    return answer


def first_built(world, *, draft):
    """Revision 1 is built, and its pull request waits for somebody."""
    arrives(world, 1)
    assert tie(world, 1)["ok"], "the first revision is under the goal's approval"
    keeper = keeper_for(world)
    world.start_working(keeper, FIRST)
    commit = world.build(FIRST)
    assert world.publish(FIRST, commit).returncode == 0
    if not draft:
        world.github.change(1, draft=False, checks="SUCCESS")
    world.close(FIRST)
    world.pass_time(keeper, 200)
    assert receipts(world, TICKET) == [("draft", "mac-1", commit)]
    return keeper, commit


@pytest.mark.parametrize("draft", [True, False], ids=["draft", "ready-and-green"])
def test_a_new_revision_is_built_once_and_finishes_on_its_own_receipts(world, draft):
    keeper, old = first_built(world, draft=draft)
    before = world.github.prs
    arrives(world, 2)
    world.pass_time(keeper, 200)
    assert world.states(keeper) == {FIRST: "lost"}
    assert tie(world, 2)["reason"] == "approval-before-revision"
    world.pass_time(keeper, 200)
    assert world.launches == [FIRST], "the ledger has not let revision 2 start"

    approve(world, 2)
    assert tie(world, 2)["ok"]
    assert offered(world) == [TICKET]
    world.start_working(keeper, SECOND)
    [event] = [e for e in world.synedrion("events", "--task", TICKET)["events"]
               if e["kind"] == "claim" and (e["detail"].get("handover") or {}).get("revision")]
    handover = event["detail"]["handover"]
    assert (handover["revision"], handover["commit"], handover["link"]) == (
        1, old, before[0]["url"])
    new = world.build(SECOND)
    assert world.publish(SECOND, new).returncode == 0
    world.github.change(2, draft=False, checks="SUCCESS")
    world.close(SECOND)
    world.pass_time(keeper, 200)
    assert receipts(world, TICKET) == [("draft", "mac-1", new)]
    merged = world.synedrion("receipt", "merged", TICKET, "--by", "ada", "--commit", old,
                             "--merge-commit", "e" * 40)
    assert merged["reason"] == "wrong-commit", "merging the old one finishes nothing"
    assert world.run(keeper, SECOND)["state"] == "undecided"

    # The second Validator looks for a clone by the name of the task.
    (world.home / "repos" / TICKET).symlink_to(world.home / "repos" / SECOND)
    assert independently(world, GOOD, TICKET)["ok"]
    world.pass_time(keeper, 200)
    assert world.states(keeper) == {FIRST: "lost", SECOND: "finished"}
    assert world.launches == [FIRST, SECOND]
    assert world.github.prs[:1] == before and len(world.github.prs) == 2


def test_a_revision_that_was_handed_back_is_not_built_by_another_keeper(world):
    keeper, _ = first_built(world, draft=True)
    arrives(world, 2)
    world.pass_time(keeper, 200)
    approve(world, 2)
    assert tie(world, 2)["ok"]
    world.start_working(keeper, SECOND)
    new = world.build(SECOND)
    assert world.publish(SECOND, new).returncode == 0
    world.crash()
    keeper.stop(SECOND)
    assert offered(world) == [TICKET]

    second = world.sibling("keeper-home-b", "mac-2")
    rival = second.keeper(source=keeper_synedrion.load(world.checker)[0])
    second.pass_time(rival, 200)
    world.pass_time(keeper, 200)
    assert world.launches == [FIRST, SECOND], "one build of revision 2, on either machine"
    [refused] = second.events("start-refused")
    assert refused["detail"] == {"reason": "pull-request-exists",
                                 "pull_request": world.github.prs[1]["url"]}


def test_another_keeper_builds_a_revision_whose_first_one_is_still_open(world):
    """Catches the old draft keeping every other machine from the new revision."""
    keeper, _ = first_built(world, draft=True)
    arrives(world, 2)
    world.pass_time(keeper, 200)
    approve(world, 2)
    assert tie(world, 2)["ok"]
    second = world.sibling("keeper-home-b", "mac-2")
    rival = second.keeper(source=keeper_synedrion.load(world.checker)[0])
    rival.tick()
    world.pass_time(keeper, 200)
    assert second.states(rival) == {SECOND: "held"}
    assert world.launches == [FIRST, SECOND]
    assert world.github.prs[0]["state"] == "OPEN"
