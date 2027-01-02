"""However a week ends, it closes what it started and says so when it couldn't.

The Factory here is a stand-in: its launcher starts one program that outlives it, and its own
closing knows that program by the run's record, as the real one does.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.sampler_week import FACTORY, write

DRIVER = """
import pathlib, sys
from sampler import drill, weekly
weekly.FACTORY, weekly.GONE_SECONDS = pathlib.Path(sys.argv[1]), 2
drill.find_kindex, drill.drill = (lambda: pathlib.Path("none")), (lambda *a: {})
sys.exit(weekly.main(["run", *sys.argv[2:]]))
"""
LAUNCHER = """#!/bin/bash
runs="$6"; mkdir -p "$runs/$1"
"$FACTORY_PYTHON" -c 'import time; time.sleep(120)' "$runs/seat" >/dev/null 2>&1 &
echo "{\\"pid\\": $!}" > "$runs/$1/harness.json"
"""
CLOSES = """
import os, signal
def stop_unfinished(root, doc):
    try: os.kill(doc["pid"], signal.SIGTERM)
    except ProcessLookupError: pass
"""
CANNOT_CLOSE = """
def stop_unfinished(root, doc): raise ValueError("run process exit not verified")
"""


def start(tmp_path: Path, launcher: str, closing: str = CLOSES, home: str = "weeks",
          judge: tuple[str, ...] = ("--judge", "false")) -> subprocess.Popen[str]:
    factory = tmp_path / "factory"
    write(factory / "harness/factory.sh", LAUNCHER + launcher)
    write(factory / "harness/run_lifecycle.py", closing)
    return subprocess.Popen(
        [sys.executable, "-c", DRIVER, str(factory), "--home", str(tmp_path / home), *judge],
        cwd=FACTORY, text=True, stdout=subprocess.PIPE)


def still_running(tmp_path: Path, home: str = "weeks") -> list[int]:
    """What names a week's folder, which the stand-ins do and the week itself does not."""
    return [int(pid) for pid in subprocess.run(
        ["pgrep", "-f", f"{tmp_path}/{home}/"], capture_output=True, text=True).stdout.split()]


def note(tmp_path: Path) -> dict[str, str]:
    found: dict[str, str] = json.loads(next(tmp_path.glob("weeks/*/week.json")).read_text())
    return found


def test_a_launch_that_fails_half_way_leaves_nothing_and_says_why(tmp_path: Path) -> None:
    week = start(tmp_path, "echo 'no seat for the orchestrator' >&2; exit 1\n")
    said = week.communicate(timeout=60)[0]
    assert still_running(tmp_path) == []
    assert "didn't finish: did not start (exit 1), and launch.log has the reason." in said
    assert "no seat" in next(tmp_path.glob("weeks/*/launch.log")).read_text()
    assert note(tmp_path)["unclosed"] == ""


@pytest.mark.parametrize("ending", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_launch_told_to_end_twice_still_leaves_nothing(
    tmp_path: Path, ending: signal.Signals
) -> None:
    week = start(tmp_path, '"$FACTORY_PYTHON" -c "import time; time.sleep(120)" "$runs/step"\n')
    deadline = time.monotonic() + 30
    while len(still_running(tmp_path)) < 3 and time.monotonic() < deadline:
        time.sleep(0.1)
    assert len(still_running(tmp_path)) == 3, "the launcher, its step and the seat"
    week.send_signal(ending)
    time.sleep(0.3)
    week.send_signal(ending)
    week.communicate(timeout=60)
    assert week.returncode == 128 + ending
    assert still_running(tmp_path) == []
    assert note(tmp_path)["ended"] == "was told to end"


def stopped(tmp_path: Path, home: str, judge: tuple[str, ...]) -> tuple[Path, list[str]]:
    """The folder of a week that was told to end, and the words of the command it then printed."""
    week = start(tmp_path, '"$FACTORY_PYTHON" -c "import time; time.sleep(120)" "$runs/step"\n',
                 home=home, judge=judge)
    deadline = time.monotonic() + 30
    while len(still_running(tmp_path, home)) < 3 and time.monotonic() < deadline:
        time.sleep(0.1)
    assert len(still_running(tmp_path, home)) == 3, "the launcher, its step and the seat"
    week.send_signal(signal.SIGTERM)
    said = week.communicate(timeout=60)[0]
    assert week.returncode == 128 + signal.SIGTERM
    command = "python -m sampler.weekly check"
    assert said.count(command) == 1, said
    [folder] = (tmp_path / home).iterdir()
    return folder, shlex.split(said[said.index(command):].splitlines()[0])


def test_the_command_printed_after_a_stop_reads_the_same_week_with_the_same_judge(
    tmp_path: Path
) -> None:
    """Falsifier: a path or judge with a space or a quote falls apart when it is pasted, or the
    judge that was chosen is left out and another one answers."""
    judge = shlex.join([sys.executable, str(tmp_path / "the judge's own.py")])
    folder, words = stopped(tmp_path, 'one\'s "own" weeks', ("--judge", judge))
    assert words == ["python", "-m", "sampler.weekly", "check", "--week", str(folder),
                     "--judge", judge]
    (folder / "verdict.json").unlink(missing_ok=True)
    (tmp_path / "home").mkdir()
    subprocess.run([sys.executable, *words[1:]], cwd=FACTORY, timeout=120, capture_output=True,
                   env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")})
    assert json.loads((folder / "verdict.json").read_text())["results"]


def test_the_command_printed_after_a_stop_names_no_judge_that_was_not_chosen(
    tmp_path: Path
) -> None:
    folder, words = stopped(tmp_path, "weeks", ())
    assert words == ["python", "-m", "sampler.weekly", "check", "--week", str(folder)]


def test_what_the_factory_cannot_close_is_named_and_not_ended_for_its_name(
    tmp_path: Path
) -> None:
    week = start(tmp_path, "exit 1\n", CANNOT_CLOSE)
    said = week.communicate(timeout=60)[0]
    left = still_running(tmp_path)
    try:
        assert len(left) == 1
        assert ("The run may not be closed: 1 of its programs still run, with the process ids "
                f"{left[0]}; the Factory could not confirm that it closed (exit ") in said
        kept = next(tmp_path.glob("weeks/*/close.log")).read_text()
        assert "run process exit not verified" in kept and f"{left[0]} " in kept
    finally:
        for pid in left:
            os.kill(pid, signal.SIGKILL)
