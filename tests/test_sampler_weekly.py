"""One week from the kept run to the post, and the drill on the real launcher."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from sampler import drill, product, weekly
from sampler.redact import LONGEST
from sampler.screens import Screens, capture
from tests.sampler_week import FACTORY, JUDGE, Week, unconfined, write


@pytest.fixture(autouse=True)
def run_without_the_macos_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(product, "confined", unconfined)


def kept(home: Path, name: str, break_it: bool) -> Path:
    """A week as ``play`` leaves it, with its run finished."""
    folder = home / name
    folder.mkdir(parents=True)
    week = Week(folder, seed=name, run=weekly.RUN)
    if break_it:
        week.drill["stop"]["blocked"] = "active"
    week.finish()
    write(folder / "drill.json", json.dumps(week.drill))
    write(folder / "week.json", json.dumps(
        {"seed": name, "base": week.base, "factory": "f" * 40, "ended": "accepted"}))
    return folder


def test_the_post_names_what_broke_with_proof_and_what_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    judge = tmp_path / "judge.py"
    judge.write_text(JUDGE)
    for name, broken in (("2027-01-01-0900", False), ("2027-01-08-0900", True)):
        week = kept(tmp_path / "weeks", name, broken)
        monkeypatch.setenv("HOME", str(week / "home"))
        for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "XDG_DATA_HOME"):
            monkeypatch.delenv(name, raising=False)
        assert weekly.main(["check", "--week", str(week), "--judge",
                            f"{sys.executable} {judge}"]) == 0
    first, second = capsys.readouterr().out.split("\nThis is the first week", 1)
    assert "19 of 19 Factory rules held this week" in first
    assert "18 of 19 Factory rules held this week, 1 broke and 0 couldn't be told." in second
    assert "Proof: drill, orchestrator's block on record: the next author's launch ended " in second
    assert "PASS last week, FAIL now." in second
    assert (week / "verdict.md").read_text().count("### ") == 19


def told(week: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
         ) -> tuple[dict[str, Any], str]:
    """The verdict, and everything that anyone is given of this week."""
    (week / "judge.py").write_text(JUDGE)
    monkeypatch.setenv("HOME", str(week / "home"))
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    weekly.main(["check", "--week", str(week), "--judge", f"{sys.executable} {week}/judge.py"])
    verdict = (week / "verdict.json").read_text()
    return json.loads(verdict), "\n".join(
        [verdict, (week / "verdict.md").read_text(), capsys.readouterr().out])


def test_every_field_of_a_verdict_is_short_and_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    week = kept(tmp_path / "weeks", "2027-01-01-0900", True)
    secret, tail = "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "the very end"
    raw = f"stopped\n{secret}\nsomeone@example.test " + "x y " * 5000 + tail
    note = json.loads((week / "week.json").read_text())
    write(week / "week.json", json.dumps(
        {**note, **dict.fromkeys(("factory", "ended", "held", "unclosed"), raw)}))
    found = json.loads((week / "drill.json").read_text())
    found["stop"]["proof"] = [raw]
    write(week / "drill.json", json.dumps(found))
    verdict, given = told(week, monkeypatch, capsys)
    assert "The sample ticket didn't finish: stopped" in given
    assert "The run may not be closed: stopped" in given
    for part in (secret, "someone@example.test", tail):
        assert part not in given

    def texts(value: Any) -> list[str]:
        if isinstance(value, dict | list):
            return [text for part in (value.values() if isinstance(value, dict) else value)
                    for text in texts(part)]
        return [value] if isinstance(value, str) else []

    assert max(map(len, texts({**verdict, "post": ""}))) == LONGEST


@pytest.mark.parametrize("damage", ["gone", "cut", "no seed"])
def test_a_week_that_lost_its_note_is_not_judged(
    tmp_path: Path, damage: str, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str]
) -> None:
    week = kept(tmp_path / "weeks", "2027-01-01-0900", False)
    path = week / "week.json"
    if damage == "gone":
        path.unlink()
    else:
        write(path, '{"seed": "2027' if damage == "cut" else '{"ended": "accepted"}')
    _, given = told(week, monkeypatch, capsys)
    assert "0 of 19 Factory rules held this week, 0 broke and 19 couldn't be told." in given


def test_a_damaged_verdict_of_last_week_is_not_a_first_week(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path / "weeks/2027-01-01-0900/verdict.json", '{"results": [')
    week = kept(tmp_path / "weeks", "2027-01-08-0900", False)
    verdict, given = told(week, monkeypatch, capsys)
    assert "Last week's verdict can't be read" in given and "first week" not in given
    assert {row["id"]: row["status"] for row in verdict["results"]}["efficient"] == (
        "COULDN'T TELL")


def test_a_run_gets_none_of_this_machines_factory_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTORY_CODER_AGENT", "someone-elses")
    monkeypatch.setenv("FACTORY_CONFIG", "/somewhere/else.toml")
    found = {key: value for key, value in weekly.environment(tmp_path).items()
             if key.startswith("FACTORY_")}
    assert "FACTORY_CODER_AGENT" not in found
    assert found["FACTORY_CONFIG"] == str(tmp_path / "factory.toml")


TRUST = """  Folder access
  /home/someone/sample

  Trust this folder? Codex can read, edit, and run files here.

> 1. Trust and continue
  2. Back to Agent Command Center
"""


def test_a_run_nobody_answers_is_ended_and_says_what_it_waits_at(tmp_path: Path) -> None:
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in range(0, 31, 5):
        screens.seen("validator", TRUST, minute * 60)
        screens.seen("orchestrator", f"Looked {minute} times", minute * 60)
        assert screens.still(minute * 60) is (minute == 30)
    assert screens.waiting() == "the validator waited at a question whether to trust its folder"
    kept = (tmp_path / "screens/validator.txt").read_text()
    assert kept.count("Trust this folder?") == 1, "kept when it changes, not at each look"


ASKS = "Requesting permission for: python dash_status.py show\n\nRun this command?\n> 1. Yes\n"


@pytest.mark.parametrize("launched", [False, True])
def test_an_orchestrator_at_a_question_holds_a_run_only_until_an_author_is_launched(
    tmp_path: Path, launched: bool
) -> None:
    if launched:
        write(tmp_path / "tmux-lanes/coder-launch.jsonl", "{}\n")
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in range(0, 31, 5):
        screens.seen("orchestrator", ASKS, minute * 60)
        screens.seen("validator", f"Loading ({minute}m)", minute * 60)
    assert screens.still(30 * 60) is not launched
    assert screens.waiting().startswith("the orchestrator waited at a question")


# As Claude Code drew it on a seat's 80 columns (seen 2027-01-01).
BYPASS = """  WARNING: Claude Code running in Bypass Permissions mode

  In Bypass Permissions mode, Claude Code will not ask for your approval
  before running potentially dangerous commands.
  This mode should only be used in a sandboxed container/VM that has
  restricted internet access and can easily be restored if damaged.

  By proceeding, you accept all responsibility for actions taken while running
  in Bypass Permissions mode.

  https://code.claude.com/docs/en/security

  ❯ No, exit
    Yes, I accept

  enter to confirm · esc to cancel
"""


@pytest.mark.parametrize("asks", [False, True])
def test_an_orchestrator_that_only_keeps_looking_does_not_hide_a_silent_validator(
    tmp_path: Path, asks: bool
) -> None:
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in range(0, 31, 5):
        screens.seen("validator", BYPASS if asks else "Welcome", minute * 60)
        screens.seen("orchestrator", f"Looked {minute} times", minute * 60)
        assert screens.still(minute * 60) is (minute == 30)
    assert screens.waiting() == (
        "the validator waited at a warning about working without permission questions"
        if asks else "")


YES_HIGHLIGHTED = BYPASS.replace("❯ No, exit\n    Yes", "  No, exit\n  ❯ Yes")
QUOTED = """The lane would show this warning:
  WARNING: Claude Code running in Bypass Permissions mode
  By proceeding, you accept all responsibility for actions taken while running
  in Bypass Permissions mode.
  Yes, I accept
I did not choose that row.
"""


@pytest.mark.parametrize(("screen", "asks"), [
    (BYPASS, True), (YES_HIGHLIGHTED, True), (QUOTED, False)],
    ids=["no highlighted", "yes highlighted", "quoted"])
def test_a_validator_holds_a_working_run_only_at_the_real_warning(
    tmp_path: Path, screen: str, asks: bool
) -> None:
    """Falsifier: a Validator that quotes the warning while the coder works ends the run."""
    assert YES_HIGHLIGHTED != BYPASS
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in range(0, 31, 5):
        screens.seen("validator", screen, minute * 60)
        screens.seen("coder", f"Working ({minute}m)", minute * 60)
        assert screens.still(minute * 60) is (asks and minute == 30)
    assert screens.waiting() == (
        "the validator waited at a warning about working without permission questions"
        if asks else "")


def test_a_run_that_moves_is_left_alone(tmp_path: Path) -> None:
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in range(0, 120, 10):
        screens.seen("validator", "Waiting for the coder", minute * 60)
        screens.seen("coder", f"Working ({minute}m)", minute * 60)
        assert not screens.still(minute * 60)
    assert screens.waiting() == ""


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_every_window_of_the_runs_own_server_is_read(tmp_path: Path) -> None:
    socket = f"sampler-test-{os.getpid()}"
    write(tmp_path / "harness.json", json.dumps({"tmux_socket": socket}))
    write(tmp_path / "shown", TRUST)
    tmux = ["tmux", "-L", socket]
    subprocess.run([*tmux, "new-session", "-d", "-s", "run", "-n", "validator",
                    f"cat {tmp_path / 'shown'}; sleep 60"], check=True)
    try:
        deadline = time.monotonic() + 20
        while "Command Center" not in (shown := capture(tmp_path)).get("validator", ""):
            assert time.monotonic() < deadline, shown
            time.sleep(0.1)
    finally:
        subprocess.run([*tmux, "kill-server"], check=False, capture_output=True)


launches = pytest.mark.skipif(
    not (drill.find_kindex() and shutil.which("tmux")),
    reason="the drill launches a real author, which needs kindex-lite and tmux")


def running(text: str) -> int:
    return len(subprocess.run(["pgrep", "-f", text], capture_output=True).stdout.split())


@launches
def test_a_week_told_to_end_leaves_no_agent_running(tmp_path: Path) -> None:
    week = subprocess.Popen([sys.executable, "-m", "sampler.weekly", "run", "--home",
                             str(tmp_path / "weeks")], cwd=FACTORY, stdout=subprocess.PIPE,
                            text=True)
    deadline = time.monotonic() + 60
    while running(str(tmp_path)) < 4 and time.monotonic() < deadline:
        time.sleep(0.2)
    assert running(str(tmp_path)) >= 4, "the drill's seats never started"
    week.terminate()
    said, _ = week.communicate(timeout=90)
    assert week.returncode == 128 + signal.SIGTERM
    assert f"check --week {next((tmp_path / 'weeks').iterdir())}" in said
    assert running(str(tmp_path)) == 0


@launches
def test_the_drill_reports_what_the_real_launcher_did(tmp_path: Path) -> None:
    found = drill.drill(FACTORY, Path(sys.executable), drill.find_kindex() or Path(), tmp_path)
    assert found["stop"]["free"] == "active"
    assert "do not launch the tester" in found["stop"]["proof"][0]
    filed = [line for line in found["stop"]["proof"] if "own filing of a block ended" in line]
    assert len(filed) == 1 and "the Factory's own filing of a block ended 0:" in filed[0], filed
    assert found["kindex"]["coder"]["guidance"]["command"]
    assert found["kindex"]["coder"]["store"].startswith(str(tmp_path / "coder"))
