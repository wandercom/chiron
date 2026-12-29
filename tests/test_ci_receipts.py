"""Receipts for a ledger from what GitHub shows, by a caller that is not the builder.

Double: GitHub, as a table of its documented answers. The first tests double the ledger too.
The last one runs the real service and command; set FACTORY_TEST_SYNEDRION to a checkout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from harness import ci_receipts
from harness.ci_receipts import Held, Receipts, Repository
from harness.keeper_source import SourceUnavailable
from tests.test_keeper_two_machines import ledger  # noqa: F401 - the shared service fixture

ROOT = Path(__file__).resolve().parent.parent
HEAD, OTHER, MERGED, BASE = "a" * 40, "b" * 40, "c" * 40, "d" * 40
LINK = "https://github.com/acme/shop/pull/7"
CI = ".github/workflows/ci.yml"
WEB = ".github/workflows/web.yml"
SHOP = Repository("acme/shop", "main", {CI: ("unit",), WEB: ("browser",)})
SETTINGS = {"github": "acme/shop", "branch": "main", "jobs": {CI: ["unit"], WEB: ["browser"]}}
REPOS = "repos/acme/shop"


def job(name, conclusion="success"):
    return {"name": name, "conclusion": conclusion}


class GitHub:
    """One pull request, the files its commit changes and its workflow runs, in pages."""

    def __init__(self):
        self.pull = {"number": 7, "state": "open", "merged": False, "merge_commit_sha": OTHER,
                     "head": {"sha": HEAD}, "base": {"sha": BASE, "ref": "main"}}
        self.files = [{"filename": "src/fees.py"}]
        self.runs = {}
        self.jobs = {}
        self.asked = []
        self.ran(1, CI, job("unit"), job("lint", "failure"))
        self.ran(2, WEB, job("browser"))

    def ran(self, number, path, *jobs, pulls=(7,)):
        self.runs[number] = {"id": number, "path": path,
                             "pull_requests": [{"number": pull} for pull in pulls]}
        self.jobs[number] = list(jobs)

    def answers(self):
        """Every route this change can be asked for, without its pages."""
        runs = f"{REPOS}/actions/runs"
        return {
            f"{REPOS}/pulls/7": self.pull,
            f"{REPOS}/compare/{BASE}...{HEAD}": {"files": self.files},
            runs: {"workflow_runs": list(self.runs.values())},
            **{f"{runs}/{number}/jobs": {"jobs": rows} for number, rows in self.jobs.items()}}

    def __call__(self, path):
        self.asked.append(path)
        route, _, query = path.partition("?")
        answer = self.answers()[route]
        if not query:
            return answer
        asked = dict(part.split("=") for part in query.split("&"))
        if route.endswith("/runs"):
            assert (asked["head_sha"], asked["event"]) == (HEAD, "pull_request")
        [(key, rows)] = answer.items()
        size, page = int(asked["per_page"]), int(asked["page"])
        return {key: rows[size * (page - 1):size * page]}


class Ledger:
    def __init__(self):
        self.receipts = [{"kind": "draft", "commit": HEAD, "by": "mac-1", "link": LINK}]
        self.waiting = [{"task": "alpha", "repo": "shop", "worker": "mac-1", "why": "x",
                         "on": [{"kind": "outside", "name": "ada"}]}]
        self.sent = []
        self.decisions = []
        self.evidence = None

    def __call__(self, path, body=None):
        if path == "views/stopped":
            return {"ok": True, "waiting": self.waiting, "idle": []}
        if path == "task/show":
            return {"ok": True, "task": {"id": "alpha", "repo": "shop", "evidence": self.evidence,
                                         "receipts": self.receipts, "decisions": self.decisions}}
        self.sent.append((path, body))
        receipt = {"kind": path.split("/")[1], "commit": body["commit"], "by": "ci",
                   "decisions": {row["decision"]: row["revision"] for row in self.decisions}}
        self.receipts.append(receipt)
        return {"ok": True, "receipt": receipt}


@pytest.fixture
def world():
    class World:
        github, book = GitHub(), Ledger()

        def __init__(self):
            self.program = Receipts(self.book, {"shop": SHOP}, self.asks)

        def asks(self, path):
            return self.github(path)

        def look(self, repo=SHOP):
            self.program.repos = {"shop": repo}
            return list(self.program.look())

    return World()


def test_every_named_job_passing_on_the_drafted_commit_validates_it_once(world):
    [row] = world.look()
    assert row == {"task": "alpha", "commit": HEAD, "link": LINK,
                   "receipt": "validated", "by": "ci"}
    [(path, body)] = world.book.sent
    assert path == "receipt/validated"
    assert (body["task"], body["commit"], body["link"]) == ("alpha", HEAD, LINK)
    assert json.loads(body["jobs"]) == [{"name": "ci.yml: unit", "result": "passed"},
                                        {"name": "web.yml: browser", "result": "passed"}]
    world.github.asked.clear()
    assert world.look() == []
    assert len(world.book.sent) == 1 and not world.github.asked


def test_a_receipt_the_ledger_no_longer_counts_is_given_again(world):
    """After an answered question is asked again, and next to a giver who may take the task."""
    world.book.receipts.append({"kind": "validated", "commit": HEAD, "by": "somebody"})
    assert [row["by"] for row in world.look()] == ["ci"]
    world.book.decisions = [{"decision": "round", "revision": 1, "start": False}]
    assert world.look() == []
    world.book.decisions[0]["start"] = True
    assert [row["by"] for row in world.look()] == ["ci"]
    assert world.look() == []
    assert len(world.book.sent) == 2


@pytest.mark.parametrize(("jobs", "reason", "named"), [
    ([], "job-not-finished", ["web.yml: browser"]),
    ([job("browser", None)], "job-not-finished", ["web.yml: browser"]),
    ([job("browser"), job("browser", None)], "job-not-finished", ["web.yml: browser"]),
    ([job("browser", "skipped")], "job-not-passed", ["web.yml: browser: skipped"]),
    ([job("browser", "neutral")], "job-not-passed", ["web.yml: browser: neutral"]),
    ([job("browser"), job("browser", "failure")], "job-not-passed", ["web.yml: browser: failure"]),
    ([job(f"other {n}") for n in range(100)] + [job("browser", "failure")],
     "job-not-passed", ["web.yml: browser: failure"]),
])
def test_a_job_that_did_not_pass_validates_nothing(world, jobs, reason, named):
    world.github.ran(2, WEB, *jobs)
    [row] = world.look()
    assert (row["held"], row["reason"], row["jobs"]) == ("validated", reason, named)
    assert not world.book.sent


def test_a_job_of_that_name_somewhere_else_does_not_count(world):
    """Another workflow, or the same commit in a pull request whose base has other workflows."""
    world.github.ran(2, ".github/workflows/preview.yml", job("browser"))
    [row] = world.look()
    assert (row["reason"], row["jobs"]) == ("job-not-finished", ["web.yml: browser"])
    world.github.ran(3, WEB, job("browser"), pulls=(8,))
    [row] = world.look()
    assert row["reason"] == "job-not-finished"
    world.github.ran(3, WEB, job("browser"), pulls=(8, 7))
    [row] = world.look()
    assert row["receipt"] == "validated"


def test_the_newest_run_of_a_workflow_decides(world):
    world.github.ran(3, WEB, job("browser", "failure"))
    [row] = world.look()
    assert row["reason"] == "job-not-passed"
    world.github.ran(4, WEB, job("browser"), pulls=())  # GitHub names no closed or outside one.
    [row] = world.look()
    assert row["receipt"] == "validated"


@pytest.mark.parametrize("row", [
    {"filename": ".github/workflows/test.yml"},
    {"filename": "old.yml", "previous_filename": ".github/workflows/test.yml"},
    {"filename": "ci/run.sh"},
])
def test_a_commit_that_changes_its_own_checks_is_left_to_somebody_else(world, row):
    world.github.files = [{"filename": f"src/{n}.py"} for n in range(100)] + [row]
    [held] = world.look(replace(SHOP, protected=(".github/", "ci/")))
    assert held["reason"] == "changes-its-own-checks"
    assert not world.book.sent


@pytest.mark.parametrize(("change", "reason"), [
    ({"head": {"sha": OTHER}}, "pull-request-head-changed"),
    ({"base": {"sha": BASE, "ref": "feature"}}, "another-target-branch"),
    ({"state": "closed"}, "pull-request-closed"),
    ({"head": None}, "github-unclear"),
])
def test_a_pull_request_that_does_not_settle_it_validates_nothing(world, change, reason):
    world.github.pull.update(change)
    [row] = world.look()
    assert row["reason"] == reason
    assert not world.book.sent


def test_a_change_too_big_for_github_to_list_is_left_to_somebody_else(world):
    world.github.files = [{"filename": f"src/{n}.py"} for n in range(300)]
    [row] = world.look()
    assert row["reason"] == "too-many-files"


@pytest.mark.parametrize("link", [
    None, "https://github.com/acme/other/pull/7", LINK + "/files",
    "https://github.com.evil.example/acme/shop/pull/7",
])
def test_a_link_to_anything_but_this_repository_is_not_followed(world, link):
    world.book.receipts[0]["link"] = link
    [row] = world.look()
    assert row["reason"] == "not-this-repository"
    assert not world.github.asked


def test_only_the_newest_draft_counts(world):
    world.book.receipts = [
        {"kind": "draft", "commit": OTHER, "by": "mac-1", "link": LINK},
        {"kind": "validated", "commit": HEAD, "by": "ci"},
        {"kind": "draft", "commit": HEAD, "by": "mac-1", "link": LINK}]
    [row] = world.look()
    assert (row["receipt"], row["commit"]) == ("validated", HEAD)


@pytest.mark.parametrize("why", ["needs-merged", "needs-released"])
def test_a_merge_is_recorded_only_where_a_task_waits_for_it(world, why):
    world.book.waiting = [{"task": "beta", "repo": "shop", "why": why,
                           "on": [{"kind": "task", "name": "alpha"}]}]
    assert world.look() == []  # Alpha isn't finished, so its merge can't be recorded yet.
    world.book.evidence = HEAD
    [row] = world.look()
    assert (row["held"], row["reason"]) == ("merged", "not-merged")
    world.github.pull.update(merged=True, state="closed", merge_commit_sha=MERGED)
    side = dict(world.github.pull, base={"sha": BASE, "ref": "feature"})
    world.github.pull, landed = side, world.github.pull
    [row] = world.look()
    assert row["reason"] == "another-target-branch"
    world.github.pull = landed
    [row] = world.look()
    assert row["receipt"] == "merged"
    assert world.book.sent == [("receipt/merged", {
        "task": "alpha", "commit": HEAD, "link": LINK, "merge-commit": MERGED})]
    assert world.look() == []


def test_without_jobs_it_validates_nothing_and_still_records_the_merge(world):
    """Somebody else validated this build, so only its merge is left to record."""
    only_merges = replace(SHOP, jobs={})
    assert world.look(only_merges) == []
    assert world.github.asked == world.book.sent == []
    world.book.receipts.append({"kind": "validated", "commit": HEAD, "by": "validator"})
    world.book.evidence = HEAD
    world.book.waiting = [{"task": "beta", "repo": "shop", "why": "needs-merged",
                           "on": [{"kind": "task", "name": "alpha"}]}]
    world.github.pull.update(merged=True, state="closed", merge_commit_sha=MERGED)
    assert [row["receipt"] for row in world.look(only_merges)] == ["merged"]


def test_what_the_ledger_refuses_is_said_and_the_rest_goes_on(world):
    real = world.book

    def refusing(path, body=None):
        if path == "views/stopped":
            return {"ok": True, "idle": [], "waiting": [
                dict(real.waiting[0], task=name) for name in ("alpha", "beta")]}
        if path == "receipt/validated" and body["task"] == "alpha":
            return {"ok": False, "reason": "validator-is-builder"}
        return real(path, body)

    rows = list(Receipts(refusing, {"shop": SHOP}, world.github).look())
    assert [(r["task"], r.get("reason")) for r in rows] == [
        ("alpha", "validator-is-builder"), ("beta", None)]


def test_a_standing_reason_is_said_once(world, capsys, monkeypatch):
    world.github.runs = {}
    receipts = Receipts(world.book, {"shop": SHOP}, world.github)
    looks = iter([False, False, True])
    monkeypatch.setattr(ci_receipts.threading, "Event", lambda: type("E", (), {
        "set": lambda self: None, "wait": lambda self, _: next(looks)})())
    ci_receipts.watch(receipts, every=1, once=False)
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_silence_on_either_side_is_named_and_not_guessed(world, capsys):
    def silent(*_):
        raise SourceUnavailable(cause="service-unreachable")

    assert ci_receipts.watch(Receipts(silent, {}, world.github), every=1, once=True) == 75
    assert json.loads(capsys.readouterr().out)["reason"] == "service-unreachable"

    def unreachable(_):
        raise Held("github-unreachable")

    [row] = Receipts(world.book, {"shop": SHOP}, unreachable).look()
    assert row["reason"] == "github-unreachable"


@pytest.mark.parametrize("change", [
    {"jobs": {}}, {"jobs": {CI: []}}, {"jobs": {CI: "unit"}}, {"jobs": {CI: [""]}},
    {"jobs": {CI: ["unit", "unit"]}}, {"jobs": {"CI": ["unit"]}}, {"jobs": ["unit"]},
    {"github": None}, {"branch": ""}, {"protected": "ci/"}])
def test_settings_that_would_check_nothing_are_refused(tmp_path, change):
    path = tmp_path / "ci.json"
    path.write_text(json.dumps({
        "url": "http://127.0.0.1:1", "token_file": "token",
        "repos": {"shop": {**SETTINGS, **change}}}))
    with pytest.raises(ValueError, match="incomplete"):
        ci_receipts.load(path)


def test_only_an_explicit_null_leaves_the_validating_to_somebody_else(tmp_path):
    path = tmp_path / "ci.json"
    row = {**SETTINGS, "jobs": None}
    settings = {"url": "http://127.0.0.1:1", "token_file": "token", "repos": {"shop": row}}
    path.write_text(json.dumps(settings))
    assert ci_receipts.load(path).repos["shop"].jobs == {}
    del row["jobs"]
    path.write_text(json.dumps(settings))
    with pytest.raises(ValueError, match="incomplete"):
        ci_receipts.load(path)


@pytest.mark.parametrize("every", ["0", "-1", "nan", "inf", "1e9"])
def test_a_wait_that_is_no_wait_is_refused(tmp_path, every):
    with pytest.raises(SystemExit) as refused:
        ci_receipts.main(["--synedrion", str(tmp_path / "none"), "--every", every])
    assert refused.value.code == 2


@pytest.fixture
def program(ledger, tmp_path, monkeypatch):  # noqa: F811
    """The real command and service. Alpha is drafted by mac-1, and beta waits for its merge."""
    synedrion, settings, _ = ledger

    class World:
        repo = tmp_path

    settings(World, "mac-2")  # A token of its own, which the builder never held.
    shared = json.loads((tmp_path / "settings-mac-2/synedrion.json").read_text())
    mine, state, binary = tmp_path / "ci.json", tmp_path / "github.json", tmp_path / "bin"
    binary.mkdir()
    (binary / "gh").write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"print(json.dumps(json.load(open({str(state)!r}))[sys.argv[2].split('?')[0]]))\n")
    (binary / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{binary}{os.pathsep}{os.environ['PATH']}")
    assert synedrion("task", "add", "beta", "--repo", "shop", "--title", "Totals", "--paths",
                     "src", "--contribution", "c", "--item", "1", "--after", "alpha")["ok"]

    class Program:
        jobs = SETTINGS["jobs"]

        def drafted_by(self, worker):
            builder = ("alpha", "--worker", worker)
            assert synedrion("claim", *builder, "--engineer", "ada")["ok"]
            assert synedrion("receipt", "draft", *builder, "--commit", HEAD, "--link", LINK)["ok"]
            assert synedrion("beat", *builder, "--waits-on", "ada", "--why", "validation")["ok"]
            assert synedrion("done", *builder, "--commit", HEAD)["reason"] == "not-validated"
            return builder

        def shows(self, **pull):
            github = GitHub()
            github.pull.update(pull)
            state.write_text(json.dumps(github.answers()))

        def __call__(self):
            mine.write_text(json.dumps({
                "url": shared["url"], "token_file": shared["token_file"],
                "repos": {"shop": {**SETTINGS, "jobs": self.jobs}}}))
            done = subprocess.run(
                [sys.executable, "-m", "factory_runtime.cli", "receipts", "--synedrion",
                 str(mine), "--once"], cwd=ROOT, capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, done.stderr
            return [json.loads(line) for line in done.stdout.splitlines()]

        def offered(self):
            return [offer["task"]["id"] for offer in synedrion("view", "offers")["offers"]]

    factory = Program()
    factory.shows()
    return synedrion, factory


def test_from_a_drafted_build_to_the_task_that_waited_for_its_merge(program):
    """The real ledger refuses to finish, takes this caller's word, and then offers beta."""
    synedrion, factory = program
    builder = factory.drafted_by("mac-1")
    [row] = factory()
    assert (row["receipt"], row["by"]) == ("validated", "mac-2")

    # What was asked again has to be checked again, for whoever takes the task over.
    ask = ("decision", "add", "round", "--person", "ada", "--holds", "alpha",
           "--question", "Round the fee?")
    assert synedrion(*ask)["ok"]
    assert factory() == []
    assert synedrion("release", *builder)["ok"]
    assert synedrion("decision", "answer", "round", "--person", "ada", "--revision", "1",
                     "--answer", "yes", "--start", "yes")["ok"]
    builder = factory.drafted_by("mac-3")
    assert [row["receipt"] for row in factory()] == ["validated"]
    finished = synedrion("done", *builder, "--commit", HEAD)
    assert finished["ok"], finished
    assert factory.offered() == []

    assert [row["reason"] for row in factory()] == ["not-merged"]
    factory.shows(merged=True, state="closed", merge_commit_sha=MERGED)
    assert [row["receipt"] for row in factory()] == ["merged"]
    assert factory.offered() == ["beta"]


def test_beside_a_validator_with_its_own_name_it_only_records_the_merge(program):
    synedrion, factory = program
    factory.jobs = None
    builder = factory.drafted_by("mac-1")
    assert factory() == []
    assert synedrion("done", *builder, "--commit", HEAD)["reason"] == "not-validated"
    given = synedrion("receipt", "validated", "alpha", "--by", "validator",
                      "--commit", HEAD, "--link", LINK, "--jobs",
                      json.dumps([{"name": "validator", "result": "passed"}]))
    assert given["ok"], given
    assert synedrion("done", *builder, "--commit", HEAD)["ok"]
    factory.shows(merged=True, state="closed", merge_commit_sha=MERGED)
    [row] = factory()
    assert (row["receipt"], row["by"]) == ("merged", "mac-2")
    assert factory.offered() == ["beta"]
