"""A finished build moves on by receipts, and the keeper signs only for what it knows.

It knows where its own run's work stands, so it records the draft. It does not know that
somebody independent checked it: it starts the Validator, on the same account, and a result in
the run's folder names nobody. So it never gives a validation receipt, and says who is awaited.

Real: the keeper, its Synedrion source, the run driver, the run record, ``validate_candidate``
and git. Doubles: ``gh``, the seats, the clock, and a ledger that keeps the documented receipt
rules. ``test_keeper_receipts_ledger`` runs the same path against the real ledger.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from harness import keeper_settings, keeper_synedrion
from harness.keeper import Refused, SourceUnavailable
from tests.keeper_github import RealRuns
from tests.keeper_support import ORDER, REPO_ROOT, git
from tests.test_keeper_synedrion import Service, offer

GOOD = "grep -q built app.py"
BAD = "grep -q absent app.py"


class Ledger(Service):
    """The receipt rules of the ledger's own documentation, on top of its offers and claims."""

    def __init__(self) -> None:
        super().__init__()
        self.receipts: list[dict] = []
        self.finished: list[str] = []
        self.supported = True
        # (step, when) of one call that loses its connection "before" or "after" it took effect,
        # or ends the keeper's own process there ("killed").
        self.cut: tuple[str, str] | None = None

    def answer(self, path, body):
        if path == "receipt/draft":
            receipt = {"kind": "draft", "by": body["worker"], "commit": body["commit"],
                       "link": body["link"]}
            drafts = [r for r in self.receipts if r["kind"] == "draft"]
            if drafts[-1:] != [receipt]:
                self.receipts.append(receipt)
        if path == "claim" and self.finished:
            return 409, {"ok": False, "reason": "already-done"}
        if path == "done":
            here = {r["kind"]: r["by"] for r in self.receipts if r["commit"] == body["commit"]}
            if "draft" not in here:
                return 409, {"ok": False, "reason": "no-draft"}
            if here.get("validated") in (None, body["worker"]):
                return 409, {"ok": False, "reason": "not-validated"}
        status, reply = super().answer(path, body)
        if path == "done" and status == 200:
            self.finished.append(body["commit"])
        return status, reply

    def call(self, path, body):
        """What ``keeper_synedrion.service`` gives back, without the network in between."""
        self.calls.append((path, body, None))
        step, when = self.cut or (None, None)
        if step == path:
            self.cut = None
            if when != "before":
                self.answer(path, body)
            if when == "killed":
                raise SystemExit
            raise SourceUnavailable(cause="service-unreachable")
        if path.startswith("receipt/") and not self.supported:
            raise Refused("receipts-unsupported")
        return self.answer(path, body)[1]

    def validate(self, commit, by="checker"):
        self.receipts.append({"kind": "validated", "by": by, "commit": commit})

    def drafts(self):
        return [(r["commit"], r["link"]) for r in self.receipts if r["kind"] == "draft"]


class Build(RealRuns):
    """One run of a Synedrion task, from its claim to its pull request."""

    def __init__(self, root, monkeypatch):
        super().__init__(root, monkeypatch)
        self.ledger = Ledger()

    def keeper(self, **settings):
        source = keeper_synedrion.SynedrionSource(
            self.ledger.call, engineer="ada", model="model-a", repos={"shop": self.repo},
            handover_order=ORDER)
        return super().keeper(source=source, **settings)

    def begin(self, **settings):
        offer(self, self.ledger, "one")
        keeper = self.keeper(**settings)
        self.start_working(keeper, "one")
        return keeper, self.build("one")

    def check(self, commit, command, name="one"):
        """The Validator runs one of its checks with the harness's own command."""
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "harness" / "validate_candidate.py"), name, commit,
             "--runs", str(self.home / "runs"), "--repo", str(self.home / "repos" / name),
             "--", "sh", "-c", command], capture_output=True, text=True, timeout=60)

    def deliver(self, commit, *, draft=False, checks="SUCCESS", name="one"):
        published = self.publish(name, commit)
        assert published.returncode == 0, published.stderr
        self.github.change(1, draft=draft, checks=checks)
        self.close(name)
        return self.github.prs[0]["url"]

    def held(self, keeper):
        listed = self.run(keeper, "one")
        return listed["state"], listed["reason"]


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch):
    world = Build(tmp_path, monkeypatch)
    yield world
    world.crash()


def test_the_keeper_drafts_the_confirmed_head_and_leaves_the_validation_to_somebody_else(world):
    """Catches the keeper turning its own run's result into an independent validation, and a
    build that stays stuck once somebody independent has given one."""
    keeper, commit = world.begin()
    assert world.check(commit, GOOD).returncode == 0
    url = world.deliver(commit)
    world.pass_time(keeper, 300)

    assert world.ledger.drafts() == [(commit, url)]
    assert world.ledger.bodies("receipt/validated") == []
    assert world.held(keeper) == ("undecided", "needs-independent-validation")
    [said] = world.events("undecided")
    [result] = (world.root_of("one") / "validation").glob("*/result.json")
    assert said["detail"] == {
        "reason": "needs-independent-validation", "pull_request": url, "commit": commit,
        "results": [str(result.relative_to(world.root_of("one")))]}
    waits = world.ledger.bodies("beat")[-1]
    assert waits["note"] == "needs-independent-validation" and waits["waits-on"] == "ada"
    assert waits["why"] == keeper_settings.WAITS["needs-independent-validation"]
    assert world.events("finished") == [] and world.ledger.claims, "nobody builds it again"

    world.ledger.validate(commit)
    world.pass_time(keeper, 200)
    assert world.ledger.finished == [commit]
    assert len(world.events("finished")) == 1


@pytest.mark.parametrize(("commands", "reason", "listed"), [
    ([BAD], "validation-failed", 1),
    ([GOOD, BAD], "validation-failed", 2),
    ([], "not-validated", 0),
    (["no-such-program"], "not-validated", 1),
    (["no-such-program", GOOD], "needs-independent-validation", 2),
], ids=["failed", "one-of-two-failed", "nothing-ran", "could-not-run", "ran-after-all"])
def test_the_hold_says_what_the_validator_recorded(world, commands, reason, listed):
    """Catches a failed or absent validation told apart only by opening the run's folder."""
    keeper, commit = world.begin()
    for command in commands:
        world.check(commit, command)
    world.deliver(commit)
    world.pass_time(keeper, 300)
    assert world.held(keeper) == ("undecided", reason)
    [said] = world.events("undecided")
    assert len(said["detail"]["results"]) == listed
    assert world.ledger.finished == [] and world.ledger.claims


def test_a_check_that_passed_when_it_ran_again_no_longer_counts_as_failed(world):
    keeper, commit = world.begin()
    marker = world.root / "flaky"
    flaky = f"test -e {marker}"
    assert world.check(commit, flaky).returncode == 1
    marker.write_text("")
    assert world.check(commit, flaky).returncode == 0
    world.deliver(commit)
    world.pass_time(keeper, 200)
    assert world.held(keeper) == ("undecided", "needs-independent-validation")


def test_a_result_for_an_earlier_commit_does_not_speak_for_a_later_one(world):
    """Catches a validation carried over to work that came after it, by the keeper or by a
    receipt that somebody gave for the earlier commit."""
    keeper, earlier = world.begin()
    world.check(earlier, GOOD)
    world.ledger.validate(earlier)
    clone = world.home / "repos" / "one"
    (clone / "app.py").write_text("print('built again')\n")
    git(clone, "commit", "--quiet", "--amend", "-am", git(clone, "log", "-1", "--format=%B"))
    commit = git(clone, "rev-parse", "HEAD")
    world.github.push("keeper/one", commit)
    url = world.deliver(commit)
    world.pass_time(keeper, 300)
    assert world.ledger.drafts() == [(commit, url)]
    assert world.held(keeper) == ("undecided", "validated-another-commit")
    assert world.ledger.finished == []


@pytest.mark.parametrize("damage", [
    lambda result: result.write_text("{"), lambda result: result.unlink(),
], ids=["damaged", "cut-off"])
def test_a_result_that_cannot_be_read_is_named_and_is_no_pass(world, damage):
    """Catches a check that was stopped half way hidden behind another that passed."""
    keeper, commit = world.begin()
    world.check(commit, "true")
    [result] = (world.root_of("one") / "validation").glob("*/result.json")
    world.check(commit, GOOD)
    damage(result)
    world.deliver(commit)
    world.pass_time(keeper, 200)
    assert world.held(keeper) == ("undecided", "validation-unreadable")


def test_a_head_that_moved_after_validation_is_drafted_and_finished_for_neither_commit(world):
    """Catches a receipt for a commit that is no longer what the pull request would merge."""
    keeper, commit = world.begin()
    world.check(commit, GOOD)
    world.deliver(commit)
    world.ledger.validate(commit)
    world.github.push("keeper/one", "f" * 40)
    world.pass_time(keeper, 300)
    assert world.held(keeper) == ("undecided", "pull-request-head-changed")
    assert world.ledger.drafts() == [] and world.ledger.finished == []

    world.github.push("keeper/one", commit)
    world.pass_time(keeper, 200)
    assert world.ledger.finished == [commit]


def test_a_draft_pull_request_is_drafted_in_the_ledger_too(world):
    """The next worker and whoever validates need the commit before the review is over."""
    keeper, commit = world.begin()
    url = world.deliver(commit, draft=True, checks="PENDING")
    world.pass_time(keeper, 300)
    assert world.held(keeper) == ("review", None)
    assert world.ledger.drafts() == [(commit, url)]
    assert world.ledger.bodies("done") == []


@pytest.mark.parametrize("step", ["receipt/draft", "done"])
@pytest.mark.parametrize("when", ["before", "after", "killed"])
def test_a_break_between_the_receipts_loses_none_and_repeats_none(world, step, when):
    """Catches a receipt lost with its answer, one recorded twice, and a finished build that is
    handed back. ``killed`` ends the keeper's process there, and a new one carries on."""
    keeper, commit = world.begin()
    url = world.deliver(commit)
    world.ledger.validate(commit)
    world.ledger.cut = (step, when)
    if when == "killed":
        with pytest.raises(SystemExit):
            world.pass_time(keeper, 100)
        keeper = world.keeper()
    world.pass_time(keeper, 300)
    assert world.ledger.cut is None
    assert world.ledger.drafts() == [(commit, url)]
    assert world.ledger.finished == [commit]
    assert len(world.events("finished")) == 1
    assert world.ledger.bodies("release") == [] and world.launches == ["one"]


def test_a_ledger_without_receipts_holds_the_build_and_nothing_else(world):
    """Catches an older ledger taken for an outage, which would stop every other start, and a
    build finished there on words alone."""
    world.ledger.supported = False
    keeper, commit = world.begin(slots=1)
    world.deliver(commit)
    world.pass_time(keeper, 200)
    assert world.held(keeper) == ("undecided", "receipts-unsupported")
    assert world.ledger.bodies("done") == [] == world.events("source-unreachable")
    offer(world, world.ledger, "two")
    world.pass_time(keeper, 200)
    assert world.launches == ["one", "two"]

    world.ledger.supported = True
    world.ledger.validate(commit)
    world.pass_time(keeper, 200)
    assert world.ledger.finished == [commit]


def test_a_ledger_without_receipts_leaves_a_review_alone(world):
    world.ledger.supported = False
    keeper, commit = world.begin()
    world.deliver(commit, draft=True, checks="PENDING")
    world.pass_time(keeper, 300)
    assert world.held(keeper) == ("review", None)
    assert world.events("claim-lost") == []


def test_only_a_missing_receipt_command_reads_as_an_older_ledger(tmp_path, monkeypatch):
    """The service answers 404 for a command it does not know. Any other 404 is an outage."""
    import urllib.error
    import urllib.request

    def absent(self, request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", absent)
    (tmp_path / "token").write_text(json.dumps("fixture"))
    call = keeper_synedrion.service("http://127.0.0.1:1", tmp_path / "token")
    with pytest.raises(Refused, match="receipts-unsupported"):
        call("receipt/draft", {"task": "one"})
    with pytest.raises(SourceUnavailable):
        call("done", {"task": "one"})
