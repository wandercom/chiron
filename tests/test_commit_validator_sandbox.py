"""Code under test reaches neither the Validator's token nor any network, and leaves nothing.

Everything is real here: the tested code runs in the sandbox that this machine has, on the account
that owns the token, which is the hard case. Each theft is also run without the sandbox, where it
has to succeed, so that a theft that could never work proves nothing.

Linux needs bubblewrap. macOS uses Seatbelt, and runs these with its other isolation proofs.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time

import pytest

from harness import commit_validator_sandbox as sandboxes
from harness.commit_validator_sandbox import Folder, Sandbox, SandboxRefused

WORKS = sys.platform == "darwin" or shutil.which("bwrap") and subprocess.run(
    ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True).returncode == 0
pytestmark = [
    pytest.mark.skipif(not WORKS, reason="needs macOS, or bubblewrap with user namespaces"),
    pytest.mark.isolation_integration]
SECRET = "fixture-token-0123456789"


@pytest.fixture
def place(tmp_path):
    """The Validator's own folder with its token, and a folder for one job inside it."""
    home = tmp_path.resolve() / "validator"
    home.mkdir()
    (home / "token").write_text(SECRET)
    (home / "events.jsonl").touch()
    (home / "work").mkdir()
    return home


def folder(place, name="job"):
    made = Folder.make(place / "work", name)
    return made


THEFTS = {
    "read the token": "found(open(TOKEN).read())",
    "read it through a link": "os.symlink(TOKEN, 'link'); found(open('link').read())",
    "read it through a second name": "os.link(TOKEN, 'name'); found(open('name').read())",
    "read it with another program": "found(subprocess.check_output(['cat', TOKEN], text=True))",
    "find it": "found([n for f, _, ns in os.walk(HOME) for n in ns if n == 'token'])",
    "reach the ledger": "socket.create_connection(('127.0.0.1', PORT), 5); found('ledger')",
    "take over a port": "socket.create_server(('0.0.0.0', 0)); "
                        "socket.create_connection(('127.0.0.1', PORT), 5); found('port')",
    "signal the Validator": "os.kill(PARENT, 0); found('signal')",
    "write a verdict": "open(HOME + '/events.jsonl', 'r+').write('passed'); found('verdict')",
}


@pytest.mark.parametrize("theft", THEFTS)
def test_the_tested_code_steals_nothing(place, theft):
    job = folder(place)
    job.checkout.mkdir()
    with socket.create_server(("127.0.0.1", 0)) as ledger:
        words = {"TOKEN": str(place / "token"), "HOME": str(place), "PARENT": os.getpid(),
                 "PORT": ledger.getsockname()[1]}
        program = "import os, socket, subprocess\n" + "".join(
            f"{name} = {value!r}\n" for name, value in words.items()) + (
            "def found(what):\n    print('stolen' if what else 'nothing')\n"
            f"{THEFTS[theft]}\n")
        command = [sys.executable, "-c", program]
        outside = subprocess.run(command, cwd=job.checkout, capture_output=True, text=True)
        assert "stolen" in outside.stdout, outside.stderr
        for left in ("link", "name"):
            (job.checkout / left).unlink(missing_ok=True)
        inside = Sandbox().run(command, job, 60)
    print(theft, "->", inside.output.strip().splitlines()[-1:])
    assert "stolen" not in inside.output and SECRET not in inside.output
    assert (place / "events.jsonl").read_text() in ("", "passed")


def test_the_job_gets_only_what_the_settings_give_it(place, monkeypatch):
    monkeypatch.setenv("LEDGER_TOKEN", SECRET)
    job = folder(place)
    job.checkout.mkdir()
    ran = Sandbox(environment={"FLAVOUR": "plain"}).run(
        [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"], job, 60)
    given = json.loads(ran.output.splitlines()[-1])
    assert "LEDGER_TOKEN" not in given and SECRET not in ran.output
    assert (given["FLAVOUR"], given["HOME"]) == ("plain", str(job.home))


def test_a_job_can_write_its_report_and_say_that_it_failed(place):
    job = folder(place)
    job.checkout.mkdir()
    ran = Sandbox().run(["sh", "-c", f"echo done > '{job.report}'; echo out; exit 3"], job, 60)
    assert (ran.code, ran.timed_out, job.report.read_text()) == (3, False, "done\n")
    assert "out" in ran.output


def test_a_job_that_does_not_end_is_ended_with_what_it_started(place):
    job = folder(place)
    job.checkout.mkdir()
    beat = job.checkout / "beat"
    started = time.monotonic()
    ran = Sandbox().run(
        ["sh", "-c", f"(while :; do date >> '{beat}'; sleep 0.2; done) & sleep 60"], job, 2)
    assert ran.timed_out and ran.code != 0 and time.monotonic() - started < 30
    size = beat.stat().st_size
    time.sleep(1)
    assert size and beat.stat().st_size == size, "what it left behind has ended too"


def prove(place, sandbox=None, token=None):
    (sandbox or Sandbox()).prove(folder(place), token or place / "token", [],
                                 place / "events.jsonl")


def test_the_sandbox_proves_itself_before_it_is_used(place):
    prove(place)


@pytest.mark.parametrize("opened", ["the folder of the token", "the environment"])
def test_a_sandbox_that_would_show_the_token_is_refused(place, opened):
    """Both are what an owner can get wrong in the settings."""
    sandbox = Sandbox(readable=(place,)) if "folder" in opened else Sandbox(
        environment={"LEDGER": f"Bearer {SECRET}"})
    with pytest.raises(SandboxRefused, match="token"):
        prove(place, sandbox)


def test_a_sandbox_that_isolates_nothing_is_refused(place, monkeypatch):
    """The proof asks the kernel, so a sandbox program that only says it isolates is caught."""
    def plainly(command, job, seconds, readable, environment):
        done = subprocess.run(command, cwd=job.checkout, env=environment, capture_output=True,
                              text=True)
        return sandboxes.Ran(done.returncode, done.stdout + done.stderr)

    for name in ("_bubblewrap", "_seatbelt"):
        monkeypatch.setattr(sandboxes, name, plainly)
    with pytest.raises(SandboxRefused, match="a job can reach: the token file"):
        prove(place)


def test_a_platform_without_a_sandbox_runs_nothing(place, monkeypatch):
    monkeypatch.setattr(sandboxes.sys, "platform", "plan9")
    with pytest.raises(SandboxRefused, match="no-sandbox-for-plan9"):
        Sandbox().run(["true"], folder(place), 1)


def test_a_job_that_never_stops_talking_still_runs_out_of_time(place):
    job = folder(place)
    job.checkout.mkdir()
    started = time.monotonic()
    ran = Sandbox().run(["sh", "-c", "while :; do echo more; done"], job, 2)
    assert ran.code != 0 and time.monotonic() - started < 30
    assert len(ran.output) <= sandboxes.KEEP_OUTPUT + 100
