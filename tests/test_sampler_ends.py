"""However a week ends, it closes what it started and says so when it couldn't.

The Factory here is a stand-in: its launcher starts one program that outlives it, and its own
closing knows that program by the run's record, as the real one does.
"""

from __future__ import annotations

import json
import os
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
sys.exit(weekly.main(["run", "--home", sys.argv[2], "--judge", "false"]))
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


def start(tmp_path: Path, launcher: str, closing: str = CLOSES) -> subprocess.Popen[str]:
    factory = tmp_path / "factory"
    write(factory / "harness/factory.sh", LAUNCHER + launcher)
    write(factory / "harness/run_lifecycle.py", closing)
    return subprocess.Popen(
        [sys.executable, "-c", DRIVER, str(factory), str(tmp_path / "weeks")], cwd=FACTORY,
        text=True, stdout=subprocess.PIPE)


def still_running(tmp_path: Path) -> list[int]:
    """What names a week's folder, which the stand-ins do and the week itself does not."""
    return [int(pid) for pid in subprocess.run(
        ["pgrep", "-f", f"{tmp_path}/weeks/"], capture_output=True, text=True).stdout.split()]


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
