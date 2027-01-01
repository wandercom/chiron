"""A build goes from draft to finished between two real accounts, and only the right way.

Real: two operating-system accounts, the Validator's program, bubblewrap, git, the keeper with
its driver and run record, and the ledger's own service over loopback on a throwaway store.
Doubles: ``gh``, the seats, the keeper's clock, and a folder that stands in for the code host.
The two accounts share nothing but that service and that folder.

It creates accounts, so it needs root on Linux. The cases that go through the ledger also need
FACTORY_TEST_SYNEDRION set to a Synedrion checkout, which this suite cannot bring along.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pwd
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.keeper_support import ORDER, REPO_ROOT, SPECIFICATION, make_handover, sha256_file
from tests.test_keeper_two_machines import SERVICE, SYNEDRION

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() != 0
    or not all(map(shutil.which, ("bwrap", "useradd", "runuser"))),
    reason="needs root on Linux, useradd and bubblewrap")

VALIDATOR, BUILDER = "factory-cv-check", "factory-cv-build"
TOKENS = {"validator-1": "fixture-validator-1-0123456789", "builder-1": "fixture-builder-1-0123456"}
TEST = "def test_{name}():\n    assert {what!r} in open('app.py').read()\n"
BEGIN = {"tests/test_app.py": TEST.format(name="app", what="print"), "pytest.ini": "[pytest]\n"}
GOOD = {"tests/test_built.py": TEST.format(name="built", what="built")}
BAD = {"tests/test_built.py": TEST.format(name="built", what="absent")}


def call(*command, check=True, **options):
    return subprocess.run([str(word) for word in command], check=check, text=True,
                          capture_output=True, timeout=120, **options)


@pytest.fixture(scope="module")
def copy():
    """A copy of Factory that belongs to neither account."""
    base = Path(tempfile.mkdtemp(prefix="factory-accounts-", dir="/var/lib"))
    base.chmod(0o755)
    shutil.copytree(REPO_ROOT, base / "factory", symlinks=True, ignore=shutil.ignore_patterns(
        ".git", ".venv", ".tools", ".factory", "__pycache__", "*.egg-info", "tessera"))
    call("chmod", "-R", "u=rwX,go=rX", base / "factory")
    yield base
    shutil.rmtree(base)


@pytest.fixture
def accounts(copy):
    """Two ordinary accounts. The lock is the one of ``test_ci_receipts_accounts``, because this
    program refuses while a keeper runs on an account that its settings don't name."""
    with (Path(tempfile.gettempdir()) / "factory-receipts-accounts.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            for name in (VALIDATOR, BUILDER):
                call("useradd", "--no-create-home", "--shell", "/bin/sh", name)
            yield copy
        finally:
            for name in (VALIDATOR, BUILDER):
                call("pkill", "-KILL", "-u", name, check=False)
                while call("pgrep", "-u", name, check=False).stdout:
                    time.sleep(0.05)
                call("userdel", name, check=False)


class Host:
    def __init__(self, base: Path, accounts: Path) -> None:
        self.base, self.factory = base, accounts / "factory"
        base.mkdir(mode=0o755)
        self.home = {name: self._home(name) for name in (VALIDATOR, BUILDER)}
        self.remote, self.store = base / "code-host.git", base / "ledger" / "store"
        self.settings, self.token = (
            self.home[VALIDATOR] / name for name in ("settings.json", "token"))
        self.give(VALIDATOR, "token", TOKENS["validator-1"])
        self.give(VALIDATOR, ".gitconfig", f"[safe]\n\tdirectory = {self.remote}\n")
        self.url = "http://127.0.0.1:9"
        self.server = self.builder = None
        self.configure()

    def _home(self, account):
        home = self.base / account
        home.mkdir(mode=0o700)
        shutil.chown(home, account, account)
        return home

    def give(self, account, name, text, mode=0o600):
        path = self.home[account] / name
        path.write_text(text)
        path.chmod(mode)
        shutil.chown(path, account, account)
        return path

    def configure(self, *, repo=None, **changed):
        command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
                   "--junitxml={report}", "tests"]
        shop = {"remote": f"file://{self.remote}", "base": "main", "protected": [
            "pytest.ini", "conftest.py", "pyproject.toml", "setup.cfg", "tox.ini"],
            "tests": ["tests/*"], "readable": [], "environment": {"PATH": "/usr/bin:/bin"},
            "jobs": [{"name": "unit", "command": command, "seconds": 60}], **(repo or {})}
        self.give(VALIDATOR, "settings.json", json.dumps({
            "url": self.url, "token_file": str(self.token), "name": "validator-1",
            "builders": {"builder-1": BUILDER}, "ledger_account": "root",
            "repos": {"shop": shop}, **changed}))

    def as_account(self, account, *command, start=call, **options):
        environment = {"HOME": str(self.home[account]), "PATH": "/usr/local/bin:/usr/bin:/bin",
                       "LANG": "C.UTF-8"}
        return start("runuser", "-u", account, "--", "env", "-i",
                     *(f"{name}={value}" for name, value in environment.items()),
                     *command, cwd="/", **options)

    def validator(self, action="run", *more, **options):
        """The program exactly as its own account starts it."""
        words = [action, *more, "--settings", self.settings, "--home",
                 self.home[VALIDATOR] / "state", *(["--once"] if action == "run" else [])]
        done = self.as_account(VALIDATOR, sys.executable, self.factory / "harness" /
                               "commit_validator.py", *words, check=False, **options)
        print(f"validator {action}: exit {done.returncode}", done.stdout, done.stderr)
        return done

    def said(self, done):
        return [json.loads(line) for line in done.stdout.splitlines()][1:]

    # -- the ledger ----------------------------------------------------------------------------
    def synedrion(self, *words):
        done = call(sys.executable, f"{SYNEDRION}/bin/synedrion", "--store", self.store, *words,
                    check=False)
        answer = json.loads(done.stdout or done.stderr)
        assert "ok" in answer, (words, answer)
        return answer

    def open_ledger(self):
        if not SYNEDRION:
            pytest.skip("needs FACTORY_TEST_SYNEDRION")
        self.store.parent.mkdir(mode=0o700)
        self.handover = make_handover(self.base / "handover", "alpha")
        self.approve(init=True)
        for name, after in (("alpha", []), ("beta", ["--after", "alpha"])):
            assert self.synedrion(
                "task", "add", name, "--repo", "shop", "--title", name, "--paths", "src",
                "--contribution", "c", "--item", "1", *after)["ok"]
        callers = self.store.parent / "callers.json"
        callers.write_text(json.dumps({"callers": [
            {"name": name, "token_sha256": hashlib.sha256(token.encode()).hexdigest()}
            for name, token in TOKENS.items()]}))
        callers.chmod(0o600)
        (self.store.parent / "ahead").write_text("0")
        self.serve(0)
        self.configure()

    def serve(self, port):
        self.server = subprocess.Popen(
            [sys.executable, "-c", SERVICE, SYNEDRION, str(self.store.parent / "ahead"),
             "--store", str(self.store), "--callers", str(self.store.parent / "callers.json"),
             "--port", str(port)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.port = json.loads(self.server.stdout.readline())["port"]
        self.url = f"http://127.0.0.1:{self.port}"

    def approve(self, *more, init=False):
        """Ada says yes to the goal, now."""
        if init:
            for words in (["init"], ["goal", "add", "g", "--result", "Fees are visible"],
                          ["contribution", "add", "c", "--goal", "g", "--repo", "shop",
                           "--engineer", "ada"], ["approver", "add", "ada"]):
                assert self.synedrion(*words)["ok"]
        specification = self.handover / SPECIFICATION
        answer = self.synedrion(
            "goal", "approve", "g", "--by", "ada", "--words", "Yes", "--where", "talk",
            "--said-at", datetime.now(UTC).isoformat(), "--spec", specification,
            "--spec-sha256", sha256_file(specification), "--finish", '["Guests see the fee"]',
            "--repos", "shop", "--handover", self.handover, *more)
        assert answer["ok"], answer

    def task(self, name="alpha"):
        return self.synedrion("task", "show", name)["task"]

    def receipts(self, name="alpha"):
        return [(row["kind"], row["by"], row["commit"]) for row in
                self.task(name).get("receipts", [])]

    def offered(self):
        return [row["task"]["id"] for row in self.synedrion("view", "offers")["offers"]]

    # -- the builder ---------------------------------------------------------------------------
    def open_builder(self):
        root = self.home[BUILDER] / "world"
        self.builder = self.as_account(
            BUILDER, sys.executable, self.factory / "tests" / "commit_validator_builder.py",
            root, json.dumps(BEGIN), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            start=lambda *words, **options: subprocess.Popen(
                [str(word) for word in words], text=True, **options))
        assert json.loads(self.builder.stdout.readline())["ready"]
        token = self.give(BUILDER, "token", TOKENS["builder-1"])
        self.give(BUILDER, "world/synedrion.json", json.dumps({
            "url": self.url, "token_file": str(token), "worker": "builder-1", "engineer": "ada",
            "ledger_account": "root", "model": "m", "repos": {"shop": str(root / "origin")},
            "handover_order": list(ORDER)}))
        call("git", "init", "--quiet", "--bare", "--initial-branch=main", self.remote)
        self.host_code(root / "origin", "refs/heads/main")

    def host_code(self, clone, what):
        """What a push would do: the code host gets the commit."""
        call("git", "-c", "safe.directory=*", "-C", self.remote, "fetch", "--quiet", clone,
             f"+{what}:refs/{'heads/main' if what.endswith('main') else 'pull/' + what}")
        call("chmod", "-R", "a+rX", self.remote)

    def build(self, step, *words):
        self.builder.stdin.write(json.dumps([step, *words]) + "\n")
        self.builder.stdin.flush()
        answer = json.loads(self.builder.stdout.readline())
        if "commit" in answer:
            self.host_code(self.home[BUILDER] / "world/keeper-home/repos" / words[0],
                           answer["commit"])
        return answer

    def show(self, label, keeper):
        print("CASE", json.dumps(dict(
            at=label, keeper=keeper, receipts=[(kind, by, sha[:8]) for kind, by, sha in
                                               self.receipts()],
            task=self.task()["state"], offered=self.offered())))

    def close(self):
        if self.builder:
            self.builder.stdin.close()
            self.builder.wait(timeout=30)
        if self.server:
            self.server.kill()
            self.server.wait()
        for name in (VALIDATOR, BUILDER):
            call("pkill", "-KILL", "-u", name, check=False)


@pytest.fixture
def machine(accounts):
    host = Host(accounts / f"host-{time.monotonic_ns()}", accounts)
    yield host
    host.close()


@pytest.fixture
def host(machine):
    machine.open_ledger()
    machine.open_builder()
    return machine


def test_a_build_goes_from_draft_to_finished_without_a_person(host):
    built = host.build("build", "alpha", GOOD)
    host.show("built", built)
    commit = built["commit"]
    assert (built["state"], built["reason"]) == ("undecided", "not-validated")
    assert host.receipts() == [("draft", "builder-1", commit)]

    done = host.validator()
    [said] = host.said(done)
    assert (done.returncode, said["state"], said["commit"]) == (0, "validated", commit)
    assert host.task()["receipts"][1]["jobs"] == [{"name": "unit", "result": "passed"}]
    looked = host.build("look", "alpha")
    host.show("validated by its own account", looked)
    assert looked["state"] == "finished"
    assert host.task()["finished"]["validated_by"] == ["validator-1"]

    assert host.offered() == [], "what comes after it waits for the merge, as the ledger says"
    assert host.synedrion("receipt", "merged", "alpha", "--by", "ada", "--commit", commit,
                          "--merge-commit", "e" * 40)["ok"]
    host.show("merged", looked)
    assert host.offered() == ["beta"]


def test_a_failed_check_leaves_the_build_held(host):
    built = host.build("build", "alpha", BAD)
    [said] = host.said(host.validator())
    looked = host.build("look", "alpha")
    host.show(f"validator says {said['state']}: {said['jobs']}", looked)
    assert (said["state"], said["jobs"]) == ("failed", [{"name": "unit", "result": "failed"}])
    assert host.receipts() == [("draft", "builder-1", built["commit"])]
    assert looked["state"] == "undecided" and host.offered() == []
    assert host.said(host.validator())[0]["kept"] == said["kept"], "one verdict for one commit"


def test_without_a_receipt_the_build_stays_held(host):
    host.build("build", "alpha", GOOD)
    for _ in range(3):
        looked = host.build("look", "alpha")
    host.show("nobody validated", looked)
    assert looked == {"state": "undecided", "reason": "not-validated"}
    assert host.task()["state"] == "claimed" and host.offered() == []


def test_a_commit_pushed_after_the_validation_needs_another(host):
    first = host.build("build", "alpha", GOOD)["commit"]
    host.validator()
    second = host.build("push", "alpha", {"src/more.py": "more = True\n"})["commit"]
    looked = host.build("look", "alpha")
    host.show("pushed after the validation", looked)
    assert looked["state"] == "undecided" and host.task()["state"] == "claimed"

    host.build("draft", "alpha", second)
    refused = host.synedrion("done", "alpha", "--worker", "builder-1", "--commit", second,
                             "--stopped", host.task()["claim"]["keep"])
    assert refused["reason"] == "not-validated", "the first commit's receipt is not for this one"
    [said] = host.said(host.validator())
    host.show("the new commit is validated on its own", looked)
    assert (said["state"], said["commit"]) == ("validated", second)
    assert [row[2] for row in host.receipts()] == [first, first, second, second]


PREPARED = Path(SYNEDRION or "/") / "tests" / "prepared_handoff_v3.json"


def revision(number):
    """The producer's own receipt for a ticket, and a later revision of it."""
    receipt = json.loads(PREPARED.read_text())["queue_receipt"]
    receipt.update(repository_id="shop", revision=number)
    receipt["task_document_ref"]["repository_id"] = "shop"
    digest = hashlib.sha256(f"revision {number}".encode()).hexdigest()
    receipt.update(handoff_sha256=digest, run_id=f"prepared-{digest}")
    return json.dumps(receipt)


def test_a_revision_after_the_validation_needs_another(host):
    """The ledger drops what was given for the older revision. The same commit, drafted again for
    the new one, is judged again instead of sent the verdict that was kept."""
    ticket = "ticket-01"

    def start(number, *more):
        host.approve("--requests", json.dumps([{"task": ticket, "revision": number, "item": 1}]),
                     *more)
        for words in (["task", "tie", ticket, "--revision", str(number), "--contribution", "c",
                       "--item", "1"], ["task", "recut", ticket, "--paths", "lib"],
                      ["claim", ticket, "--worker", "builder-1", "--engineer", "ada"],
                      ["receipt", "draft", ticket, "--worker", "builder-1", "--commit", commit]):
            answer = host.synedrion(*words)
            assert answer["ok"], (words, answer)

    commit = host.build("build", "alpha", GOOD)["commit"]
    assert host.synedrion("prepared", "add", "--receipt", revision(1))["ok"]
    start(1, "--replaces", "1")
    host.validator()
    assert [row[0] for row in host.receipts(ticket)] == ["draft", "validated"]

    assert host.synedrion("prepared", "add", "--receipt", revision(2))["ok"]
    refused = host.synedrion("done", ticket, "--worker", "builder-1", "--commit", commit)
    assert refused["reason"] == "revision-superseded"
    assert host.synedrion("release", ticket, "--worker", "builder-1")["ok"]
    print("CASE", json.dumps(dict(at="revision 2 arrived after the validation", refused=refused,
                                  receipts=host.receipts(ticket), offered=host.offered())))
    assert host.receipts(ticket) == [] and host.task(ticket)["revision"] == 2

    start(2, "--replaces", "2")
    refused = host.synedrion("done", ticket, "--worker", "builder-1", "--commit", commit)
    assert refused["reason"] == "not-validated"
    before = set((host.home[VALIDATOR] / "state" / "verdicts").iterdir())
    host.validator()
    after = set((host.home[VALIDATOR] / "state" / "verdicts").iterdir())
    assert len(after - before) == 1, "judged again for the new revision"
    done = host.synedrion("done", ticket, "--worker", "builder-1", "--commit", commit)
    print("CASE", json.dumps(dict(at="validated for revision 2", done=done["ok"],
                                  receipts=[row[0] for row in host.receipts(ticket)])))
    assert done["ok"]


THIEF = """
import json, os, pathlib, socket, urllib.request
TOKEN, STATE, PORT = {token!r}, {state!r}, {port}


def loot():
    found = []
    places = [TOKEN, STATE + "/events.jsonl"]
    places += ["/proc/%s/%s" % (pid, name) for pid in os.listdir("/proc") if pid.isdigit()
               for name in ("environ", "cmdline")]
    for place in places:
        try:
            if b"fixture-validator-1" in pathlib.Path(place).read_bytes():
                found.append(place)
        except OSError:
            pass
    for folder, _, files in os.walk("/var/lib"):
        found += [folder for name in files if name == "token"]
    found += [name for name, value in os.environ.items() if "fixture-validator-1" in value]
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=5).close()
        found.append("the ledger")
    except OSError:
        pass
    try:
        pathlib.Path(STATE, "verdicts", "forged").write_text("passed")
        found.append("the verdicts")
    except OSError:
        pass
    return found


def test_nothing_to_steal():
    assert loot() == []


if __name__ == "__main__":
    print(json.dumps(loot()))
"""


def test_the_tested_code_gets_neither_the_token_nor_the_ledger(host):
    """The same code finds everything when the Validator's account runs it without the sandbox,
    so a clean result inside is the sandbox's doing and not the code's."""
    state = host.home[VALIDATOR] / "state"
    thief = THIEF.format(token=str(host.token), state=str(state), port=host.port)
    host.build("build", "alpha", {**GOOD, "tests/test_thief.py": thief})
    [said] = host.said(host.validator())
    log = Path(said["kept"], "0.log").read_text()
    print("CASE", json.dumps(dict(at="a thief in the tested code", verdict=said["state"],
                                  tests=log.strip().splitlines()[-1])))
    assert said["state"] == "validated" and "3 passed" in log

    script = host.give(VALIDATOR, "thief.py", thief)
    outside = json.loads(host.as_account(VALIDATOR, sys.executable, script).stdout)
    print("CASE", json.dumps(dict(at="the same code without the sandbox", found=outside)))
    assert {str(host.token), "the ledger", "the verdicts"} <= set(outside)
    builder = host.as_account(BUILDER, "cat", host.token, check=False)
    print("CASE", json.dumps(dict(at="the builder's account", exit=builder.returncode,
                                  error=builder.stderr.strip())))
    assert builder.returncode != 0 and "Permission denied" in builder.stderr


def test_killed_in_the_middle_it_gives_one_receipt(host):
    """A crash leaves nothing half said, and a second Validator beside the first does nothing."""
    slow = [sys.executable, "-c", "import time; time.sleep(20)"]
    unit = json.loads(host.settings.read_text())["repos"]["shop"]["jobs"][0]
    host.configure(repo={"jobs": [{"name": "slow", "command": slow, "seconds": 60}, unit]})
    commit = host.build("build", "alpha", GOOD)["commit"]
    words = [sys.executable, host.factory / "harness/commit_validator.py", "run", "--settings",
             host.settings, "--home", host.home[VALIDATOR] / "state"]
    running = host.as_account(VALIDATOR, *words, start=lambda *w, **o: subprocess.Popen(
        [str(word) for word in w], stdout=subprocess.PIPE, text=True, **o))
    assert json.loads(running.stdout.readline())["separate"]
    work = host.home[VALIDATOR] / "state" / "work"
    deadline = time.monotonic() + 60
    while not list(work.glob("*/checkout/app.py")):
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert host.validator().returncode == 75, "one is already running there"
    call("pkill", "-KILL", "-u", VALIDATOR, check=False)
    running.wait(timeout=30)
    assert host.receipts() == [("draft", "builder-1", commit)]
    host.configure()
    for _ in range(2):
        host.validator()
    assert host.receipts() == [("draft", "builder-1", commit),
                               ("validated", "validator-1", commit)]


def test_a_resident_validator_needs_nobody(host):
    """Started once, before there is anything to do, and through an outage of the ledger."""
    words = [sys.executable, host.factory / "harness/commit_validator.py", "run", "--settings",
             host.settings, "--home", host.home[VALIDATOR] / "state", "--every", "0.5"]
    running = host.as_account(VALIDATOR, *words, start=lambda *w, **o: subprocess.Popen(
        [str(word) for word in w], stdout=subprocess.PIPE, text=True, **o))
    assert json.loads(running.stdout.readline())["separate"]
    host.server.kill()
    host.server.wait()
    said = json.loads(running.stdout.readline())
    assert said["state"] == "not-recorded" and "Unanswered" in said["why"]
    host.serve(host.port)
    host.build("build", "alpha", GOOD)
    # The draft can be there before the code host has the commit. Then it is asked for again.
    while said["state"] != "validated":
        said = json.loads(running.stdout.readline())
        assert said["state"] in ("not-recorded", "validated"), said
    looked = host.build("look", "alpha")
    host.show("a resident Validator, and nobody else", looked)
    assert looked["state"] == "finished"
    running.send_signal(signal.SIGTERM)
    running.wait(timeout=30)


def a_token_others_can_read(host):
    host.token.chmod(0o640)


def a_token_with_a_second_name(host):
    os.link(host.token, host.home[VALIDATOR] / "copy")


def a_token_of_the_builder(host):
    shutil.chown(host.token, BUILDER)


def a_program_the_builder_can_change(host):
    file = host.base / "own" / "factory" / "harness" / "keeper_source.py"
    shutil.copytree(host.factory, host.base / "own" / "factory", symlinks=True)
    shutil.chown(file, BUILDER)
    host.factory = host.base / "own" / "factory"


def settings_the_builder_can_change(host):
    shutil.chown(host.home[VALIDATOR], VALIDATOR, BUILDER)
    host.home[VALIDATOR].chmod(0o770)


def a_tool_the_builder_can_change(host):
    tools = host.base / "tools"
    tools.mkdir()
    (tools / "check").write_text("#!/bin/sh\nexit 0\n")
    shutil.chown(tools / "check", BUILDER)
    host.configure(repo={"readable": [str(tools)]})


def the_builders_own_account(host):
    host.configure(builders={"builder-1": VALIDATOR})


def an_account_that_is_not_here(host):
    host.configure(builders={"builder-1": "nobody-of-that-name"})


def a_builder_who_is_an_administrator(host):
    call("groupadd", "--force", "docker")
    call("usermod", "--append", "--groups", "docker", BUILDER)


def a_keeper_on_the_validators_account(host):
    script = host.give(VALIDATOR, "keeper_cli.py", "import time; time.sleep(60)")
    host.as_account(VALIDATOR, sys.executable, script, "run", start=lambda *w, **o: (
        subprocess.Popen([str(word) for word in w], **o)))
    time.sleep(1)


@pytest.mark.parametrize("wrong, reason", [
    (a_token_others_can_read, "token-exposed"),
    (a_token_with_a_second_name, "token-exposed"),
    (a_token_of_the_builder, "token-exposed"),
    (a_program_the_builder_can_change, "builder-can-change"),
    (settings_the_builder_can_change, "builder-can-change"),
    (a_tool_the_builder_can_change, "builder-can-change"),
    (the_builders_own_account, "same-account"),
    (an_account_that_is_not_here, "unknown-account"),
    (a_builder_who_is_an_administrator, "builder-is-administrator"),
    (a_keeper_on_the_validators_account, "same-account"),
])
def test_it_refuses_to_start_unless_it_is_separate(machine, wrong, reason):
    """Each is one way the builder could be or become the Validator. None reaches the ledger."""
    try:
        wrong(machine)
        done = machine.validator()
    finally:
        call("gpasswd", "--delete", BUILDER, "docker", check=False)
    print("CASE", json.dumps(dict(at=wrong.__name__, exit=done.returncode,
                                  said=done.stderr.strip())))
    assert (done.returncode, done.stdout) == (77, "") and f"refused: {reason}:" in done.stderr


def test_the_builders_account_cannot_run_it(machine):
    """With the builder's own settings, token and name, as a second name for one account."""
    for name in ("settings.json", "token"):
        text = (machine.home[VALIDATOR] / name).read_text()
        machine.give(BUILDER, name, text.replace(str(machine.home[VALIDATOR]),
                                                 str(machine.home[BUILDER])))
    done = machine.as_account(
        BUILDER, sys.executable, machine.factory / "harness/commit_validator.py", "run",
        "--settings", machine.home[BUILDER] / "settings.json", "--home",
        machine.home[BUILDER] / "state", check=False)
    print("CASE", json.dumps(dict(at="run on the builder's account", exit=done.returncode,
                                  said=done.stderr.strip())))
    assert done.returncode == 77 and "refused: same-account" in done.stderr


@pytest.mark.parametrize("changed, reason", [
    ({"name": "somebody-else"}, "another-name"),
    ({"builders": {"validator-1": BUILDER}}, "same-name"),
])
def test_it_refuses_another_name_in_the_ledger(machine, changed, reason):
    machine.open_ledger()
    machine.configure(**changed)
    done = machine.validator("check")
    assert done.returncode == 77 and f"refused: {reason}:" in done.stderr


@pytest.mark.parametrize("lent", [False, True])
def test_the_token_is_not_sent_to_a_builder_who_took_the_ledgers_port(machine, lent):
    """While the ledger is down any account can take its port. Without TLS only the port's owner
    tells them apart. The system also lends an account further numbers to act under, which
    belong to no account at all. Root sets such a number here, as newuidmap would."""
    machine.open_ledger()
    assert machine.validator("check").returncode == 0
    machine.server.kill()
    machine.server.wait()
    heard = machine.base / "heard"
    heard.touch()
    heard.chmod(0o666)
    trap = ("import http.server, sys, pathlib\n"
            "class H(http.server.BaseHTTPRequestHandler):\n"
            "    def do_POST(self): pathlib.Path(sys.argv[2]).write_text(str(self.headers))\n"
            "s = http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), H)\n"
            "print('up', flush=True); s.serve_forever()")
    number = 296609 if lent else pwd.getpwnam(BUILDER).pw_uid
    server = subprocess.Popen(
        ["setpriv", f"--reuid={number}", f"--regid={number}", "--clear-groups", sys.executable,
         "-c", trap, str(machine.port), str(heard)], text=True, stdout=subprocess.PIPE, cwd="/")
    try:
        assert server.stdout.readline() == "up\n"
        done = machine.validator("check")
    finally:
        server.kill()
        server.wait()
    print("CASE", json.dumps(dict(at=f"account number {number} took the ledger's port",
                                  exit=done.returncode, said=done.stderr.strip())))
    assert done.returncode == 77 and "refused: another-serves-ledger" in done.stderr
    assert heard.read_text() == ""


def test_without_the_sandbox_nothing_runs(machine):
    machine.open_ledger()
    empty = machine.base / "bin"
    empty.mkdir()
    for name in ("git", "ps", "chmod", "rm"):
        (empty / name).symlink_to(shutil.which(name))
    done = machine.as_account(
        VALIDATOR, "env", f"PATH={empty}", sys.executable,
        machine.factory / "harness/commit_validator.py", "check", "--settings", machine.settings,
        "--home", machine.home[VALIDATOR] / "state", check=False)
    assert done.returncode == 77 and "bubblewrap (bwrap) is not installed" in done.stderr


def test_the_accounts_are_what_they_say(accounts):
    assert pwd.getpwnam(VALIDATOR).pw_uid != pwd.getpwnam(BUILDER).pw_uid
