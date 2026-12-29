"""What counts as validated, and what the ledger is told about it.

The oracle is the owner's request: a receipt only for the exact drafted commit, only when every
job the settings ask for ran and passed, and never on the branch's own word about its tests.

Real: git, the repository's own pytest runs, the kept verdicts and the settings file. Doubles: a
ledger that keeps the documented receipt rules, and a job runner without the sandbox, so that
these run anywhere. ``test_commit_validator_sandbox`` holds the real sandbox, and
``test_commit_validator_accounts`` the whole path between two accounts and the real ledger.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from harness import commit_validator, commit_validator_judge
from harness.commit_validator import Settings, Unanswered, Validator
from harness.commit_validator_judge import Job, Repo
from harness.commit_validator_sandbox import Folder, Ran
from harness.commit_validator_separation import NotSeparate
from tests.keeper_support import git

PYTEST = (sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:xdist",
          "--junitxml={report}", "tests")
APP = "ENABLED = True\n\n\ndef total():\n    return 3\n"
TESTS = """import app, pytest

def test_total():
    assert app.total() == 3

@pytest.mark.skipif(not app.ENABLED, reason="off")
def test_enabled():
    assert app.ENABLED
"""


class PlainRepo(Repo):
    """The owner's settings, with jobs that run without a sandbox."""

    @property
    def sandbox(self):
        return self

    def run(self, command, folder, seconds):
        try:
            done = subprocess.run(command, cwd=folder.checkout, timeout=seconds, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  env={"PATH": os.environ["PATH"], "HOME": str(folder.home),
                                       "PYTHONPATH": "."})
        except subprocess.TimeoutExpired:
            return Ran(-1, "", True)
        except OSError as error:
            return Ran(-1, str(error))
        return Ran(done.returncode, done.stdout)


class Ledger:
    """The rules of the ledger's own documentation for one task."""

    def __init__(self, commit):
        self.task = {"id": "alpha", "repo": "shop", "evidence": None, "receipts": []}
        self.draft(commit)
        self.sent = []
        self.answers = {}  # What a path answers instead, once, and whether it still takes effect.

    def draft(self, commit, by="builder-1"):
        self.task["receipts"].append({"kind": "draft", "commit": commit, "by": by})

    def validated(self):
        return [row for row in self.task["receipts"] if row["kind"] == "validated"]

    def ask(self, path, body=None):
        instead, happens = self.answers.pop(path, (None, True))
        answer = self.answer(path, body) if happens else None
        if isinstance(instead, Exception):
            raise instead
        return instead or answer

    def answer(self, path, body):
        if path == "views/repo/shop":
            return 200, {"ok": True, "order": [{"task": "alpha"}]}
        if path == "task/show":
            return 200, {"ok": True, "task": json.loads(json.dumps(self.task))}
        self.sent.append(body)
        drafted = [row for row in self.task["receipts"] if row["kind"] == "draft"][-1]
        jobs = json.loads(body["jobs"])
        if body["commit"] != drafted["commit"]:
            return 409, {"ok": False, "reason": "wrong-commit"}
        if any(job["result"] != "passed" for job in jobs) or not jobs:
            return 409, {"ok": False, "reason": "job-not-passed"}
        receipt = {"kind": "validated", "commit": body["commit"], "by": body["by"], "jobs": jobs}
        rests_on = {row["decision"]: row["revision"] for row in self.task.get("decisions", [])}
        if rests_on:
            receipt["decisions"] = rests_on
        if receipt not in self.task["receipts"]:
            self.task["receipts"].append(receipt)
        return 200, {"ok": True, "receipt": receipt}


class World:
    def __init__(self, root):
        self.root, self.origin = root, root / "origin"
        self.origin.mkdir()
        git(self.origin, "init", "--quiet", "--initial-branch=main")
        self.base = self.commit({"app.py": APP, "tests/test_app.py": TESTS,
                                 "pytest.ini": "[pytest]\n", "Makefile": "test:\n\tpytest\n"})
        git(self.origin, "switch", "--quiet", "--create", "work")
        self.home = root / "state"
        commit_validator.prepare(self.home)
        self.judged = []
        self.checks = 0
        self.unlike = None
        self.repo = self.asks()
        self.ledger = None
        self.validator = None

    def asks(self, **changed):
        return PlainRepo(**{**dict(
            remote=f"file://{self.origin}", base="main",
            protected=("pytest.ini", "conftest.py", "/Makefile"), tests=("tests/*",),
            jobs=(Job("unit", PYTEST, 60),)), **changed})

    def commit(self, files):
        for name, text in files.items():
            path = self.origin / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        git(self.origin, "add", "--all")
        git(self.origin, "commit", "--quiet", "--allow-empty", "-m", "work")
        return git(self.origin, "rev-parse", "HEAD")

    def separate(self):
        self.checks += 1
        if self.unlike:
            raise self.unlike

    def start(self, repo=None):
        """The program again, as after a restart: only its folder is left of the one before."""
        def judge(repo, commit, home, logs):
            self.judged.append(commit)
            return commit_validator_judge.judge(repo, commit, home, logs)

        settings = Settings("https://ledger.example", self.root / "token", "validator-1",
                            {"builder-1": "builds"}, {"shop": repo or self.repo})
        self.validator = Validator(settings, self.home, self.ledger.ask, self.separate, judge)
        return self.validator

    def drafted(self, files, repo=None):
        """One change, drafted by its builder, and one look at it."""
        self.ledger = Ledger(self.commit(files))
        settled = self.start(repo).tick()
        return settled, self.said()

    def said(self):
        lines = (self.home / "events.jsonl").read_text().splitlines()
        return json.loads(lines[-1]) if lines else None


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


NEW = {"tests/test_new.py": "import app\n\ndef test_new():\n    assert app.total() == 3\n"}


def test_a_change_that_passes_gets_one_receipt_that_names_its_jobs(world):
    compiles = Job("compiles", (sys.executable, "-m", "py_compile", "app.py"), 9)
    settled, said = world.drafted(NEW, world.asks(jobs=(Job("unit", PYTEST, 60), compiles)))
    [receipt] = world.ledger.validated()
    assert settled and said["state"] == "validated"
    assert receipt == {
        "kind": "validated", "commit": world.judged[0], "by": "validator-1",
        "jobs": [{"name": "unit", "result": "passed"}, {"name": "compiles", "result": "passed"}]}
    world.validator.tick()
    assert len(world.ledger.sent) == 1 and len(world.judged) == 1


@pytest.mark.parametrize("files, reason, detail", [
    ({"pytest.ini": "[pytest]\naddopts = --co\n"}, "test-configuration-changed", "pytest.ini"),
    ({"tests/deep/conftest.py": "collect_ignore = ['..']\n"}, "test-configuration-changed",
     "tests/deep/conftest.py"),
    ({"tests/ConfTest.py": ""}, "test-configuration-changed", "tests/ConfTest.py"),
    ({"tests/__pycache__/helper.cpython-312.pyc": ""}, "test-configuration-changed",
     "tests/__pycache__/helper.cpython-312.pyc"),
    ({"Makefile": None}, "test-configuration-changed", "Makefile"),
    ({"tests/test_app.py": None}, "existing-tests-changed", "tests/test_app.py"),
    ({"tests/test_app.py": TESTS.replace("== 3", "> 0")}, "existing-tests-changed",
     "tests/test_app.py"),
    ({"tests/test_app.py": None, "tests/test_moved.py": TESTS}, "existing-tests-changed",
     "tests/test_app.py"),
    ({"app.py": APP.replace("True", "False")}, "tests-missing",
     "unit: pytest > tests.test_app > test_enabled"),
])
def test_a_change_to_how_it_is_tested_is_held_by_name(world, files, reason, detail):
    """Each leaves every job green. The last one only edits the product, and skips a test."""
    _, said = world.drafted(files)
    assert (said["state"], said["why"], said["detail"]) == ("held", reason, [detail])
    assert world.ledger.sent == []


def test_a_test_that_failed_before_asks_nothing_of_the_change(world):
    git(world.origin, "switch", "--quiet", "main")
    world.commit({"tests/test_old.py": "def test_broken():\n    assert False\n"})
    git(world.origin, "switch", "--quiet", "--create", "later")
    _, said = world.drafted(NEW, world.asks(jobs=(
        Job("unit", (*PYTEST, "--deselect", "tests/test_old.py::test_broken"), 60),)))
    assert said["state"] == "validated"


PRINTS = "import pathlib, sys\npathlib.Path(sys.argv[1]).write_text(sys.argv[2])\n"


def writes(report):
    return Job("unit", (sys.executable, "-c", PRINTS, "{report}", report), 60)


@pytest.mark.parametrize("files, job, result", [
    ({"app.py": APP.replace("return 3", "return 4")}, None, "failed"),
    ({"app.py": "import os\nos._exit(0)\n"}, None, "no-report"),
    ({}, Job("unit", (*PYTEST, "-k", "nothing_is_called_this"), 60), "no-tests-ran"),
    ({"a.py": ""}, writes("<testsuite><testcase name='a'><skipped/></testcase></testsuite>"),
     "no-tests-ran"),
    ({"a.py": ""}, writes("<testsuite/>"), "no-tests-ran"),
    ({"a.py": ""}, writes("not a report"), "no-report"),
    ({"a.py": ""}, writes("<testsuite><testcase name='a'/><testcase name='b'><error/>"
                          "</testcase></testsuite>"), "failed"),
    ({"a.py": ""}, Job("unit", ("no-such-program", "{report}"), 60), "failed"),
    ({"a.py": ""}, Job("unit", ("sh", "-c", "exec sleep 30", "{report}"), 1), "timed-out"),
])
def test_only_jobs_that_ran_and_passed_count(world, files, job, result):
    """Exit code zero without a test that passed is what a skipped or broken run looks like."""
    good = Job("compiles", (sys.executable, "-m", "py_compile", "README"), 9)
    world.commit({"README": ""})
    _, said = world.drafted(files, world.asks(jobs=(good, job or Job("unit", PYTEST, 60))))
    assert (said["state"], said["why"]) == ("failed", "job-not-passed")
    assert said["jobs"] == [{"name": "compiles", "result": "passed"},
                            {"name": "unit", "result": result}]
    assert world.ledger.sent == [], "the ledger is never sent a job that did not pass"


def test_a_base_without_a_readable_result_is_held(world):
    """Nobody can tell then which tests the change must keep."""
    only_here = "import pathlib, sys\nif not pathlib.Path('here').exists(): sys.exit(0)\n"
    program = only_here + PRINTS
    job = Job("unit", (sys.executable, "-c", program, "{report}",
                       "<testsuite><testcase name='a'/></testsuite>"), 60)
    _, said = world.drafted({"here": ""}, world.asks(jobs=(job,)))
    assert (said["state"], said["why"]) == ("held", "base-not-checked")


def test_a_commit_that_is_already_merged_or_unrelated_is_held(world):
    world.ledger = Ledger(world.base)
    world.start().tick()
    assert (world.said()["state"], world.said()["why"]) == ("held", "already-in-base")
    git(world.origin, "switch", "--quiet", "--orphan", "alone")
    _, said = world.drafted({"app.py": APP})
    assert (said["state"], said["why"]) == ("held", "no-shared-history")


def merged(world, branch):
    git(world.origin, "switch", "--quiet", "main")
    git(world.origin, "merge", "--quiet", "--no-ff", "-m", "merge", branch)


def test_a_change_cannot_choose_a_commit_without_the_tests_to_start_from(world):
    """An older change took the tests out and put them back, and was merged with both steps."""
    without = world.commit({"tests/test_app.py": None, "pytest.ini": "[pytest]\naddopts = -x\n"})
    world.commit({"tests/test_app.py": TESTS, "pytest.ini": "[pytest]\n"})
    merged(world, "work")
    git(world.origin, "switch", "--quiet", "--create", "next", without)
    _, said = world.drafted({"app.py": APP.replace("return 3", "return 4"), **{
        "tests/test_new.py": "def test_new():\n    pass\n"}})
    assert (said["state"], said["why"], said["detail"]) == ("held", "unclear-base", [without])


def test_a_change_that_starts_from_two_places_is_held(world):
    """The target branch gained a test beside an older change. A merge that ignores it leaves two
    commits to start from, and from one of them the missing test is no news."""
    older = world.commit(NEW)
    git(world.origin, "switch", "--quiet", "main")
    guarded = world.commit({"tests/test_guard.py": "def test_guard():\n    pass\n"})
    merged(world, "work")
    git(world.origin, "switch", "--quiet", "--create", "again", older)
    git(world.origin, "merge", "--quiet", "-s", "ours", "-m", "take main in", guarded)
    _, said = world.drafted({"more.py": ""})
    assert (said["state"], said["why"]) == ("held", "unclear-base")
    assert set(said["detail"]) == {older, guarded} and world.ledger.sent == []


def tree(world, *rows):
    listing = "".join(f"{mode} {kind} {name}\t{path}\0" for mode, kind, name, path in rows)
    return subprocess.run(["git", "-C", world.origin, "mktree", "-z"], input=listing.encode(),
                          capture_output=True, check=True).stdout.decode().strip()


def crafted(world, root):
    made = subprocess.run(
        ["git", "-c", "user.name=x", "-c", "user.email=x@example.invalid", "-C", world.origin,
         "commit-tree", "-p", world.base, "-m", "crafted", root],
        capture_output=True, check=True, text=True).stdout.strip()
    git(world.origin, "update-ref", "refs/heads/crafted", made)
    world.ledger = Ledger(made)
    world.start().tick()
    return world.said()


def test_a_second_way_to_write_a_path_is_held(world):
    """Catches ./pytest.ini, which no pattern matches and which lands on pytest.ini."""
    blob = git(world.origin, "hash-object", "-w", "app.py")
    said = crafted(world, tree(world, ("040000", "tree", tree(
        world, ("100644", "blob", blob, "pytest.ini")), ".")))
    assert (said["state"], said["why"]) == ("held", "checkout-refused")


def test_a_tree_that_unfolds_without_end_is_held(world):
    """A dozen objects that name a trillion files. Nothing may try to list or write them all."""
    inner = tree(world, *(("100644", "blob", git(world.origin, "hash-object", "-w", "app.py"),
                           f"file-{number}") for number in range(10)))
    for _ in range(12):
        inner = tree(world, *(("040000", "tree", inner, f"d{number}") for number in range(10)))
    said = crafted(world, inner)
    assert (said["state"], said["why"]) == ("held", "checkout-refused")


def test_a_commit_that_brings_the_program_down_gives_way_to_the_next(world):
    """Nothing is kept of a try that was killed, except that there was one."""
    world.ledger = Ledger(world.commit(NEW))

    def killed(*words):
        raise MemoryError

    for _ in range(3):
        world.start().judge = killed
        assert not world.validator.tick()
    assert world.start().tick()
    assert (world.said()["state"], world.said()["why"]) == ("held", "never-finished")
    assert world.judged == [] and world.ledger.sent == []


@pytest.mark.parametrize("left", ["refs/heads/base.lock", "HEAD"])
def test_what_a_cut_off_fetch_left_behind_is_cleared_away(world, left):
    world.ledger = Ledger(world.commit(NEW))
    [store] = [world.home / "repos" / commit_validator_judge.digest(world.repo.remote)]
    (store / left).parent.mkdir(parents=True)
    (store / left).touch()
    for _ in range(2):
        world.start().tick()
    assert world.said()["state"] == "validated"


def test_a_commit_that_cannot_be_fetched_yet_is_asked_for_again(world):
    commit = world.commit(NEW)
    world.ledger = Ledger(commit)
    away = world.origin.rename(world.root / "away")
    assert not world.start().tick()
    assert world.said()["state"] == "not-recorded" and "FetchFailed" in world.said()["why"]
    away.rename(world.origin)
    assert world.validator.tick() and world.said()["state"] == "validated"


@pytest.mark.parametrize("instead, happens, why", [
    ((409, {"ok": False, "reason": "validator-is-builder"}), False, "validator-is-builder"),
    ((200, {"ok": False, "reason": "wrong-commit"}), False, "wrong-commit"),
    ((200, {"ok": True}), False, "recorded something else"),
    ((200, {"ok": True, "receipt": {"kind": "validated", "commit": "0" * 40}}), False,
     "recorded something else"),
    ((503, {"error": "busy"}), False, "503 busy"),
    (Unanswered("TimeoutError"), False, "TimeoutError"),
    (Unanswered("TimeoutError"), True, "TimeoutError"),
])
def test_an_answer_that_is_no_yes_is_reported_and_sent_again(world, instead, happens, why):
    """The last one is a yes that was lost on the way. It must not become a second receipt."""
    world.ledger = Ledger(world.commit(NEW))
    world.ledger.answers["receipt/validated"] = (instead, happens)
    assert not world.start().tick()
    assert world.said()["state"] == "not-recorded" and why in world.said()["why"]
    assert world.start().tick(), "after a restart"
    assert len(world.ledger.validated()) == 1 and len(world.judged) == 1


def test_a_failure_stays_a_failure_after_a_restart(world):
    """Catches a second try that turns a verdict into the opposite one."""
    world.drafted({"app.py": APP.replace("return 3", "return 4")})
    for _ in range(2):
        world.start().tick()
    assert len(world.judged) == 1 and world.ledger.sent == []


def test_a_new_commit_revision_answer_or_check_is_judged_again(world):
    world.drafted(NEW)
    first = world.judged[0]
    world.ledger.draft(world.commit({"more.py": ""}))
    world.validator.tick()
    assert world.judged[1] != first and len(world.ledger.validated()) == 2

    world.ledger.task.update(receipts=world.ledger.task["receipts"][-2:-1], revision=2)
    world.validator.tick()
    question = {"decision": "go", "revision": 1, "start": True}
    world.ledger.task["decisions"] = [question]
    world.validator.tick()
    assert world.ledger.validated()[-1]["decisions"] == {"go": 1}
    question.update(revision=2, start=False)
    world.validator.tick()
    assert world.said()["why"] == "waits-on-decision" and len(world.judged) == 4
    question["start"] = True
    world.validator.tick()
    assert world.ledger.validated()[-1]["decisions"] == {"go": 2} and len(world.judged) == 5

    world.ledger.task["receipts"] = world.ledger.task["receipts"][:1]
    world.start(world.asks(protected=("nothing.ini",))).tick()
    assert len(world.judged) == 6, "the owner asks for other checks"


def test_a_draft_that_moves_during_the_checks_gets_no_receipt(world):
    world.ledger = Ledger(world.commit(NEW))
    later = world.commit({"more.py": ""})
    judge = world.start().judge

    def slow(*words):
        world.ledger.draft(later)
        return judge(*words)

    world.validator.judge = slow
    world.validator.tick()
    assert "the-task-moved-on" in world.said()["why"] and world.ledger.sent == []


def test_what_one_commit_brings_about_does_not_end_the_program(world):
    """Catches a commit that git can't handle taking the Validator down for every other task."""
    world.ledger = Ledger(world.commit(NEW))
    judge = world.start().judge

    def broken(*words):
        raise RuntimeError("git diff-tree failed")

    world.validator.judge = broken
    assert not world.validator.tick()
    assert "diff-tree failed" in world.said()["why"] and world.ledger.sent == []
    world.validator.judge = judge
    assert world.validator.tick() and world.said()["state"] == "validated"


@pytest.mark.parametrize("by, looked", [("somebody", 0), ("Builder-1 ", 1)])
def test_what_somebody_independent_validated_is_left_alone(world, by, looked):
    commit = world.commit(NEW)
    world.ledger = Ledger(commit)
    world.ledger.task["receipts"].append({"kind": "validated", "commit": commit, "by": by})
    world.start().tick()
    assert len(world.judged) == looked


def test_a_builder_that_nobody_told_it_about_is_held(world):
    """Its account was never checked, so it could be this one."""
    world.ledger = Ledger(world.commit(NEW))
    world.ledger.task["receipts"][0]["by"] = "builder-9"
    world.start().tick()
    assert world.said()["why"] == "unknown-builder" and world.judged == []


def test_it_gives_no_receipt_once_it_is_no_longer_separate(world):
    world.ledger = Ledger(world.commit(NEW))
    judge = world.start().judge

    def loosened(*words):
        verdict = judge(*words)
        world.unlike = NotSeparate("token-exposed", "the token")
        return verdict

    world.validator.judge = loosened
    with pytest.raises(NotSeparate):
        world.validator.tick()
    assert world.ledger.sent == [] and world.checks == 2


# -- the report a job leaves is written by the code under test ------------------------------------
def linked(path):
    path.symlink_to("/etc/passwd")


def parent_linked(path):
    path.parent.rmdir()
    elsewhere = path.parent.parent / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / path.name).write_text("<testsuite><testcase name='a'/></testsuite>")
    path.parent.symlink_to(elsewhere)


def pipe(path):
    os.mkfifo(path)


def entities(path):
    path.write_text("<!DOCTYPE t [<!ENTITY a 'aaaa'>]><testsuite><testcase name='&a;'/>"
                    "</testsuite>")


def other_encoding(path):
    path.write_bytes("<?xml version='1.0' encoding='utf-16'?><!DOCTYPE t []><t/>".encode("utf-16"))


def huge(path):
    with path.open("wb") as file:
        file.truncate(commit_validator_judge.MAX_REPORT + 1)


def endless_names(path):
    name = "n" * 20_000
    path.write_text(f"<testsuite name='{name}'>" * 500 + "</testsuite>" * 500)


@pytest.mark.parametrize("left", [
    endless_names, linked, parent_linked, pipe, entities, other_encoding, huge, Path.mkdir,
    lambda path: None])
def test_a_report_that_is_no_plain_file_is_no_report(tmp_path, left):
    folder = Folder.make(tmp_path, "job")
    left(folder.report)
    assert commit_validator_judge.report(folder) is None


def test_a_test_counts_once_for_each_time_it_passed(tmp_path):
    """The folder in a name is another one on every run, so it is left out."""
    folder = Folder.make(tmp_path, "job")
    folder.report.write_text(
        f"<testsuites><testsuite name='{folder.root}/a'><testcase classname='c' name='x'/>"
        "<testcase classname='c' name='x'/><testcase classname='c' name='y'><failure/>"
        "</testcase></testsuite></testsuites>")
    assert commit_validator_judge.report(folder) == (Counter({"/a > c > x": 2}), 1)
    assert commit_validator_judge.missing(Counter("aab"), Counter("abb")) == ["a"]


def test_a_tree_too_deep_to_walk_is_removed(tmp_path):
    root = tmp_path / "hostile"
    root.mkdir()
    here = os.open(root, os.O_RDONLY)
    for _ in range(3000):
        os.mkdir("d", dir_fd=here)
        below = os.open("d", os.O_RDONLY, dir_fd=here)
        os.close(here)
        here = below
    os.fchmod(here, 0)
    os.close(here)
    commit_validator_judge.clear(root)
    assert not root.exists()


# -- the settings ------------------------------------------------------------------------------
def settings():
    return {"url": "https://ledger.example", "token_file": "/t", "name": "validator-1",
            "builders": {"builder-1": "builds"}, "repos": {"shop": {
                "remote": "https://code.example/shop.git", "base": "main",
                "protected": ["conftest.py"], "tests": ["tests/*"],
                "jobs": [{"name": "unit", "command": ["run", "{report}"], "seconds": 9}]}}}


def test_settings_are_read_as_given(tmp_path):
    file = tmp_path / "settings.json"
    file.write_text(json.dumps(settings()))
    loaded = commit_validator.load(file)
    assert loaded.repos["shop"].jobs == (Job("unit", ("run", "{report}"), 9),)
    assert (loaded.door, loaded.plain) == (("ledger.example", 443), False)


@pytest.mark.parametrize("where, value", [
    (["url"], "http://ledger.example"), (["url"], "http://127.0.0.1:1"), (["name"], " "),
    (["builders"], {}), (["repos"], {}),
    (["builders"], {"builder-1": None}), (["extra"], 1), (["repos", "shop", "protected"], []),
    (["repos", "shop", "protected"], "conftest.py"), (["repos", "shop", "jobs"], []),
    (["repos", "shop", "jobs"], [{"name": "u", "command": ["no-report"], "seconds": 9}]),
    (["repos", "shop", "jobs"], [{"name": "u", "command": "run {report}", "seconds": 9}]),
    (["repos", "shop", "jobs"], [{"name": "u", "command": ["{report}"], "seconds": 0}]),
    (["repos", "shop", "jobs"], [{"name": "u", "command": ["{report}"], "seconds": 9}] * 2),
    (["repos", "shop", "protect"], ["a"]), (["repos", "shop", "remote"], "--upload-pack=x"),
    (["repos", "shop", "readable"], ["tools"]),
])
def test_settings_that_leave_something_open_are_refused(tmp_path, where, value):
    row = settings()
    inner = row
    for key in where[:-1]:
        inner = inner[key]
    inner[where[-1]] = value
    file = tmp_path / "settings.json"
    file.write_text(json.dumps(row))
    with pytest.raises(ValueError, match="settings.json are not usable"):
        commit_validator.load(file)
