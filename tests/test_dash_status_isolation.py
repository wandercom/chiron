"""Dash status stays local: no network, no process creation, import has no side effects.

Oracle: Dash status contract — importing the module has no side effects, and no
function performs network access or starts a process.
Authority: normative.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tests.dash_status_support import isolated_env, write_run_root

REPO = Path(__file__).resolve().parents[1]


def test_import_has_no_side_effects(tmp_path: Path) -> None:
    # Claim: importing harness.dash_status creates no files and starts no process.
    # Falsifier: import writes a record, reads operator config, or contacts the network.
    home = tmp_path / "home"
    home.mkdir()
    marker = tmp_path / "cwd"
    marker.mkdir()
    env = isolated_env(home)
    env["PYTHONPATH"] = str(REPO)
    probe = (
        "import os, sys\n"
        "before = set(os.listdir('.'))\n"
        "import harness.dash_status as dash_status\n"
        "after = set(os.listdir('.'))\n"
        "assert after == before, (before, after)\n"
        "assert dash_status.SCHEMA == 'factory-dash-status/1'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=marker,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert list(marker.iterdir()) == []


def test_functions_and_commands_run_when_network_and_process_creation_fail(tmp_path: Path) -> None:
    # Claim: with network and process creation made to fail inside the module,
    # every function and command still behaves as specified.
    # Falsifier: task_id, record, status or the CLI open a socket or spawn a helper.
    home = tmp_path / "home"
    home.mkdir()
    root = write_run_root(tmp_path / "run", "dash-run")
    env = isolated_env(home)
    env["PYTHONPATH"] = str(REPO)
    env["DASH_STATUS_ROOT"] = str(root)
    env["DASH_STATUS_SCRIPT"] = str(REPO / "harness" / "dash_status.py")
    probe = r"""
import json, os, socket, subprocess, sys
from pathlib import Path

def boom(*_args, **_kwargs):
    raise RuntimeError("network or process creation attempted")

socket.socket = boom
socket.create_connection = boom
subprocess.Popen = boom
subprocess.run = boom
subprocess.call = boom
subprocess.check_call = boom
subprocess.check_output = boom
os.system = boom
os.popen = boom

import harness.dash_status as dash_status

run, seat = "dash-run", "tester"
assert dash_status.task_id(run, seat)
assert dash_status.creation(run, "validator")["task_id"] == dash_status.task_id(
    run, "validator"
)
assert dash_status.update(run, "validator", "started")["status"] == "in_progress"
assert dash_status.instruction(run, seat)
assert dash_status.scrub("ordinary progress") == "ordinary progress"
root = Path(os.environ["DASH_STATUS_ROOT"])
row = dash_status.record(
    root, "validator", "started", "ordinary progress",
    delivered=False, reason="not-configured",
)
assert row["delivered"] is False
assert dash_status.observe(root, seat, "started")["state"] == "started"
shown = dash_status.status(root)
assert shown[seat]["degraded"] is False
assert shown["validator"]["degraded"] is True

# Drive the script entry in-process so a CLI path cannot hide a spawn.
import runpy
sys.argv = ["dash_status.py", "task-id", "--run", run, "--seat", seat]
try:
    runpy.run_path(str(Path(os.environ["DASH_STATUS_SCRIPT"])), run_name="__main__")
except SystemExit as exited:
    assert exited.code in (0, None)
print(json.dumps({"ok": True, "task_id": dash_status.task_id(run, seat)}))
"""
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["ok"] is True
