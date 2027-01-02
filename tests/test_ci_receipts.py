"""Receipts for a ledger from what GitHub shows, by a caller that is not the builder.

Double: GitHub, as a table of its documented answers. The first tests double the ledger too.
The last ones run the real service and command; set FACTORY_TEST_SYNEDRION to a checkout. They
run on the builder's own account, so there the checks of the account are a double. The real ones,
between two accounts, are in ``test_ci_receipts_accounts``.
"""

from __future__ import annotations

import http.client
import json
import os
import pwd
import signal
import socket
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from harness import ci_receipts
from harness.ci_receipts import PROTECTED, TESTS, Held, Receipts, Repository
from harness.commit_validator_separation import NotSeparate
from harness.keeper_source import SourceUnavailable
from tests.test_keeper_two_machines import ledger  # noqa: F401 - the shared service fixture

ROOT = Path(__file__).resolve().parent.parent
HEAD, OTHER, MERGED, BASE = "a" * 40, "b" * 40, "c" * 40, "d" * 40
LINK = "https://github.com/acme/shop/pull/7"
CI = ".github/workflows/ci.yml"
WEB = ".github/workflows/web.yml"
STEP = "Run the tests"
SHOP = Repository("acme/shop", "main", {CI: {"unit": (STEP,)}, WEB: {"browser": (STEP,)}})
SETTINGS = {"github": "acme/shop", "branch": "main",
            "jobs": {CI: {"unit": [STEP]}, WEB: {"browser": [STEP]}}}
REPOS = "repos/acme/shop"
BRANCH = "keeper/alpha"
ME = pwd.getpwuid(os.geteuid()).pw_name


def job(name, conclusion="success", *steps):
    """A job as GitHub lists it. Without ``steps`` its test step ended as the job did."""
    steps = steps or (("Set up job", "success"), (STEP, conclusion))
    return {"name": name, "conclusion": conclusion,
            "steps": [{"name": step, "conclusion": ended} for step, ended in steps]}


class GitHub:
    """One pull request, the files its commit changes and its workflow runs, in pages."""

    def __init__(self):
        self.pull = {"number": 7, "state": "open", "merged": False, "merge_commit_sha": OTHER,
                     "head": {"sha": HEAD, "ref": BRANCH}, "base": {"sha": BASE, "ref": "main"}}
        self.files = [{"filename": "src/fees.py", "status": "modified"}]
        self.others, self.events = [], [{"event": "head_ref_force_pushed"}]
        self.runs = {}
        self.jobs = {}
        self.asked = []
        self.ran(1, CI, job("unit"), job("lint", "failure"))
        self.ran(2, WEB, job("browser"))

    def ran(self, number, path, *jobs, pulls=(7,), branch=BRANCH, fork="acme/shop"):
        self.runs[number] = {"id": number, "path": path, "head_branch": branch,
                             "head_repository": {"full_name": fork},
                             "pull_requests": [{"number": pull} for pull in pulls]}
        self.jobs[number] = [
            {"run_id": number, "run_attempt": 1,
             "html_url": f"https://github.com/acme/shop/actions/runs/{number}/job/{number}{at}",
             **row} for at, row in enumerate(jobs)]

    def answers(self):
        """Every route this change can be asked for, without its pages."""
        runs = f"{REPOS}/actions/runs"
        return {
            f"{REPOS}/pulls/7": self.pull,
            f"{REPOS}/pulls": [self.pull, *self.others],
            f"{REPOS}/issues/7/events": self.events,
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
        if route.endswith("/pulls"):
            assert (asked["state"], asked["head"]) == ("all", "acme%3Akeeper/alpha")
        if isinstance(answer, list):
            return answer[:int(asked["per_page"])]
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
            self.program = Receipts(self.book, {"shop": SHOP}, self.asks, self.separate)
            self.builders, self.refusal = [], None

        def separate(self, builder):
            self.builders.append(builder)
            if self.refusal:
                raise self.refusal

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
    runs = "https://github.com/acme/shop/actions/runs"
    assert json.loads(body["jobs"]) == [
        {"name": f"ci.yml: unit [{STEP}] run 1 attempt 1 {runs}/1/job/10", "result": "passed"},
        {"name": f"web.yml: browser [{STEP}] run 2 attempt 1 {runs}/2/job/20",
         "result": "passed"}]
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


@pytest.mark.parametrize(("steps", "named"), [
    ([(STEP, "skipped")], ["web.yml: browser: Run the tests: skipped"]),
    ([("Build", "success")], ["web.yml: browser: Run the tests: not there"]),
    ([(STEP, "success"), (STEP, "skipped")], ["web.yml: browser: Run the tests: skipped"]),
    ([(STEP, "failure")], ["web.yml: browser: Run the tests: failure"]),
    ([(STEP, "cancelled")], ["web.yml: browser: Run the tests: cancelled"]),
    ([(STEP, None)], ["web.yml: browser: Run the tests: None"]),
    ([(STEP.lower(), "success")], ["web.yml: browser: Run the tests: not there"]),
])
def test_a_green_job_whose_test_step_did_not_pass_validates_nothing(world, steps, named):
    """A step can be skipped by its condition, or go on after an error, and the job is green."""
    world.github.ran(2, WEB, job("browser", "success", *steps))
    [row] = world.look()
    assert (row["held"], row["reason"], row["steps"]) == ("validated", "step-not-passed", named)
    assert not world.book.sent


@pytest.mark.parametrize("unclear", [
    {"steps": None}, {"run_attempt": None}, {"html_url": None}, {"run_id": "2"}])
def test_a_job_that_github_does_not_describe_validates_nothing(world, unclear):
    world.github.ran(2, WEB, {**job("browser"), **unclear})
    [row] = world.look()
    assert (row["held"], row["reason"]) == ("validated", "github-unclear")
    assert not world.book.sent


def test_a_later_attempt_is_the_one_that_the_receipt_names(world):
    world.github.ran(2, WEB, {**job("browser"), "run_attempt": 3})
    [row] = world.look()
    assert row["receipt"] == "validated"
    [(_, body)] = world.book.sent
    assert " run 2 attempt 3 https://" in json.loads(body["jobs"])[1]["name"]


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
    assert row["reason"] == "job-not-passed", "it is open, so GitHub would have named that run"
    world.github.pull.update(state="closed", merged=True)
    [row] = world.look()
    assert row["receipt"] == "validated"


@pytest.mark.parametrize("where", [{"branch": "elsewhere"}, {"fork": "eve/shop"}])
def test_a_run_of_the_same_commit_on_another_branch_does_not_count(world, where):
    world.github.pull.update(state="closed", merged=True)
    world.github.ran(3, WEB, job("browser"), pulls=(), **where)
    assert [row["receipt"] for row in world.look()] == ["validated"], "run 2 is still the newest"
    del world.github.runs[2]
    world.book.receipts.pop()
    [row] = world.look()
    assert row["reason"] == "job-not-finished"


@pytest.mark.parametrize(("others", "events", "reason"), [
    ([{"base": {"ref": "easy"}}], [], "was-for-another-branch"),
    ([], ["base_ref_changed"], "was-for-another-branch"),
    ([], ["automatic_base_change_succeeded"], "was-for-another-branch"),
    ([], ["labeled"] * 100, "too-much-history"),
    ([{"base": {"ref": "main"}}], ["labeled"], None),
])
def test_a_build_that_was_offered_to_another_branch_is_left_to_somebody_else(
        world, others, events, reason):
    """There other workflows could pass for it, under the names that count here."""
    world.github.others, world.github.events = others, [{"event": name} for name in events]
    [row] = world.look()
    assert row.get("reason") == reason
    assert bool(world.book.sent) == (reason is None)


def test_who_built_it_is_looked_at_right_before_each_validation(world):
    world.refusal = NotSeparate("same-account", "ada builds, and this is ada's account")
    [row] = world.look()
    assert (row["held"], row["reason"]) == ("validated", "same-account")
    assert "ada's account" in row["detail"] and not world.book.sent
    world.refusal = None
    [row] = world.look()
    assert row["receipt"] == "validated" and world.builders == ["mac-1", "mac-1"]


def test_without_a_look_at_the_account_nothing_is_validated(world):
    [row] = Receipts(world.book, {"shop": SHOP}, world.github).look()
    assert row["reason"] == "cannot-check" and not world.book.sent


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


def changed(name, status="modified", **more):
    return {"filename": name, "status": status, **more}


@pytest.mark.parametrize("row", [
    changed("tests/test_fees.py"), changed("tests/test_fees.py", "removed"),
    changed("web/src/fees.test.ts"), changed("internal/fees_test.go"),
    changed("src/test/java/FeesTest.java"), changed("web/__tests__/fees.tsx"),
    changed("tests/data/fees.json"), changed("Tests/Test_Fees.py"),
    changed("tests/test_new.py", "renamed", previous_filename="tests/test_fees.py"),
    changed("src/plain.py", "renamed", previous_filename="tests/test_fees.py"),
    changed("tests/test_new.py", "some-later-status"),
    changed("tests"),  # As a link, or as another repository.
    # New, but the tests that were there may load or read it.
    changed("tests/helpers.py", "added"), changed("tests/unit/__init__.py", "added"),
    changed("internal/testdata/fees.json", "added"),
])
def test_a_commit_that_touches_an_older_test_is_left_to_somebody_else(world, row):
    world.github.files.append(row)
    [held] = world.look()
    assert (held["reason"], held["files"]) == ("changes-existing-tests", [row["filename"]])
    assert not world.book.sent


@pytest.mark.parametrize("name", [
    "conftest.py", "tests/conftest.py", "tests/unit/conftest.py", "pyproject.toml", "pytest.ini",
    "src/_pytest/main.py", "Makefile", "web/package.json", "web/vitest.config.ts",
    "web/src/__mocks__/fees.ts", ".Cargo/config.toml", "MAKEFILE",
])
@pytest.mark.parametrize("status", ["added", "modified", "removed"])
def test_a_commit_that_decides_how_it_is_tested_is_left_to_somebody_else(world, name, status):
    world.github.files.append(changed(name, status))
    [held] = world.look()
    assert (held["reason"], held["files"]) == ("changes-its-own-checks", [name])


def test_a_new_test_and_ordinary_changes_are_fine(world):
    world.github.files += [
        changed(name, "added") for name in (
            "tests/test_total.py", "tests/unit/test_total.py", "web/src/total.test.ts",
            "internal/total_test.go", "src/latest.py", "docs/testing.md")]
    world.github.files += [changed("src/contest.py"), changed("docs/tests.md", "removed")]
    [row] = world.look()
    assert row["receipt"] == "validated"


def test_settings_add_to_what_is_held_and_take_nothing_away(world, tmp_path):
    path = tmp_path / "ci.json"
    path.write_text(json.dumps({
        **LEDGER, "repos": {"shop": {**SETTINGS, "protected": ["ci/", "gates-*.json"],
                                     "tests": ["checks/*.sh", "proofs/"]}}}))
    repo = ci_receipts.load(path).repos["shop"]
    assert set(PROTECTED) < set(repo.protected) and set(TESTS) < set(repo.tests)
    usual = world.github.files
    for name, status, reason in (
            ("ci/run.sh", "added", "changes-its-own-checks"),
            ("ci", "modified", "changes-its-own-checks"),
            ("lib/gates-1.json", "added", "changes-its-own-checks"),
            ("proofs/plain.json", "added", "changes-existing-tests"),
            ("proofs/test_new.py", "added", None),
            ("checks/old.sh", "modified", "changes-existing-tests"),
            ("tests/test_fees.py", "modified", "changes-existing-tests"),
            ("checks/new.sh", "added", None)):
        world.github.files = [*usual, changed(name, status)]
        del world.book.receipts[1:]
        [row] = world.look(repo)
        assert row.get("reason") == reason, name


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

    rows = list(Receipts(refusing, {"shop": SHOP}, world.github, world.separate).look())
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


def test_it_asks_github_with_nothing_but_python_and_a_copy_of_factory(tmp_path):
    """The setup asks for no packages, and `--check` never asks GitHub, so it can't tell."""
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\nls -A | tr -d '\\n' | sed 's/.*/{\"found\": \"&\"}/'\n")
    gh.chmod(0o755)
    # With -S Python finds no installed package, whatever this suite runs with.
    done = subprocess.run(
        [sys.executable, "-S", "-c", "import json; from harness import ci_receipts; "
         "print(json.dumps(ci_receipts.github('user')))"], cwd=ROOT, text=True,
        capture_output=True, env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"found": ".kindex-no-index"}


# An http address is on this machine, so the settings say whose port it is.
LEDGER = {"url": "http://127.0.0.1:1", "token_file": "token", "ledger_account": ME}


@pytest.mark.parametrize("flags, interrupt, expected", [
    pytest.param(["--once"], True, 130, id="once-interrupted"),
    pytest.param(["--once"], False, 0, id="once-completed"),
    pytest.param([], True, 0, id="continuous-interrupted"),
])
def test_receipts_exit_with_no_test_jobs(tmp_path, flags, interrupt, expected):
    token = tmp_path / "token"
    token.write_text("test-token")
    path = tmp_path / "ci.json"
    with socket.create_server(("127.0.0.1", 0)) as ledger_server:
        ledger_server.settimeout(30)
        path.write_text(json.dumps({
            "url": f"http://127.0.0.1:{ledger_server.getsockname()[1]}",
            "token_file": str(token), "ledger_account": ME,
            "repos": {"shop": {**SETTINGS, "jobs": None}}}))
        command = [sys.executable, "-m", "factory_runtime.cli", "receipts",
                   "--synedrion", str(path), *flags]
        with subprocess.Popen(command, cwd=ROOT) as process:
            try:
                connection, _ = ledger_server.accept()
                with connection, connection.makefile("rb") as request:
                    connection.settimeout(10)
                    assert request.readline().split()[:2] == [b"GET", b"/v1/views/stopped"]
                    http.client.parse_headers(request)
                    if interrupt:
                        # Keep the read pending until the CLI handles Ctrl-C.
                        process.send_signal(signal.SIGINT)
                    else:
                        connection.sendall(b'HTTP/1.0 200 OK\r\nContent-Length: 27\r\n\r\n'
                                           b'{"ok": true, "waiting": []}')
                    assert process.wait(timeout=10) == expected
            finally:
                if process.poll() is None:
                    process.kill()


@pytest.mark.parametrize("change", [
    {"jobs": {}}, {"jobs": {CI: []}}, {"jobs": {CI: "unit"}}, {"jobs": {CI: [""]}},
    {"jobs": {CI: ["unit", "unit"]}}, {"jobs": {"CI": ["unit"]}}, {"jobs": ["unit"]},
    {"jobs": {CI: ["unit"]}}, {"jobs": {CI: {}}}, {"jobs": {"CI": {"unit": [STEP]}}},
    {"jobs": {CI: {"unit": []}}}, {"jobs": {CI: {"unit": None}}}, {"jobs": {CI: {"": [STEP]}}},
    {"jobs": {CI: {"unit": [""]}}}, {"jobs": {CI: {"unit": [STEP, STEP]}}},
    {"jobs": {CI: {"unit": STEP}}},
    {"github": None}, {"branch": ""}, {"protected": "ci/"}, {"tests": "checks/"}])
def test_settings_that_would_check_nothing_are_refused(tmp_path, change):
    path = tmp_path / "ci.json"
    path.write_text(json.dumps({**LEDGER, "repos": {"shop": {**SETTINGS, **change}}}))
    with pytest.raises(ValueError, match="incomplete"):
        ci_receipts.load(path)


def test_only_an_explicit_null_leaves_the_validating_to_somebody_else(tmp_path):
    path = tmp_path / "ci.json"
    row = {**SETTINGS, "jobs": None}
    settings = {**LEDGER, "repos": {"shop": row}}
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


# The builder's own account can't validate, so this one is taken for another.
ELSEWHERE = """
import sys
from harness import ci_receipts, receipts_account
receipts_account.Account.separate = lambda *_: None
sys.exit(ci_receipts.main(sys.argv[1:]))
"""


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
                "url": shared["url"], "token_file": shared["token_file"], "ledger_account": ME,
                "repos": {"shop": {**SETTINGS, "jobs": self.jobs}}}))
            command = (["-c", ELSEWHERE] if self.jobs
                       else ["-m", "factory_runtime.cli", "receipts"])
            done = subprocess.run(
                [sys.executable, *command, "--synedrion",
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
