"""Give a coordinator's seat to the next best model when its own has used up its plan.

The Orchestrator and the Validator have nobody above them to start them again, so the run's
host watcher does it (run_lifecycle.py): it sees the limit stand, names the next choice
(next_best.py), stops the seat's own processes and starts the seat again on that choice with a
new conversation. The run's records, both inboxes, the lanes and the other seat are untouched.

The new choice is judged by the run rules and its CLI is found before anything is stopped. A
Validator that is the conversation which started the run is the operator's own and is never
switched, and a run admitted through Dash keeps the selection it was admitted with: both are
told instead.
"""

from __future__ import annotations

import importlib
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from factory_runtime.storage import run_storage_lock
from harness import lane_watchdog, model_settings, next_best, run_record

#: How long a seat is given to end on its own before it is ended, and then to be seen gone.
ASK_S, FORCE_S = 10.0, 10.0


class NoneLeft(ValueError):
    """Every choice that could hold the seat has used up its plan, or was refused."""


def _tmux(doc: dict[str, Any], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*run_record.tmux_command(doc), *args], text=True, capture_output=True, timeout=8,
        env={**os.environ, "TMUX_TMPDIR": doc["tmux_tmpdir"]},
    )


def _table() -> dict[int, dict[str, Any]]:
    table = lane_watchdog.process_snapshot()
    if table is None:
        raise OSError("the process table could not be read; the seat was left as it is")
    return table


def _stop(root: Path, doc: dict[str, Any], role: str, window: str, pane_pid: int) -> None:
    """End this seat's own processes and its window, and nothing else of the run."""
    table = _table()
    receipt = run_record.read_json(root / f"{role}-process.json")
    roots = [{"pid": row["pid"], "started": row["started"]}
             for row in (receipt.get("worker"), receipt.get("wrapper")) if row]
    if pane_pid in table:
        roots.append({"pid": pane_pid, "started": table[pane_pid]["started"]})
    begun, asked = time.monotonic(), False
    while True:
        table = _table()
        roots = lane_watchdog.process_tree(table, roots)
        living = [row for row in roots if row["pid"] in table
                  and table[row["pid"]]["started"] == row["started"]
                  and not table[row["pid"]]["state"].startswith("Z")]
        waited = time.monotonic() - begun
        if not living:
            break
        if waited >= ASK_S + FORCE_S:
            raise OSError(f"the {role} could not be stopped; its seat was not replaced")
        if waited >= ASK_S or not asked:
            for row in reversed(living):
                lane_watchdog.signal_identity(
                    row, signal.SIGKILL if waited >= ASK_S else signal.SIGTERM)
            asked = True
        time.sleep(0.2)
    _tmux(doc, "kill-window", "-t", window)  # already gone unless the pane outlives its program


def _set_aside(root: Path, role: str) -> None:
    """Keep the ended conversation's records under another name: the next one starts its own."""
    stamp = time.time_ns()
    for path in (root / f"{role}-session-id", root / f"{role}-persistent.json",
                 root / role / "initial-prompt.txt"):
        if os.path.lexists(path):
            path.rename(path.with_name(f"{path.name}.used-up-{stamp}"))


def _choose(root: Path, doc: dict[str, Any], role: str) -> next_best.Choice:
    refused = []
    agent_bin, _ = run_record.retained_agent_bin(doc)
    for choice in next_best.remaining(root, next_best.listed(role, next_best.environment(root))):
        try:
            decision = run_record._coordinator_policy(root, doc, role, choice)
            del decision  # a refusal is an error; a warning is printed when the seat starts
            program = model_settings.resident_program(choice["agent"], choice["model"])
            run_record._coordinator_executable(role, program, agent_bin, doc)
        except (OSError, ValueError) as error:
            refused.append(f"{next_best.spoken(choice)}: {error}")
            continue
        return choice
    raise NoneLeft("; ".join(refused) or "every other choice has used up its plan too")


def selection(root: Path, role: str) -> next_best.Choice:
    """What the seat runs on now."""
    return (run_record._started_selection(root, role)
            or run_record._coordinator_choices(root)[role])


def take_over(root: Path, doc: dict[str, Any], role: str, shown: str, window: str,
              pane_pid: int) -> next_best.Choice:
    """Replace the seat and return what it runs on now. Raises NoneLeft, with the seat left as
    it is, when nothing can take it over."""
    if run_record._dash_required(root, doc):
        raise NoneLeft("this run was admitted through Dash with the model it has")
    with run_storage_lock(root), run_storage_lock(root, lifecycle=True):
        lifecycle = importlib.import_module("harness.run_lifecycle")
        lifecycle.refuse_terminal(root)
        before = selection(root, role)
        if not any(next_best.same(before, row) for row in next_best.used_up(root)):
            next_best.record(root, role, before, shown)
        choice = _choose(root, doc, role)
        _stop(root, doc, role, window, pane_pid)
        next_best.move(root, role, choice)
        if role == "validator":
            lifecycle.store(root / lifecycle.VALIDATOR_MODE, {"agent": choice["agent"]})
        _set_aside(root, role)
        other = "orchestrator" if role == "validator" else "validator"
        told = (f"{next_best.spoken(before)} used up its plan, so {next_best.spoken(choice)} now "
                f"holds the {role}'s seat")
        run_record.message(
            root, role, "host",
            f"FACTORY_SEAT_TAKEN_OVER (from host): {told}. You continue this run from where it "
            f"stands. Read TASK.md, both inboxes, the {role} folder and the lanes' records before "
            "you act, then carry on with what is under way: start nothing again that is already "
            "running or done.", log=doc.get("log") or os.devnull)
        run_record.message(
            root, other, "host",
            f"FACTORY_SEAT_TAKEN_OVER (from host): {told}, in a new conversation. The lanes kept "
            f"working. Tell it in its inbox what you and the last {role} had agreed and had not "
            "written down.", log=doc.get("log") or os.devnull)
        run_record._start_locked(root.parent, root.name, role)
    return choice
