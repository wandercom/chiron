"""A ticket that is revised after an earlier revision was built.

Every revision gets a run, a branch and a pull request of its own, once. The source alone says
when a newer one may start. The keeper only gives up the old build, which nobody can finish any
more, and leaves its pull request as it is.

Real: the keeper, its driver, the run record and its ``pr`` command, git and teardown. Doubles:
``gh``, the seats, the clock, and ``Tickets``, a ledger with the documented rules of a prepared
request. ``test_keeper_revisions_ledger`` tells the main story through the real one.
"""

from __future__ import annotations

import json
import signal

import pytest

from harness import keeper_synedrion
from harness.keeper import SourceUnavailable
from tests.keeper_support import ORDER, World, make_remote, prepared_request
from tests.test_keeper_receipts import Build, Ledger
from tests.test_keeper_synedrion import offer

FIRST, SECOND = "one-r1", "one-r2"


class Tickets(Ledger):
    """One ticket, ``one``. A newer revision waits for the claim, and then for an approval."""

    current = latest = 1

    def __init__(self):
        super().__init__()
        self.requests = {}

    def approve(self, world):
        """A person approves the revision the ticket stands at, so the ledger offers it."""
        self.offers.clear()
        offer(world, self, "one")
        if self.current not in self.requests:
            self.requests[self.current] = prepared_request(world.repo, "one", self.current)
        self.offers[0].update(offer=f"digest-{self.current}",
                              prepared_receipt=self.requests[self.current]["queue_receipt"])

    def revise(self):
        self.latest += 1
        self._move()

    def _move(self):
        if self.latest > self.current and "one" not in self.claims:
            self.current = self.latest
            self.offers.clear()
            self.receipts.clear()

    def answer(self, path, body):
        if path == "done" and self.latest > self.current:
            return 409, {"ok": False, "reason": "revision-superseded"}
        status, reply = super().answer(path, body)
        if path == "beat" and status == 200 and self.latest > self.current:
            reply = {**reply, "newer_revision": self.latest}
        self._move()
        return status, reply


class Ticket(Build):
    def __init__(self, root, monkeypatch):
        super().__init__(root, monkeypatch)
        self.ledger = Tickets()

    def approve(self):
        folder = self.handover_source("one")
        if folder.exists():
            folder.rename(folder.with_name(f"one-until-{self.ledger.current}"))
        self.ledger.approve(self)

    def reviewed(self):
        """Revision 1 is built, and its draft waits for somebody."""
        self.approve()
        keeper = self.keeper()
        self.start_working(keeper, FIRST)
        commit = self.build(FIRST)
        url = self.deliver(commit, draft=True, checks="PENDING", name=FIRST)
        self.pass_time(keeper, 100)
        assert self.states(keeper) == {FIRST: "review"}
        return keeper, commit, url


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch):
    world = Ticket(tmp_path, monkeypatch)
    yield world
    world.crash()


def test_a_revision_of_a_reviewed_draft_is_built_once_beside_it(world):
    """Catches the draft that waits forever, and the new revision that nobody builds."""
    keeper, old, url = world.reviewed()
    before = world.github.prs
    world.ledger.revise()
    world.pass_time(keeper, 300)
    assert world.states(keeper) == {FIRST: "lost"}
    assert world.events("claim-lost")[0]["detail"] == {"holder": "revision-superseded"}
    assert world.launches == [FIRST], "nothing starts before somebody approves it"

    world.approve()
    world.start_working(keeper, SECOND)
    new = world.build(SECOND)
    world.publish(SECOND, new)
    world.close(SECOND)
    world.pass_time(keeper, 400)
    assert world.launches == [FIRST, SECOND]
    assert world.ledger.drafts() == [(new, world.github.prs[1]["url"])]
    assert new != old and world.github.prs[1]["url"] != url
    assert world.github.prs[:1] == before, "the earlier pull request is left as it was"
    assert world.github.prs[1]["head"] == f"keeper/{SECOND}"
    assert f"FactoryRun: {SECOND}" in world.github.prs[1]["body"]
    changes = {call[1] for call in world.github.read()["calls"]}
    assert changes <= {"create", "list", "view", "checks"}


def test_the_run_is_told_which_revision_it_builds(world):
    world.approve()
    world.keeper().tick()
    text = (world.home / "tasks" / FIRST).read_text()
    assert "revision 1 of the prepared request one" in text
    words = world.ledger.offers[0]["prepared_receipt"]["task_document_ref"]
    assert all(words[key] in text for key in ("path", "commit", "sha256"))
    assert "earlier revision may still be open" in text


def test_a_newer_revision_stops_no_build_that_still_goes(world):
    """The ledger lets it wait, so the work under way is not thrown away here."""
    world.approve()
    keeper = world.keeper()
    world.start_working(keeper, FIRST)
    world.ledger.revise()
    world.build(FIRST)
    world.pass_time(keeper, 300)
    assert world.states(keeper) == {FIRST: "working"}
    assert world.ledger.bodies("release") == []

    world.close(FIRST)
    world.pass_time(keeper, 200)
    assert world.states(keeper) == {FIRST: "failed"}, "it ended with nothing to show"
    assert len(world.ledger.bodies("release")) == 1 and world.events("claim-lost") == []


def test_the_draft_is_on_record_before_the_build_is_given_up(world):
    """Catches a hand-over that no longer names where the earlier work stands."""
    world.approve()
    keeper = world.keeper()
    world.start_working(keeper, FIRST)
    world.ledger.revise()
    commit = world.build(FIRST)
    url = world.deliver(commit, draft=True, name=FIRST)
    world.github.set(down=True)
    world.pass_time(keeper, 300)
    assert world.run(keeper, FIRST)["reason"] == "github-unreachable"
    assert world.ledger.bodies("release") == []

    world.github.set(down=False)
    world.pass_time(keeper, 200)
    [sent] = world.ledger.bodies("receipt/draft")
    assert (sent["commit"], sent["link"]) == (commit, url)
    paths = [path for path, _, _ in world.ledger.calls]
    assert paths.index("receipt/draft") < paths.index("release")


def test_a_crash_after_the_new_pull_request_leads_to_no_second_one(world):
    """The machine dies as revision 2 reaches GitHub, and somebody else gets the ticket."""
    keeper, _, _ = world.reviewed()
    world.ledger.revise()
    world.pass_time(keeper, 100)
    world.approve()
    world.start_working(keeper, SECOND)
    world.github.set(crash_after_create=True)
    assert world.publish(SECOND, world.build(SECOND)).returncode == -signal.SIGKILL
    world.github.set(crash_after_create=False)
    world.crash()
    world.ledger.claims.clear()

    second = world.sibling("keeper-home-b", "mac-2")
    rival = second.keeper()
    second.pass_time(rival, 300)
    assert world.launches == [FIRST, SECOND]
    [refused] = second.events("start-refused")
    assert refused["detail"] == {"reason": "pull-request-exists",
                                 "pull_request": world.github.prs[1]["url"]}
    assert world.ledger.claims == {}


def test_the_same_revision_is_not_built_again_in_this_home(world):
    """It was closed without a result. Offering it again must not start it again."""
    world.approve()
    keeper = world.keeper()
    world.start_working(keeper, FIRST)
    world.close(FIRST)
    world.pass_time(keeper, 300)
    assert world.states(keeper) == {FIRST: "failed"} and world.ledger.claims == {}
    assert world.launches == [FIRST]


def test_a_pull_request_from_before_revisions_had_branches_still_counts(world):
    """An older keeper used one branch for them all, so it can be a build of this very one."""
    world.approve()
    url = world.github.open("keeper/one", "e" * 40, "Build one")
    keeper = world.keeper()
    world.pass_time(keeper, 200)
    [refused] = world.events("start-refused")
    assert refused["detail"] == {"reason": "pull-request-exists", "pull_request": url}
    world.github.change(1, state="CLOSED")
    keeper.tick()
    assert world.launches == [FIRST]


def test_an_older_run_on_record_does_not_hide_a_revision(world):
    """State from before runs noted their revision cannot say that this one was built."""
    world.approve()
    keeper = world.keeper()
    world.start_working(keeper, FIRST)
    keeper.stop(FIRST)
    path = world.home / "keeper.json"
    state = json.loads(path.read_text())
    row = state["runs"].pop(FIRST)
    del row["request"], row["newer"]
    state["runs"]["one"] = {**row, "workstream": "one"}
    path.write_text(json.dumps(state))
    world.ledger.revise()
    world.approve()
    world.keeper().tick()
    assert world.launches == [FIRST, SECOND]


def test_no_revision_starts_beside_a_run_that_could_not_be_stopped(tmp_path):
    """Its claim can be gone, as after break-glass, while its processes go on here."""
    world = World(tmp_path, worker="mac-1")
    make_remote(world.repo, tmp_path / "remote.git")
    ledger = Tickets()
    ledger.approve(world)
    source = keeper_synedrion.SynedrionSource(
        ledger.call, engineer="ada", model="model-a", repos={"shop": world.repo},
        handover_order=ORDER)
    keeper = world.keeper(source=source)
    world.start_working(keeper, FIRST)
    world.driver.faults.add(("stop", FIRST))
    ledger.claims.clear()
    ledger.revise()
    world.handover_source("one").rename(tmp_path / "earlier")
    ledger.approve(world)
    keeper.tick()
    assert world.driver.started_names() == [FIRST]
    world.driver.faults.clear()
    keeper.tick()
    assert world.driver.started_names() == [FIRST, SECOND]


def test_an_answer_without_a_revision_is_an_outage(tmp_path):
    world = World(tmp_path)
    make_remote(world.repo, tmp_path / "remote.git")
    ledger = Tickets()
    ledger.approve(world)
    del ledger.offers[0]["prepared_receipt"]["revision"]
    source = keeper_synedrion.SynedrionSource(
        ledger.call, engineer="ada", model="model-a", repos={"shop": world.repo},
        handover_order=())
    with pytest.raises(SourceUnavailable) as error:
        source.ready()
    assert error.value.cause == "service-unreachable"
