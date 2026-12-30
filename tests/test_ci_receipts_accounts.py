"""`factory receipts` on an account of its own validates a build. On the builder's it can't.

Real: two operating-system accounts, the program as each of them starts it, git, the keeper with
its driver and run record, and the ledger's own service over loopback on a throwaway store.
Doubles: ``gh`` for both, the seats, the keeper's clock, and the resident command of the keeper,
which is a process of that name because the test drives the keeper itself. What ``gh`` says about
a pull request is read from the commit that the keeper's run made.

It creates accounts, so it needs root on Linux. The cases that build need FACTORY_TEST_SYNEDRION
set to a Synedrion checkout. The refusals run against a stand-in that knows one token's name.
"""

from __future__ import annotations

import fcntl
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.keeper_github import GITHUB_REPO
from tests.keeper_support import ORDER, REPO_ROOT, SPECIFICATION, make_handover, sha256_file
from tests.test_keeper_two_machines import SERVICE, SYNEDRION

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() != 0
    or not all(map(shutil.which, ("useradd", "runuser"))),
    reason="needs root on Linux and useradd")

RECEIPTS, BUILDER = "factory-rc-check", "factory-rc-build"
TOKENS = {name: f"fixture-{name}-0123456789" for name in ("receipts-1", "builder-1", "builder-2")}
CI = ".github/workflows/ci.yml"
STEP = "Run the tests"
TEST = "def test_{name}():\n    assert {what!r} in open('app.py').read()\n"
BEGIN = {"tests/test_app.py": TEST.format(name="app", what="print"),
         "tests/conftest.py": "", CI: "name: gate\n"}
NEW_TEST = {"tests/test_built.py": TEST.format(name="built", what="built")}
GH = """#!{python}
import json, sys
shown = json.load(open({shown!r}))
print(json.dumps(shown[sys.argv[2].split("?")[0]]))
"""


def call(*command, check=True, **options):
    return subprocess.run([str(word) for word in command], check=check, text=True,
                          capture_output=True, timeout=120, **options)


@pytest.fixture(scope="module")
def copy():
    """A copy of Factory that belongs to neither account."""
    base = Path(tempfile.mkdtemp(prefix="factory-receipts-", dir="/var/lib"))
    base.chmod(0o755)
    shutil.copytree(REPO_ROOT, base / "factory", symlinks=True, ignore=shutil.ignore_patterns(
        ".git", ".venv", ".tools", ".factory", "__pycache__", "*.egg-info", "tessera"))
    call("chmod", "-R", "u=rwX,go=rX", base / "factory")
    yield base
    shutil.rmtree(base)


@pytest.fixture
def accounts(copy):
    """Two ordinary accounts. One test at a time has them, also where several workers run the
    suite, because the program looks at every keeper on the machine."""
    with (Path(tempfile.gettempdir()) / "factory-receipts-accounts.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            for name in (RECEIPTS, BUILDER):
                call("useradd", "--no-create-home", "--shell", "/bin/sh", name)
            yield copy
        finally:
            for name in (RECEIPTS, BUILDER):
                call("pkill", "-KILL", "-u", name, check=False)
                while call("pgrep", "-u", name, check=False).stdout:
                    time.sleep(0.05)
                call("userdel", name, check=False)


class Named(http.server.BaseHTTPRequestHandler):
    """A ledger that has nothing to do, and holds each caller to the name of its token."""

    def do_GET(self):
        self.say(200, {"ok": True, "waiting": [], "idle": []})

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        name = {f"Bearer {token}": name for name, token in TOKENS.items()}.get(
            self.headers["Authorization"])
        if name is None:
            self.say(401, {"error": "unauthenticated"})
        elif asked.get("by", name) != name:
            self.say(403, {"error": "identity mismatch"})
        else:
            self.say(400, {"error": "usage"})

    def say(self, status, body):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *_):
        pass


class Host:
    def __init__(self, base: Path, accounts: Path) -> None:
        self.base, self.factory = base, accounts / "factory"
        base.mkdir(mode=0o755)
        self.home = {name: self._home(name) for name in (RECEIPTS, BUILDER)}
        self.token = self.give(RECEIPTS, "token", TOKENS["receipts-1"])
        self.shown = base / "github.json"
        (base / "bin").mkdir(mode=0o755)
        gh = base / "bin" / "gh"
        gh.write_text(GH.format(python=sys.executable, shown=str(self.shown)))
        gh.chmod(0o755)
        self.builder = self.server = None
        self.stand_in = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Named)
        threading.Thread(target=self.stand_in.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.stand_in.server_port}"
        self.configure()
        self.resident = self.keeper(BUILDER)

    def keeper(self, account):
        script = self.give(account, "keeper_cli.py", "import time; time.sleep(600)")
        process = self.as_account(account, sys.executable, script, "run", start=lambda *w, **o: (
            subprocess.Popen([str(word) for word in w], **o)))
        while f"{script} run" not in call("ps", "-u", account, "-ww", "-o", "command=",
                                          check=False).stdout:
            time.sleep(0.05)
        return process

    def no_keeper(self):
        call("pkill", "-KILL", "-u", BUILDER, "-f", "keeper_cli.py", check=False)
        self.resident.wait(timeout=30)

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

    def configure(self, account=RECEIPTS, *, jobs=(STEP,), token="token", **changed):
        self.settings = self.give(account, "ci.json", json.dumps({
            "url": self.url, "token_file": str(self.home[account] / token), "name": "receipts-1",
            "builders": {"builder-1": BUILDER}, "ledger_account": "root",
            "repos": {"shop": {"github": GITHUB_REPO, "branch": "main",
                               "jobs": {CI: {"unit": list(jobs)}} if jobs else None}},
            **changed}))

    def as_account(self, account, *command, start=call, **options):
        environment = {"HOME": str(self.home[account]), "LANG": "C.UTF-8",
                       # Some machines let everybody write to /usr/local/bin.
                       "PATH": f"{self.base / 'bin'}:/usr/bin:/bin"}
        return start("runuser", "-u", account, "--", "env", "-i",
                     *(f"{name}={value}" for name, value in environment.items()),
                     *command, cwd="/", **options)

    def receipts(self, *words, account=RECEIPTS):
        """The program exactly as its own account starts it."""
        done = self.as_account(
            account, sys.executable, self.factory / "harness" / "ci_receipts.py", "--synedrion",
            self.settings, *(words or ["--once"]), check=False)
        print(f"receipts as {account}: exit {done.returncode}", done.stdout, done.stderr)
        return done

    def said(self, **options):
        done = self.receipts(**options)
        assert done.returncode == 0, done.stderr
        return [json.loads(line) for line in done.stdout.splitlines()]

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
        self.store = self.base / "ledger" / "store"
        self.store.parent.mkdir(mode=0o700)
        handover = make_handover(self.base / "handover", "alpha")
        specification = handover / SPECIFICATION
        for words in (
            ["init"], ["goal", "add", "g", "--result", "Fees are visible"],
            ["contribution", "add", "c", "--goal", "g", "--repo", "shop", "--engineer", "ada"],
            ["approver", "add", "ada"],
            ["goal", "approve", "g", "--by", "ada", "--words", "Yes", "--where", "talk",
             "--said-at", datetime.now(UTC).isoformat(), "--spec", specification,
             "--spec-sha256", sha256_file(specification), "--finish", '["Guests see the fee"]',
             "--repos", "shop", "--handover", handover],
            *(["task", "add", name, "--repo", "shop", "--title", name, "--paths", "src",
               "--contribution", "c", "--item", "1", *after]
              for name, after in (("alpha", []), ("beta", ["--after", "alpha"]))),
        ):
            assert self.synedrion(*words)["ok"], words
        callers, ahead = self.store.parent / "callers.json", self.store.parent / "ahead"
        callers.write_text(json.dumps({"callers": [
            {"name": name, "token_sha256": hashlib.sha256(token.encode()).hexdigest()}
            for name, token in TOKENS.items()]}))
        callers.chmod(0o600)
        ahead.write_text("0")
        self.server = subprocess.Popen(
            [sys.executable, "-c", SERVICE, SYNEDRION, str(ahead), "--store", str(self.store),
             "--callers", str(callers), "--port", "0"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.url = f"http://127.0.0.1:{json.loads(self.server.stdout.readline())['port']}"
        self.configure()

    def task(self):
        return self.synedrion("task", "show", "alpha")["task"]

    def given(self):
        return [(row["kind"], row["by"]) for row in self.task().get("receipts", [])]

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

    def build(self, step, *words):
        self.builder.stdin.write(json.dumps([step, *words]) + "\n")
        self.builder.stdin.flush()
        return json.loads(self.builder.stdout.readline())

    def shows(self, commit, tested="success", **pull):
        """GitHub, after the pull request's jobs passed. The files are what git says changed."""
        clone = self.home[BUILDER] / "world/keeper-home/repos/alpha"

        def git(*words):
            return call("git", "-c", "safe.directory=*", "-C", clone, *words).stdout

        base = git("rev-parse", f"{commit}~1").strip()
        states = {"A": "added", "M": "modified", "D": "removed", "R": "renamed"}
        files = []
        for line in git("diff", "--name-status", "-M", base, commit).splitlines():
            state, *names = line.split("\t")
            files.append({"filename": names[-1], "status": states[state[0]],
                          **({"previous_filename": names[0]} if len(names) > 1 else {})})
        repo = f"repos/{GITHUB_REPO}"
        shown = {"number": 1, "state": "open", "merged": False, "merge_commit_sha": None,
                 "head": {"sha": commit, "ref": "keeper/alpha"},
                 "base": {"sha": base, "ref": "main"}, **pull}
        self.shown.write_text(json.dumps({
            f"{repo}/pulls/1": shown, f"{repo}/pulls": [shown], f"{repo}/issues/1/events": [],
            f"{repo}/compare/{base}...{commit}": {"files": files},
            f"{repo}/actions/runs": {"workflow_runs": [{
                "id": 1, "path": CI, "head_branch": "keeper/alpha",
                "head_repository": {"full_name": GITHUB_REPO},
                "pull_requests": [{"number": 1}] if shown["state"] == "open" else []}]},
            f"{repo}/actions/runs/1/jobs": {"jobs": [{
                "name": "unit", "conclusion": "success", "run_id": 1, "run_attempt": 1,
                "html_url": f"https://github.com/{GITHUB_REPO}/actions/runs/1/job/2",
                "steps": [{"name": STEP, "conclusion": tested}]}]}}))
        self.shown.chmod(0o644)
        return files

    def built(self, files):
        answer = self.build("build", "alpha", files)
        assert (answer["state"], answer["reason"]) == ("undecided", "not-validated")
        assert self.given() == [("draft", "builder-1")]
        self.changed = self.shows(answer["commit"])
        return answer["commit"]

    def close(self):
        if self.builder:
            self.builder.stdin.close()
            self.builder.wait(timeout=30)
        if self.server:
            self.server.kill()
            self.server.wait()
        self.stand_in.shutdown()
        self.stand_in.server_close()
        for name in (RECEIPTS, BUILDER):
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


def case(at, **told):
    print("CASE", json.dumps({"at": at, **told}))


def test_a_build_is_validated_by_another_account_and_finishes(host):
    """With a new test file, which is the usual build."""
    commit = host.built(NEW_TEST)
    assert {"filename": "tests/test_built.py", "status": "added"} in host.changed
    assert host.receipts("--check").returncode == 0

    [row] = host.said()
    assert (row["receipt"], row["by"], row["commit"]) == ("validated", "receipts-1", commit)
    looked = host.build("look", "alpha")
    case("validated by its own account", files=host.changed, row=row, keeper=looked)
    assert looked["state"] == "finished"
    assert host.task()["finished"]["validated_by"] == ["receipts-1"]

    assert host.offered() == [], "beta waits for the merge"
    host.shows(commit, state="closed", merged=True, merge_commit_sha="e" * 40)
    assert [row["receipt"] for row in host.said()] == ["merged"]
    assert host.offered() == ["beta"]


def test_a_green_job_that_skipped_its_tests_leaves_the_build_held(host):
    commit = host.built(NEW_TEST)
    host.shows(commit, tested="skipped")
    [row] = host.said()
    case("a green job that skipped its tests", said=row)
    assert (row["held"], row["reason"]) == ("validated", "step-not-passed")
    assert host.given() == [("draft", "builder-1")]
    host.shows(commit)
    assert [row["receipt"] for row in host.said()] == ["validated"]
    [receipt] = [row for row in host.task()["receipts"] if row["kind"] == "validated"]
    assert receipt["jobs"] == [{"result": "passed", "name": (
        f"ci.yml: unit [{STEP}] run 1 attempt 1 "
        f"https://github.com/{GITHUB_REPO}/actions/runs/1/job/2")}]


@pytest.mark.parametrize("token", ["receipts-1", "builder-2"])
def test_the_builders_own_account_cannot_validate_its_build(host, token):
    """With a second token, which the ledger alone would take: it has never held the task."""
    host.built(NEW_TEST)
    host.give(BUILDER, "second", TOKENS[token])
    named = {"builder-1": BUILDER}, {"builder-1": RECEIPTS}, None, {"builder-1": RECEIPTS}
    reasons = "same-account", "same-account", "builders-not-named", "keeper-not-seen"
    for builders, reason in zip(named, reasons, strict=True):
        if reason == "keeper-not-seen":
            host.no_keeper()
        host.configure(BUILDER, token="second", name=token, builders=builders)
        done = host.receipts(account=BUILDER)
        case("the builder's own account", exit=done.returncode, said=done.stderr.strip())
        assert done.returncode == 77 and f"refused: {reason}: " in done.stderr
    assert host.given() == [("draft", "builder-1")]
    looked = host.build("look", "alpha")
    assert looked == {"state": "undecided", "reason": "not-validated"}

    # The same token would have done it, so it is the account that is refused.
    given = host.synedrion("receipt", "validated", "alpha", "--by", token, "--commit",
                           host.task()["receipts"][0]["commit"], "--jobs",
                           '[{"name": "unit", "result": "passed"}]')
    assert given["ok"], given


@pytest.mark.parametrize(("files", "reason", "held"), [
    ({"tests/test_app.py": "def test_app():\n    pass\n"}, "changes-existing-tests",
     ["tests/test_app.py"]),
    ({**NEW_TEST, "tests/test_app.py": None}, "changes-existing-tests", None),
    ({"tests/conftest.py": "collect_ignore = ['test_app.py']\n"}, "changes-its-own-checks",
     ["tests/conftest.py"]),
    ({"conftest.py": "collect_ignore = ['tests']\n"}, "changes-its-own-checks", ["conftest.py"]),
    ({CI: "name: easy\n"}, "changes-its-own-checks", [CI]),
])
def test_a_build_that_touches_its_checks_stays_held(host, files, reason, held):
    host.built(files)
    [row] = host.said()
    looked = host.build("look", "alpha")
    case("a build that touches its checks", files=host.changed, row=row, keeper=looked)
    assert (row["held"], row["reason"]) == ("validated", reason)
    assert held is None or row["files"] == held
    assert host.given() == [("draft", "builder-1")] and looked["state"] == "undecided"


def test_what_stops_being_separate_stops_validating(host):
    """The account is looked at again for each receipt, not only when the program starts."""
    running = host.as_account(
        RECEIPTS, sys.executable, host.factory / "harness" / "ci_receipts.py", "--synedrion",
        host.settings, "--every", "0.5", start=lambda *words, **options: subprocess.Popen(
            [str(word) for word in words], stdout=subprocess.PIPE, text=True, **options))
    try:
        time.sleep(3)  # It has started, and has nothing to do yet.
        assert running.poll() is None
        host.token.chmod(0o644)
        host.built(NEW_TEST)
        while (row := json.loads(running.stdout.readline()))["reason"] == "github-unreachable":
            pass
        case("a token that others can read by now", row=row)
        assert (row["held"], row["reason"]) == ("validated", "token-exposed")
        assert host.given() == [("draft", "builder-1")]
        host.token.chmod(0o600)
        assert json.loads(running.stdout.readline())["receipt"] == "validated"
    finally:
        running.terminate()
        running.wait(timeout=30)


def test_an_account_of_its_own_passes_the_check(machine):
    """What each refusal below is measured against."""
    done = machine.receipts("--check")
    assert (done.returncode, json.loads(done.stdout)) == (0, {"separate": True})
    for command in (["cat", machine.token], ["sudo", "-n", "cat", machine.token]):
        assert machine.as_account(BUILDER, *command, check=False).returncode != 0


def a_token_others_can_read(host):
    host.token.chmod(0o640)


def a_token_with_a_second_name(host):
    os.link(host.token, host.home[RECEIPTS] / "copy")


def a_token_of_the_builder(host):
    shutil.chown(host.token, BUILDER)


def a_token_of_root(host):
    shutil.chown(host.token, "root")


def no_token(host):
    host.token.unlink()


def a_token_of_another_name(host):
    host.token.write_text(TOKENS["builder-2"])


def a_token_of_a_builders_name(host):
    host.token.write_text(TOKENS["builder-2"])
    host.configure(name="builder-2", builders={"builder-1": BUILDER, "Builder-2": BUILDER})


def a_program_the_builder_can_change(host):
    file = host.base / "own" / "factory" / "harness" / "keeper_source.py"
    shutil.copytree(host.factory, host.base / "own" / "factory", symlinks=True)
    shutil.chown(file, BUILDER)
    host.factory = host.base / "own" / "factory"


def a_gh_the_builder_can_change(host):
    shutil.chown(host.base / "bin" / "gh", BUILDER)


def settings_of_gh_the_builder_can_change(host):
    folder = host.home[RECEIPTS] / ".config" / "gh"
    folder.mkdir(parents=True)
    host.home[RECEIPTS].chmod(0o711)
    (folder / "config.yml").write_text("")
    (folder / "config.yml").chmod(0o666)


def settings_the_builder_can_change(host):
    shutil.chown(host.home[RECEIPTS], RECEIPTS, BUILDER)
    host.home[RECEIPTS].chmod(0o770)


def a_builder_with_no_account_here(host):
    host.configure(builders={"builder-1": "nobody-of-that-name"})


def no_builder_named(host):
    host.configure(builders=None)


def a_builder_who_is_an_administrator(host):
    call("groupadd", "--force", "docker")
    call("usermod", "--append", "--groups", "docker", BUILDER)


def a_keeper_on_this_account(host):
    host.keeper(RECEIPTS)


def a_keeper_on_an_account_not_named(host):
    host.configure(builders={"builder-1": "daemon"})


def an_account_without_a_keeper(host):
    host.no_keeper()


def another_account_named_while_the_keeper_is_away(host):
    host.no_keeper()
    host.configure(builders={"builder-1": "daemon"})


def a_second_builder_without_a_keeper(host):
    host.configure(builders={"builder-1": BUILDER, "builder-2": "daemon"})


def a_keeper_that_ran_here_before(host):
    folder = host.home[RECEIPTS] / ".local/state/factory/keeper"
    folder.mkdir(parents=True)
    (folder / "keeper.json").write_text("{}")


def a_ledger_that_the_builder_serves(host):
    host.configure(ledger_account=BUILDER)


def another_account_on_the_ledgers_port(host):
    host.configure(ledger_account="daemon")


REFUSALS = [
    (a_token_others_can_read, "token-exposed"),
    (a_token_with_a_second_name, "token-exposed"),
    (a_token_of_the_builder, "token-exposed"),
    (a_token_of_root, "token-exposed"),
    (no_token, "token-unreadable"),
    (a_token_of_another_name, "another-name"),
    (a_token_of_a_builders_name, "same-name"),
    (a_program_the_builder_can_change, "builder-can-change"),
    (a_gh_the_builder_can_change, "builder-can-change"),
    (settings_of_gh_the_builder_can_change, "builder-can-change"),
    (settings_the_builder_can_change, "builder-can-change"),
    (a_builder_with_no_account_here, "unknown-account"),
    (no_builder_named, "builders-not-named"),
    (a_builder_who_is_an_administrator, "builder-is-administrator"),
    (a_keeper_on_this_account, "same-account"),
    (a_keeper_on_an_account_not_named, "unknown-account"),
    (an_account_without_a_keeper, "keeper-not-seen"),
    (another_account_named_while_the_keeper_is_away, "keeper-not-seen"),
    (a_second_builder_without_a_keeper, "keeper-not-seen"),
    (a_keeper_that_ran_here_before, "same-account"),
    (a_ledger_that_the_builder_serves, "builder-serves-ledger"),
    (another_account_on_the_ledgers_port, "another-serves-ledger"),
]


@pytest.mark.parametrize(("wrong", "reason"), REFUSALS,
                         ids=[wrong.__name__ for wrong, _ in REFUSALS])
def test_it_refuses_to_start_unless_it_is_separate(machine, wrong, reason):
    """Each is one way the builder could be or become the one who validates."""
    try:
        wrong(machine)
        done = machine.receipts()
    finally:
        call("gpasswd", "--delete", BUILDER, "docker", check=False)
    case(wrong.__name__, exit=done.returncode, said=done.stderr.strip())
    assert done.returncode == 77 and f"refused: {reason}: " in done.stderr
    assert json.loads(done.stdout) == {"separate": False}


def test_root_cannot_validate(machine):
    done = call(sys.executable, machine.factory / "harness" / "ci_receipts.py", "--synedrion",
                machine.settings, "--check", check=False)
    assert done.returncode == 77 and "refused: runs-as-root: " in done.stderr


def test_recording_merges_goes_on_where_it_could_not_validate(machine):
    machine.give(BUILDER, "second", TOKENS["builder-1"])
    machine.configure(BUILDER, token="second", jobs=None, builders=None, name=None)
    assert machine.said(account=BUILDER) == []
