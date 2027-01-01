"""Hand a coordinator's seat to the next best model when its own has used up its plan.

The Orchestrator and the Validator have nobody above them to start them again, so the run's
host watcher does it (run_lifecycle.py), and only when it was asked to with ``hand-on``: a
possible limit on a screen never ends a seat by itself.

The handoff is one durable record, ``seat-handoff.json``, and each step is on it before it is
taken, so a watcher that ends half way is followed by one that carries on:

``asked``     bound to the seat's own process. The watcher looks at the seat again under the
              run's locks: another process, work, or a limit that is gone ends it here, with the
              seat untouched. So does having nobody who can start: the next choice's run rules,
              CLI and model are checked before anything is stopped.
``stopping``  only the recorded processes are ended, and verified gone.
``starting``  the seat is started on the new choice, in a new conversation. A choice that does
              not start gives way to the next one.
``done``, ``refused`` and ``unresolved`` end it, and both coordinators are told. Only
``unresolved`` leaves the seat empty, and the person at the run is told too.

The run's records, both inboxes, the lanes and the other seat are untouched. A Validator that is
the conversation which started the run is the operator's own and is never switched, and a run
admitted through Dash keeps the selection it was admitted with.
"""

from __future__ import annotations

import importlib
import os
import signal
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from factory_runtime.storage import run_storage_lock

lane_watchdog = importlib.import_module("harness.lane_watchdog")
model_settings = importlib.import_module("harness.model_settings")
next_best = importlib.import_module("harness.next_best")
run_record = importlib.import_module("harness.run_record")

Choice = Mapping[str, str]
HANDOFF = "seat-handoff.json"
SCHEMA = "factory-seat-handoff/1"
OPEN = ("asked", "stopping", "starting")
#: How long a seat is given to end on its own before it is ended, and then to be seen gone.
ASK_S, FORCE_S = 10.0, 10.0
#: How long a request waits for a limit that can be confirmed before it lapses.
CONFIRM_WITHIN_S = 10 * 60.0
#: How often a seat's processes are asked to end before the handoff is given up.
STOPS = 3

#: What the watcher sees of the seat now: ``limit`` (with the notice, window and pane process),
#: ``none`` (no limit, or work under it) or ``wait`` (nothing readable, or not long enough yet).
Look = Callable[[str], tuple[str, str, str, int]]


def _lifecycle() -> Any:
    return importlib.import_module("harness.run_lifecycle")


def handoff(root: Path) -> dict[str, Any]:
    """The run's latest handoff, or {}. A record that is not one is never acted on."""
    found = lane_watchdog._load_json(root / HANDOFF)
    worker = found.get("worker")
    if (found.get("schema") != SCHEMA or found.get("role") not in next_best.COORDINATORS
            or not isinstance(worker, dict) or not isinstance(found.get("phase"), str)):
        return {}
    return found


def under_way(root: Path, role: str = "") -> bool:
    found = handoff(root)
    return found.get("phase") in OPEN and role in ("", found["role"])


def _keep(root: Path, row: dict[str, Any], **changes: Any) -> None:
    row.update(changes)
    _lifecycle().store(root / HANDOFF, row)


def _table() -> dict[int, dict[str, Any]]:
    table = lane_watchdog.process_snapshot()
    if table is None:
        raise OSError("the process table could not be read")
    return table


def _living(table: dict[int, dict[str, Any]], row: dict[str, Any]) -> bool:
    return (row["pid"] in table and table[row["pid"]]["started"] == row["started"]
            and not table[row["pid"]]["state"].startswith("Z"))


def _stop(root: Path, doc: dict[str, Any], row: dict[str, Any]) -> None:
    """End the recorded seat's own processes and its window, and nothing else of the run."""
    roots = list(row["processes"])
    begun, asked = time.monotonic(), False
    while True:
        table = _table()
        roots = lane_watchdog.process_tree(table, roots)
        living = [process for process in roots if _living(table, process)]
        waited = time.monotonic() - begun
        if not living:
            break
        if waited >= ASK_S + FORCE_S:
            raise OSError(f"the {row['role']}'s processes did not end")
        if waited >= ASK_S or not asked:
            for process in reversed(living):
                lane_watchdog.signal_identity(
                    process, signal.SIGKILL if waited >= ASK_S else signal.SIGTERM)
            asked = True
        time.sleep(0.2)
    # Already gone unless the pane outlives its program.
    subprocess.run([*run_record.tmux_command(doc), "kill-window", "-t", row["window"]],
                   capture_output=True, timeout=8,
                   env={**os.environ, "TMUX_TMPDIR": doc["tmux_tmpdir"]})


def _set_aside(root: Path, role: str) -> None:
    """Keep the ended conversation's records under another name: the next one starts its own."""
    stamp = time.time_ns()
    for path in (root / f"{role}-session-id", root / f"{role}-persistent.json",
                 root / role / "initial-prompt.txt"):
        if os.path.lexists(path):
            path.rename(path.with_name(f"{path.name}.used-up-{stamp}"))


def _refusal(root: Path, doc: dict[str, Any], role: str, choice: Choice) -> str:
    """Why this choice cannot start in the seat, judged as its start would; empty when it can."""
    agent, model = choice["agent"], choice["model"]
    try:
        run_record._coordinator_policy(root, doc, role, choice)
        agent_bin, custom = run_record.retained_agent_bin(doc)
        program = model_settings.resident_program(agent, model)
        program = run_record._coordinator_executable(role, program, agent_bin, doc)
        if model and agent in {"agy", "cursor-agent"}:
            choices = {**run_record._coordinator_choices(root), role: choice}
            importlib.import_module("harness.lane_agent").verify_native_catalog(
                agent, model, program, cwd=Path(doc["repository"]),
                environ=run_record._coordinator_seat_env(
                    root, doc, run_record.resource_home(), choices, agent, agent_bin, custom))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return str(error) or type(error).__name__
    return ""


def _choose(root: Path, doc: dict[str, Any], role: str, without: list[Choice],
            ) -> tuple[Choice | None, str]:
    """The first choice that can hold the seat now, or None and why each other one cannot."""
    refused = []
    for choice in following(root, role, without):
        why = _refusal(root, doc, role, choice)
        if not why:
            return choice, ""
        refused.append(f"{next_best.spoken(choice)}: {why}")
    return None, "; ".join(refused) or "every other model has used up its plan or is not listed"


def following(root: Path, role: str, without: list[Choice]) -> list[Choice]:
    left = next_best.remaining(root, next_best.listed(root, role))
    return [choice for choice in left if not any(next_best.same(choice, row) for row in without)]


def selection(root: Path, role: str) -> Choice:
    """What the seat runs on now."""
    return (run_record._started_selection(root, role)
            or run_record._coordinator_choices(root)[role])


def held(root: Path, doc: dict[str, Any], role: str) -> str:
    """Why this seat is never handed on, or an empty string."""
    if run_record._dash_required(root, doc):
        return "this run was admitted through Dash with the model it has"
    if role == "validator" and importlib.import_module(
            "harness.seat_supervisor").kickoff_validator(root):
        return ("the Validator is the conversation this run was started from; only the person "
                "who owns it can change its model")
    return ""


def ask(root: Path, doc: dict[str, Any], role: str, by: str) -> str:
    """Put the request on record for the run's watcher, and say what happens next."""
    if why := held(root, doc, role):
        raise ValueError(why)
    with run_storage_lock(root, lifecycle=True):
        _lifecycle().refuse_terminal(root)
        if importlib.import_module("harness.inbox_wake").stopped(root):
            raise ValueError("the run is stopping; its seats are not handed on")
        if under_way(root):
            raise ValueError(f"the {handoff(root)['role']}'s seat is being handed on now; wait "
                             "for what both inboxes are told about it")
        worker = run_record._process_worker(root, role)
        if worker is None:
            raise ValueError(f"the {role} has no running session on record")
        own = selection(root, role)
        left = following(root, role, [own])
        if not left:
            raise ValueError("no other model is left to take the seat over")
        _keep(root, {"schema": SCHEMA, "role": role, "phase": "asked", "worker": worker,
                     "from": own, "by": by, "ts": time.time(), "failed": [], "stops": 0})
    return (f"asked: the run's watcher looks at the {role} again and, if it is still at its usage "
            f"limit, starts the seat on {next_best.spoken(left[0])}. Both inboxes are told how it "
            "ended.")


def _tell(root: Path, doc: dict[str, Any], text: str) -> None:
    _lifecycle()._tell_both(root, doc, f"FACTORY_SEAT_HAND_ON (from host): {text}")
    print(f"lifecycle: {text}", flush=True)


def carry_on(root: Path, doc: dict[str, Any], look: Look) -> str:
    """Take the open handoff as far as it goes now and return its phase, or an empty string when
    there is none. Called at every check of the run's watcher. A run another operation holds is
    left for the next check (BlockingIOError)."""
    if not under_way(root):
        return ""
    with run_storage_lock(root), run_storage_lock(root, lifecycle=True):
        row = handoff(root)
        if row.get("phase") not in OPEN:
            return str(row.get("phase", ""))
        if row["phase"] == "asked":
            _confirm(root, doc, row, look)
        if row["phase"] == "stopping":
            _end(root, doc, row)
        if row["phase"] == "starting":
            _begin(root, doc, row)
        return str(row["phase"])


def _confirm(root: Path, doc: dict[str, Any], row: dict[str, Any], look: Look) -> None:
    role, own = row["role"], row["from"]
    seen, shown, window, pane_pid = look(role)
    table, worker = _table(), run_record._process_worker(root, role)
    why, choice = held(root, doc, role), None
    if importlib.import_module("harness.inbox_wake").stopped(root):
        why = "the run is stopping"
    elif worker != row["worker"] or worker is None or not _living(table, worker):
        why = "it was started again, or ended, since this was asked"
    elif seen == "none":
        why = "it is not at a usage limit now"
    elif seen == "wait":
        if time.time() - float(row["ts"]) < CONFIRM_WITHIN_S:
            return  # the next check looks again
        why = "its usage limit could not be confirmed"
    if not why:
        choice, why = _choose(root, doc, role, [own])
    if choice is None:
        _tell(root, doc, f"the {role} ({next_best.spoken(own)}) keeps its seat: {why}.")
        _keep(root, row, phase="refused", why=why)
        return
    wrapper = run_record.read_json(root / f"{role}-process.json").get("wrapper")
    processes = [row["worker"]]
    if isinstance(wrapper, dict):
        processes.append({key: wrapper[key] for key in ("pid", "started")})
    if pane_pid in table:
        processes.append({"pid": pane_pid, "started": table[pane_pid]["started"]})
    # Written down first: a resumed handoff never comes back here, and a launch that does not
    # know the model is used up could choose it again.
    next_best.record(root, role, own, shown, by=row["by"])
    # From here the seat belongs to the new choice, whatever ends this process: a resume of the
    # whole run starts it there too.
    _keep(root, row, phase="stopping", to=choice, shown=shown, window=window,
          processes=processes)
    next_best.move(root, role, choice)


def _end(root: Path, doc: dict[str, Any], row: dict[str, Any]) -> None:
    try:
        _stop(root, doc, row)
    except (OSError, subprocess.SubprocessError) as error:
        _keep(root, row, stops=row["stops"] + 1)
        if row["stops"] >= STOPS:
            next_best.move(root, row["role"], row["from"])  # the old seat is the one there is
            _unresolved(root, doc, row, f"{error}, so nothing was started in its place")
        return
    _set_aside(root, row["role"])
    _keep(root, row, phase="starting")


def _begin(root: Path, doc: dict[str, Any], row: dict[str, Any]) -> None:
    role, own = row["role"], next_best.spoken(row["from"])
    other = "orchestrator" if role == "validator" else "validator"
    while True:
        worker = run_record._process_worker(root, role)
        if worker is not None and worker != row["worker"] and _living(_table(), worker):
            break  # this step's start, or a person's, is already in the seat
        choice = row["to"]
        next_best.move(root, role, choice)
        if role == "validator":
            _lifecycle().store(root / _lifecycle().VALIDATOR_MODE, {"agent": choice["agent"]})
        if not row.get("briefed"):
            run_record.message(
                root, role, "host",
                f"FACTORY_SEAT_TAKEN_OVER (from host): {own} used up its plan, and you hold the "
                f"{role}'s seat now. You continue this run from where it stands. Read TASK.md, "
                f"both inboxes, the {role} folder and the lanes' records before you act, then "
                "carry on with what is under way: start nothing again that is already running or "
                "done.", log=doc.get("log") or os.devnull)
            _keep(root, row, briefed=True)
        try:
            run_record._start_locked(root.parent, root.name, role)
            break
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            failed = [*row["failed"], {**choice, "why": str(error)[:300]}]
            _keep(root, row, failed=failed)
            _set_aside(root, role)
            following_choice, why = _choose(root, doc, role, [row["from"], *failed])
            if following_choice is None:
                tried = "; ".join(f"{next_best.spoken(one)}: {one['why']}" for one in failed)
                _unresolved(root, doc, row, f"no other model started there ({tried}; {why})")
                return
            _keep(root, row, to=following_choice)
    taken = next_best.spoken(selection(root, role))
    run_record.message(
        root, other, "host",
        f"FACTORY_SEAT_TAKEN_OVER (from host): {own} used up its plan, so {taken} now holds the "
        f"{role}'s seat, in a new conversation. The lanes kept working. Tell it in its inbox what "
        f"you and the last {role} had agreed and had not written down.",
        log=doc.get("log") or os.devnull)
    _keep(root, row, phase="done")
    print(f"lifecycle: the {role} runs on {taken} now", flush=True)


def _unresolved(root: Path, doc: dict[str, Any], row: dict[str, Any], why: str) -> None:
    _keep(root, row, phase="unresolved", why=why)
    seat = ["--seat", "orchestrator"] if row["role"] == "orchestrator" else []
    command = run_record.operator_command("resume", root.name, root.parent, *seat)
    state = ("The lanes keep working. Start it again" if seat else
             "A run without its Validator stops, and keeps its work. Start it again")
    text = (f"the {row['role']}'s seat was not handed on: {why}. {state} with `{command}`, once a "
            "model that can work is named in [[next_best]] (docs/NEXT-BEST.md).")
    _lifecycle()._notify(f"Run {root.name}: {text}")
    try:
        _tell(root, doc, f"{text} Tell the human.")
    except (OSError, ValueError) as error:  # the person has it, and the lifecycle log
        print(f"lifecycle: {text} ({error})", flush=True)


def supersede(root: Path) -> None:
    """A start of the whole run puts every seat back by itself: nothing is left to carry on."""
    row = handoff(root)
    if row.get("phase") in OPEN:
        _keep(root, row, phase="superseded")
