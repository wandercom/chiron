"""F-chiron-flaky-observation-1: a stalled running receipt must leave an open observation."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness import lane_agent, run_record

REPO = Path(__file__).resolve().parents[1]
CHILD = """
import sys
import time
from pathlib import Path

marker = Path(sys.argv[1])
deadline = time.monotonic() + 5
while time.monotonic() < deadline:
    try:
        marker.rename(marker.with_name("writer-observed"))
    except FileNotFoundError:
        time.sleep(.01)
    else:
        sys.exit(0)
sys.exit("writer did not start within 5 seconds")
"""


def run_probe(home, scenario):
    # Audit hooks cannot be removed, so each probe owns its interpreter and environment.
    return subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_machine_invocation_observation",
         str(home), scenario],
        cwd=REPO,
        env={"PATH": os.defpath, "HOME": str(home)},
        capture_output=True,
        text=True,
        timeout=18,
        check=False,
    )


def stalled_lane(home, scenario):
    root = run_record.create(home / "runs", "fixture", REPO, b"Observe a local command")
    marker = root / "writer-entered"
    observed = root / "writer-observed"
    exits = root / "exits.jsonl"
    log = root / "lane.log"
    if scenario == "error":
        log.mkdir()
    entered = threading.Event()
    release = threading.Event()
    expired = threading.Event()

    def stall(event, args):
        # Stop the real writer at the filesystem boundary before publication.
        if event not in ("os.link", "os.rename"):
            return
        destination = os.fsdecode(args[1])
        if scenario == "missing" and Path(destination).name == "begin.json":
            raise OSError("fixture denied begin publication")
        if Path(destination).name != "running.json":
            return
        if scenario == "late":
            deadline = time.monotonic() + 8
            while not exits.exists() and time.monotonic() < deadline:
                time.sleep(.01)
        marker.touch()
        entered.set()
        if not release.wait(8):
            expired.set()

    sys.addaudithook(stall)
    try:
        rc = lane_agent.run_lane(
            [sys.executable, "-B", "-c", CHILD, str(marker)],
            slot="coder", log=log, exits=exits, run_root=root,
        )
        if scenario == "late":
            assert entered.wait(2), "late writer never reached publication"
        if not observed.exists():
            if marker.exists():
                raise SystemExit("child exited before observing writer entry")
            raise SystemExit("writer did not start within 5 seconds")
        assert rc == 0, rc
        assert not expired.is_set(), "lane waited for the stalled writer"
        (row,) = [json.loads(line) for line in exits.read_text().splitlines()]
        assert row["slot"] == "coder" and row["rc"] == 0
        assert "machine-invocation-unavailable" in log.read_text()
        (folder,) = (root / "machine-invocations").iterdir()
        assert (folder / "begin.json").is_file()
        assert not (folder / "terminal.json").exists()
    finally:
        release.set()


def test_stalled_publication_leaves_durable_exit_and_open_observation(tmp_path):
    result = run_probe(tmp_path, "normal")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "runs/fixture/writer-observed").is_file()


@pytest.mark.parametrize("scenario, diagnostic", [
    ("missing", "writer did not start within 5 seconds"),
    ("late", "child exited before observing writer entry"),
])
def test_unobserved_writer_fails(tmp_path, scenario, diagnostic):
    result = run_probe(tmp_path, scenario)
    assert result.returncode == 1, result.stdout + result.stderr
    assert diagnostic in result.stderr
    root = tmp_path / "runs/fixture"
    assert not (root / "writer-observed").exists()
    assert json.loads((root / "exits.jsonl").read_text())["rc"] == 1
    assert "writer did not start within 5 seconds" in (root / "lane.log").read_text()


def test_lane_error_preserves_existing_alarm(tmp_path):
    result = run_probe(tmp_path, "error")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "alarm preserved" in result.stdout


if __name__ == "__main__":
    home, scenario = Path(sys.argv[1]), sys.argv[2]
    if scenario == "error":
        signal.alarm(60)
        with pytest.raises(IsADirectoryError):
            stalled_lane(home, scenario)
        assert signal.getitimer(signal.ITIMER_REAL)[0] > 40
        print("alarm preserved")
    else:
        stalled_lane(home, scenario)
