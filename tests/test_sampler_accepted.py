"""When an accepted week is over: the Validator's window says so, never the time of its log.

Every test drives ``sampler.weekly.wait`` on a real tmux server of its own and a real repository.
The window runs ``SEAT``, which shows the text a test gives it and, like an idle agent, keeps
sending codes that show nothing. Only the contract's constants are changed, to make them short.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from sampler import screens, weekly

pytestmark = pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")

#: Draws the file it is given whenever that changes, "#" as a running count. Notes every key.
#: It clears the scrollback too (3J): tmux moves what 2J clears there, and the sampler reads a
#: window with its last 200 rows of it, so a window only blank to the eye would not read as empty.
SEAT = r"""
import os, pathlib, select, sys, tty
shown, typed = map(pathlib.Path, sys.argv[1:])
tty.setcbreak(0)
last, count = None, 0
while True:
    count += 1
    text = shown.read_text().replace("#", str(count))
    if text != last:
        sys.stdout.write("\033[2J\033[3J\033[H" + text.replace("\n", "\r\n"))
    last = text
    sys.stdout.write("\033[?2026h\033[39m\033[49m\033[0m\033[21;3H\033[?25h\033[?2026l")
    sys.stdout.flush()
    if select.select([0], [], [], 0.1)[0]:
        with typed.open("ab") as keys:
            keys.write(os.read(0, 100))
"""
DONE = "The work is accepted.\n"
WORKING = "Working (#s)\n"
TRUST = """  Folder access
  /home/someone/sample

  Trust this folder? Codex can read, edit, and run files here.

> 1. Trust and continue
  2. Back to Agent Command Center
"""
AT_TRUST = "the validator waited at a question whether to trust its folder"
LIMIT = "You've hit your usage limit. Try again at 6:00 PM.\n"
AT_LIMIT = "the validator waited at its plan's usage limit"
#: Ends a wait that should have ended long before, so a wrong rule fails and never hangs.
TOO_LONG = 90 / 3600


def until(true: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 30
    while not true():
        assert time.monotonic() < deadline, f"never happened: {what}"
        time.sleep(0.05)


class Run:
    """A week whose Validator sits in a window that shows what the test says."""

    def __init__(self, folder: Path) -> None:
        self.week = folder / "week"
        self.root = self.week / "runs/weekly-sample"
        self.root.mkdir(parents=True)
        self.shown, self.typed = folder / "shown", folder / "typed"
        self.log = self.root / "validator-lane.log"
        socket = f"sampler-accepted-{uuid.uuid4().hex[:12]}"
        (self.root / "harness.json").write_text(json.dumps({"tmux_socket": socket}))
        self.env = {"PATH": os.environ["PATH"], "HOME": str(folder), "LANG": "en_US.UTF-8",
                    "TERM": "xterm-256color", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1"}
        if "TMUX_TMPDIR" in os.environ:  # where the sampler looks for the server too
            self.env["TMUX_TMPDIR"] = os.environ["TMUX_TMPDIR"]
        self._tmux = ["tmux", "-f", os.devnull, "-L", socket]
        self.git("init", "-q", "-b", "main")
        self.git("-c", "user.name=Sample", "-c", "user.email=sample@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "Start")
        self.silent_log()

    def git(self, *args: str) -> None:
        repository = self.week / "sample"
        repository.mkdir(exist_ok=True)
        subprocess.run(["git", *args], cwd=repository, env=self.env, check=True)

    def accept(self) -> None:
        self.git("branch", "accepted")

    def tmux(self, *args: str) -> str:
        return subprocess.run([*self._tmux, *args], env=self.env, text=True,
                              capture_output=True).stdout

    def silent_log(self) -> None:
        """A log last written an hour ago."""
        self.log.write_text("working\n")
        os.utime(self.log, (time.time() - 3600,) * 2)

    def show(self, text: str) -> None:
        new = self.shown.with_suffix(".new")
        new.write_text(text)
        new.replace(self.shown)

    def screen(self) -> str:
        """What the window holds, with the scrollback that the sampler reads too."""
        return self.tmux("capture-pane", "-p", "-S", "-200", "-t", "run:validator").strip()

    def seen(self, text: str) -> bool:
        """Whether the sampler has looked at this text, by the screens it keeps."""
        kept = self.week / "screens/validator.txt"
        return kept.exists() and text in kept.read_text()

    def open(self, text: str) -> None:
        """Start the window, again if a server of this name was still ending."""
        self.show(text)

        def started() -> bool:
            self.tmux("new-session", "-d", "-s", "run", "-n", "validator",
                      sys.executable, "-c", SEAT, str(self.shown), str(self.typed))
            return bool(self.screen())
        until(started, "the validator's window shows its text")

    def close(self) -> None:
        self.tmux("kill-server")


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Run]:
    monkeypatch.setattr(weekly, "POLL_SECONDS", 0.1)
    monkeypatch.setattr(weekly, "QUIET_SECONDS", 3)
    made = Run(tmp_path)
    try:
        yield made
    finally:
        made.close()


def test_an_accepted_week_ends_while_its_idle_validator_keeps_writing_to_its_log(
    run: Run
) -> None:
    """D1, C1. Falsifier: a log written a moment ago counts as a Validator at work."""
    run.accept()
    run.open(DONE)
    run.tmux("pipe-pane", "-t", "run:validator", f"cat >> '{run.log}'")
    before = run.log.stat().st_size
    until(lambda: run.log.stat().st_size > before, "the idle window writes to its log")
    assert weekly.wait(run.week, TOO_LONG) == ("accepted", "")
    after = run.log.stat().st_size
    until(lambda: run.log.stat().st_size > after, "the log is still being written at the end")


def test_an_accepted_week_goes_on_while_its_validators_window_changes(run: Run) -> None:
    """D2, C1. Falsifier: a log silent for long ends the week under a Validator at work."""
    run.accept()
    run.open(WORKING)
    with ThreadPoolExecutor(1) as pool:
        ending = pool.submit(weekly.wait, run.week, TOO_LONG)
        stays_open(ending.done)
        run.show(DONE)
        assert ending.result() == ("accepted", "")


def stays_open(ended: Callable[[], bool]) -> None:
    """Watch for twice as long as a quiet window would need."""
    watched = time.monotonic() + 2 * weekly.QUIET_SECONDS
    while time.monotonic() < watched:
        assert not ended(), "the week ended before its Validator was seen to be quiet"
        time.sleep(0.05)


@pytest.mark.parametrize(("text", "waited"), [(TRUST, AT_TRUST), (LIMIT, AT_LIMIT)],
                         ids=["question", "limit"])
def test_an_accepted_week_whose_validator_is_held_up_stands_still_and_gets_no_key(
    run: Run, monkeypatch: pytest.MonkeyPatch, text: str, waited: str
) -> None:
    """D3, C3. Falsifier: a question or limit on a still window passes for a Validator done."""
    monkeypatch.setattr(screens, "STILL_SECONDS", 9)
    run.accept()
    run.open(text)
    assert weekly.wait(run.week, TOO_LONG) == ("nothing moved for 30 minutes", waited)
    assert not run.typed.exists(), "the sampler pressed a key"


@pytest.mark.parametrize("lost", ["empty", "unreadable"])
def test_a_look_that_shows_nothing_of_the_validator_is_not_quiet(run: Run, lost: str) -> None:
    """D4. Falsifier: time since the last change seen also counts while nothing can be seen."""
    run.accept()
    run.open(WORKING)
    with ThreadPoolExecutor(1) as pool:
        ending = pool.submit(weekly.wait, run.week, TOO_LONG)
        until(lambda: run.seen("Working"), "the sampler saw it work")
        if lost == "empty":
            run.show("")
        else:
            run.close()
        until(lambda: not run.screen(), "the window shows nothing")
        stays_open(ending.done)
        if lost == "empty":
            run.show(DONE)
        else:
            run.open(DONE)
        assert ending.result() == ("accepted", "")


@pytest.mark.parametrize(("text", "waited"), [(DONE, ""), (TRUST, AT_TRUST)],
                         ids=["silent", "question"])
def test_a_week_without_the_accepted_branch_ends_when_nothing_moves(
    run: Run, monkeypatch: pytest.MonkeyPatch, text: str, waited: str
) -> None:
    """D5, a control: holds before and after. Falsifier: a quiet window alone is accepted."""
    monkeypatch.setattr(screens, "STILL_SECONDS", 9)
    run.open(text)
    assert weekly.wait(run.week, TOO_LONG) == ("nothing moved for 30 minutes", waited)


def test_a_week_without_the_accepted_branch_ends_at_its_limit_in_hours(run: Run) -> None:
    """D5, a control: holds before and after. Falsifier: a run that always moves never ends."""
    run.open(WORKING)
    how, waited = weekly.wait(run.week, 5 / 3600)
    assert how.startswith("still unfinished after ") and how.endswith(" hours")
    assert waited == ""


def test_the_runs_own_end_record_wins_over_an_accepted_and_quiet_week(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D5, C2, a control: holds before and after. Falsifier: acceptance is decided first.

    The record comes between two looks further apart than QUIET_SECONDS, so the look that finds
    it is also the first that could find the week quiet.
    """
    monkeypatch.setattr(weekly, "POLL_SECONDS", 2 * weekly.QUIET_SECONDS)
    run.accept()
    run.open(DONE)
    run.log.touch()  # so that the log's time does not end the week at the first look either
    record = run.root / "lifecycle-terminal.json"
    new = record.with_suffix(".new")
    new.write_text(json.dumps({"reason": "validator-closed", "outcome": "complete"}))
    with ThreadPoolExecutor(1) as pool:
        ending = pool.submit(weekly.wait, run.week, TOO_LONG)
        until(lambda: run.seen(DONE.strip()), "the sampler's first look")
        new.replace(record)
        assert ending.result() == ("validator-closed (complete)", "")
