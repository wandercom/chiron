"""Receipts for a ledger from what GitHub shows, by a caller that is not the builder.

Double: GitHub, as a table of its documented answers. The first tests double the ledger too.
The last one runs the real service and command; set FACTORY_TEST_SYNEDRION to a checkout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness import ci_receipts
from harness.ci_receipts import Held, Receipts, Repository
from harness.keeper_source import SourceUnavailable
from tests.test_keeper_two_machines import ledger  # noqa: F401 - the shared service fixture

ROOT = Path(__file__).resolve().parent.parent
HEAD, OTHER, MERGED = "a" * 40, "b" * 40, "c" * 40
LINK = "https://github.com/acme/shop/pull/7"
SHOP = Repository("acme/shop", ("unit", "browser"))


def run(name, conclusion="success", app="github-actions"):
    return {"name": name, "conclusion": conclusion, "app": {"slug": app}}


class GitHub:
    """One pull request with its files and its check runs, in GitHub's pages."""

    def __init__(self):
        self.pull = {"number": 7, "state": "open", "merged": False, "merge_commit_sha": OTHER,
                     "head": {"sha": HEAD}}
        self.files = [{"filename": "src/fees.py"}]
        self.runs = [run("unit"), run("browser"), run("deploy preview", "failure")]
        self.asked = []

    def __call__(self, path):
        self.asked.append(path)
        route, _, query = path.partition("?")
        if route == "repos/acme/shop/pulls/7":
            return {"changed_files": len(self.files), **self.pull}
        size, page = (int(dict(p.split("=") for p in query.split("&"))[k])
                      for k in ("per_page", "page"))
        part = slice(size * (page - 1), size * page)
        if route == "repos/acme/shop/pulls/7/files":
            return self.files[part]
        assert route == f"repos/acme/shop/commits/{HEAD}/check-runs"
        return {"total_count": len(self.runs), "check_runs": self.runs[part]}


class Ledger:
    def __init__(self):
        self.receipts = [{"kind": "draft", "commit": HEAD, "by": "mac-1", "link": LINK}]
        self.waiting = [{"task": "alpha", "repo": "shop", "worker": "mac-1", "why": "x",
                         "on": [{"kind": "outside", "name": "ada"}]}]
        self.sent = []

    def __call__(self, path, body=None):
        if path == "views/stopped":
            return {"ok": True, "waiting": self.waiting, "idle": []}
        if path == "task/show":
            return {"ok": True, "task": {"id": "alpha", "repo": "shop",
                                         "receipts": self.receipts}}
        self.sent.append((path, body))
        receipt = {"kind": path.split("/")[1], "commit": body["commit"], "by": "ci"}
        self.receipts.append(receipt)
        return {"ok": True, "receipt": receipt}


@pytest.fixture
def world():
    class World:
        github, book = GitHub(), Ledger()

        def look(self, repo=SHOP):
            return list(Receipts(self.book, {"shop": repo}, self.github).look())

    World.github, World.book = GitHub(), Ledger()
    return World()


def test_every_named_job_passing_on_the_drafted_commit_validates_it_once(world):
    [row] = world.look()
    assert row == {"task": "alpha", "commit": HEAD, "link": LINK,
                   "receipt": "validated", "by": "ci"}
    [(path, body)] = world.book.sent
    assert path == "receipt/validated"
    assert (body["task"], body["commit"], body["link"]) == ("alpha", HEAD, LINK)
    assert json.loads(body["jobs"]) == [{"name": "unit", "result": "passed"},
                                        {"name": "browser", "result": "passed"}]
    world.github.asked.clear()
    assert world.look() == []
    assert len(world.book.sent) == 1 and not world.github.asked


@pytest.mark.parametrize(("runs", "reason", "jobs"), [
    ([run("unit")], "job-not-finished", ["browser"]),
    ([run("unit"), run("browser", None)], "job-not-finished", ["browser"]),
    ([run("unit"), run("browser", "skipped")], "job-not-passed", ["browser: skipped"]),
    ([run("unit"), run("browser", "neutral")], "job-not-passed", ["browser: neutral"]),
    ([run("unit"), run("browser"), run("unit", "failure")], "job-not-passed", ["unit: failure"]),
    # Any app can post a check of the same name.
    ([run("unit"), run("browser", app="somebody-else")], "job-not-finished", ["browser"]),
])
def test_a_job_that_did_not_pass_validates_nothing(world, runs, reason, jobs):
    world.github.runs = runs
    [row] = world.look()
    assert (row["held"], row["reason"], row["jobs"]) == ("validated", reason, jobs)
    assert not world.book.sent


def test_a_failure_past_the_first_page_still_counts(world):
    world.github.runs = [run(f"other {n}") for n in range(100)] + [run("unit", "failure")]
    [row] = world.look()
    assert row["reason"] == "job-not-passed"


@pytest.mark.parametrize("row", [
    {"filename": ".github/workflows/test.yml"},
    {"filename": "old.yml", "previous_filename": ".github/workflows/test.yml"},
    {"filename": "ci/run.sh"},
])
def test_a_commit_that_changes_its_own_checks_is_left_to_somebody_else(world, row):
    world.github.files = [{"filename": f"src/{n}.py"} for n in range(100)] + [row]
    repo = Repository("acme/shop", SHOP.jobs, (".github/", "ci/"))
    [held] = world.look(repo)
    assert held["reason"] == "changes-its-own-checks"
    assert not world.book.sent


@pytest.mark.parametrize(("change", "reason"), [
    ({"head": {"sha": OTHER}}, "pull-request-head-changed"),
    ({"state": "closed"}, "pull-request-closed"),
    ({"changed_files": 3001}, "too-many-files"),
    ({"changed_files": 2}, "files-unclear"),
    ({"head": None}, "github-unclear"),
])
def test_a_pull_request_that_does_not_settle_it_validates_nothing(world, change, reason):
    world.github.pull.update(change)
    [row] = world.look()
    assert row["reason"] == reason
    assert not world.book.sent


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


def test_a_merge_is_recorded_only_where_a_task_waits_for_it(world):
    world.book.waiting = [{"task": "beta", "repo": "shop", "why": "needs-merged",
                           "on": [{"kind": "task", "name": "alpha"}]}]
    [row] = world.look()
    assert (row["held"], row["reason"]) == ("merged", "not-merged")
    world.github.pull.update(merged=True, state="closed", merge_commit_sha=MERGED)
    [row] = world.look()
    assert row["receipt"] == "merged"
    assert world.book.sent == [("receipt/merged", {
        "task": "alpha", "commit": HEAD, "link": LINK, "merge-commit": MERGED})]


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
    world.github.runs = []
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
    {"jobs": []}, {"jobs": "unit"}, {"jobs": [""]}, {"github": None}, {"protected": "ci/"}])
def test_settings_that_would_check_nothing_are_refused(tmp_path, change):
    path = tmp_path / "ci.json"
    path.write_text(json.dumps({
        "url": "http://127.0.0.1:1", "token_file": "token",
        "repos": {"shop": {"github": "acme/shop", "jobs": ["unit"], **change}}}))
    with pytest.raises(ValueError, match="incomplete"):
        ci_receipts.load(path)


def test_from_a_drafted_build_to_the_task_that_waited_for_its_merge(
        ledger, tmp_path, monkeypatch):  # noqa: F811
    """The real ledger refuses to finish, takes this caller's word, and then offers beta."""
    synedrion, settings, _ = ledger

    class World:
        repo = tmp_path

    settings(World, "mac-2")  # A token of its own, which the builder never held.
    shared = json.loads((tmp_path / "settings-mac-2/synedrion.json").read_text())
    mine = tmp_path / "ci.json"
    mine.write_text(json.dumps({
        "url": shared["url"], "token_file": shared["token_file"],
        "repos": {"shop": {"github": "acme/shop", "jobs": ["unit", "browser"]}}}))
    synedrion("task", "add", "beta", "--repo", "shop", "--title", "Totals", "--paths", "src",
              "--contribution", "c", "--item", "1", "--after", "alpha")
    builder = ("alpha", "--worker", "mac-1")
    assert synedrion("claim", *builder, "--engineer", "ada")["ok"]
    assert synedrion("receipt", "draft", *builder, "--commit", HEAD, "--link", LINK)["ok"]
    assert synedrion("beat", *builder, "--waits-on", "ada", "--why", "validation")["ok"]
    assert synedrion("done", *builder, "--commit", HEAD)["reason"] == "not-validated"

    state = tmp_path / "github.json"
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "gh").write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"print(json.dumps(json.load(open({str(state)!r}))[sys.argv[2].split('?')[0]]))\n")
    (binary / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{binary}{os.pathsep}{os.environ['PATH']}")

    def shows(**pull):
        github = GitHub()
        github.pull.update(pull)
        base = "repos/acme/shop"
        state.write_text(json.dumps({
            f"{base}/pulls/7": {**github.pull, "changed_files": 1},
            f"{base}/pulls/7/files": github.files,
            f"{base}/commits/{HEAD}/check-runs": {"check_runs": github.runs}}))

    def factory():
        done = subprocess.run(
            [sys.executable, "-m", "factory_runtime.cli", "receipts", "--synedrion", str(mine),
             "--once"], cwd=ROOT, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return [json.loads(line) for line in done.stdout.splitlines()]

    shows()
    [row] = factory()
    assert (row["receipt"], row["by"]) == ("validated", "mac-2")
    finished = synedrion("done", *builder, "--commit", HEAD)
    assert finished["ok"], finished
    assert [offer["task"]["id"] for offer in synedrion("view", "offers")["offers"]] == []

    assert [row["reason"] for row in factory()] == ["not-merged"]
    shows(merged=True, state="closed", merge_commit_sha=MERGED)
    assert [row["receipt"] for row in factory()] == ["merged"]
    assert [offer["task"]["id"] for offer in synedrion("view", "offers")["offers"]] == ["beta"]
