"""Retire one run on Validator exit, an explicit time limit or exact-head required checks."""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from factory_runtime.storage import run_storage_lock

lane_watchdog = importlib.import_module("harness.lane_watchdog")
run_record = importlib.import_module("harness.run_record")

TERMINAL = "lifecycle-terminal.json"
TRACK = "lifecycle-pr.json"
# What was asked of GitHub, from before the asking until the answer is in TRACK.
ASKED = "lifecycle-pr-asked.json"
VALIDATOR_MODE = "validator-mode.json"
GUARD = "startup-guard.json"
GUARD_READY_SECONDS = 60
# How long a stop waits for a run to end by itself, and then for the forced end to be seen.
ASK_SECONDS = 12.0
FORCE_SECONDS = 15.0
PR_URL = re.compile(r"https://github\.com/[^/]+/[^/]+/pull/[1-9][0-9]*")
SHA = re.compile(r"[0-9a-f]{40}")


def store(path: Path, data: dict[str, Any]) -> None:
    """Publish complete observations before consumers act on them."""
    fd, temp = tempfile.mkstemp(prefix=".lifecycle-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


def refuse_terminal(root: Path) -> None:
    if os.path.lexists(root / TERMINAL):
        raise ValueError("this run is retiring or stopped; create a new run")


def restartable_terminal(root: Path) -> dict | None:
    """Check eligibility without reopening anything or spending a dispatch authorization."""
    path = root / TERMINAL
    if not os.path.lexists(path):
        return None
    terminal = run_record.read_json(path)
    supervisor = importlib.import_module("harness.seat_supervisor")
    if (terminal.get("outcome") != "incomplete" or terminal.get("reason") != "validator-exited"
            or terminal.get("teardown") != "stopped" or supervisor.kickoff_validator(root)):
        refuse_terminal(root)
    return terminal


def reopen_incomplete(root: Path) -> bool:
    """Let a resume restart a run stopped only because its own Validator seat exited early.

    A crashed or killed native Validator must not strand the run's work: once teardown is
    verified, the stop record moves aside (kept as evidence) and the run starts again. Every
    other stop stays final: CI green, a deliberate close, a kickoff Validator (its conversation
    holds custody, which a new start cannot rebind) or a teardown still pending.
    Call under the lifecycle lock.
    """
    path = root / TERMINAL
    terminal = restartable_terminal(root)
    if terminal is None:
        return False
    stamp = re.sub(r"[^0-9A-Za-z]", "", str(terminal.get("observed_at", ""))) or "unknown"
    for attempt in range(1000):
        kept = root / f"lifecycle-terminal.reopened-{stamp}{f'-{attempt}' if attempt else ''}.json"
        try:
            os.link(path, kept)  # never overwrites an earlier reopened record
        except FileExistsError:
            continue
        path.unlink()
        return True
    raise ValueError("too many reopened lifecycle records for this run")


def check_validator_mode(root: Path, agent: str, *, required: bool = False) -> bool:
    """Read the existing run-wide adapter pin; absence permits its original creation."""
    path = root / VALIDATOR_MODE
    if not os.path.lexists(path):
        if required:
            raise ValueError("missing retained Validator mode; reconcile the original run")
        return False
    if run_record.read_json(path) != {"agent": agent}:
        raise ValueError("Validator selection differs from the retained run; create a new run")
    return True


def record_validator_mode(root: Path, agent: str) -> None:
    """Pin startup selection under the lifecycle lock without changing task provenance."""
    if not check_validator_mode(root, agent):
        store(root / VALIDATOR_MODE, {"agent": agent})


def validate_check_names(checks: tuple[str, ...]) -> None:
    if any(not re.fullmatch(r"[^/\r\n]*/[^\r\n]+", name) for name in checks):
        raise ValueError("tracked check names must use workflow/check (or /check for a status)")


def track(
    root: Path, url: str, head: str, checks: tuple[str, ...] = (), *,
    preserve_checks: bool = False,
) -> None:
    if not PR_URL.fullmatch(url) or not SHA.fullmatch(head):
        raise ValueError("cannot track a PR without an exact GitHub URL and full candidate SHA")
    validate_check_names(checks)
    with run_storage_lock(root, lifecycle=True):
        refuse_terminal(root)
        if preserve_checks and not checks and (root / TRACK).is_file():
            prior = run_record.read_json(root / TRACK)
            if prior.get("url") == url:
                checks = tuple(prior["expected_checks"])
                validate_check_names(checks)
        store(root / TRACK, {"url": url, "head": head, "expected_checks": sorted(set(checks))})


def green(root: Path) -> dict[str, Any] | None:
    """Use a complete check set on the exact candidate; a merge alone proves nothing."""
    try:
        candidate = run_record.read_json(root / TRACK)
        url, head = candidate["url"], candidate["head"]
        expected = candidate.get("expected_checks", [])
        if not PR_URL.fullmatch(url) or not SHA.fullmatch(head):
            return None
        response = run_record.github_command([
            "pr", "view", url, "--json", "headRefOid,isDraft,mergeStateStatus,state",
        ], timeout=5)
        response.check_returncode()
        pr = json.loads(response.stdout)
        # GitHub can show one successful observed check while a configured check
        # has never appeared. CLEAN is the additional authoritative no-missing-check
        # signal. If a review or other rule keeps it blocked, stay conservative.
        # A completed merge can beat the next poll. An explicit complete set
        # remains authoritative after merge; CLEAN is not available historically.
        def matches(snapshot: dict[str, Any]) -> bool:
            if snapshot.get("headRefOid") != head or snapshot.get("isDraft") is not False:
                return False
            if expected:
                return snapshot.get("state") in ("OPEN", "MERGED")
            return (snapshot.get("state") == "OPEN"
                    and snapshot.get("mergeStateStatus") == "CLEAN")

        if not matches(pr):
            return None
        result = run_record.github_command([
            "pr", "checks", url, *([] if expected else ["--required"]),
            "--json", "name,state,workflow",
        ], timeout=5)
        if expected:
            # gh reports failure/pending if any observed check is so, even an optional one.
            if result.returncode not in {0, 1, 8} or result.stderr:
                return None
        else:
            result.check_returncode()
        checks = json.loads(result.stdout)
        if expected and isinstance(checks, list):
            selected: dict[str, list[dict[str, Any]]] = {name: [] for name in expected}
            for check in checks:
                if not isinstance(check, dict):
                    return None
                name = f"{check.get('workflow') or ''}/{check.get('name')}"
                if name in selected:
                    selected[name].append(check)
            if any(len(rows) != 1 for rows in selected.values()):
                return None
            checks = [row for rows in selected.values() for row in rows]
        if not isinstance(checks, list) or not checks or any(
            not isinstance(check, dict) or not check.get("name") or check.get("state") != "SUCCESS"
            for check in checks
        ):
            return None
        again = run_record.github_command([
            "pr", "view", url, "--json", "headRefOid,isDraft,mergeStateStatus,state",
        ], timeout=5)
        again.check_returncode()
        current = json.loads(again.stdout)
        if not matches(current):
            return None
        return {"pr": candidate, "checks": checks}
    except (OSError, AttributeError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return None


def _alive(identity: dict[str, Any], table: dict[int, dict[str, Any]]) -> bool:
    row = table.get(identity["pid"])
    return bool(row and row["started"] == identity["started"] and not row["state"].startswith("Z"))


def _validator(root: Path) -> dict[str, Any] | None:
    """Only a successfully bound native Validator can supply the exit trigger."""
    try:
        record = run_record.read_json(root / "validator-process.json")
        identity = record["worker"]
        if (record.get("schema") == "factory-worker-process/1"
                and record.get("slot") == "validator"
                and isinstance(identity, dict) and type(identity.get("pid")) is int
                and identity["pid"] > 1 and isinstance(identity.get("started"), str)
                and identity["started"]):
            return identity
    except (OSError, KeyError, ValueError):
        pass
    return None


def _same_validator_generation(root: Path, kickoff: bool, native: dict[str, Any] | None) -> bool:
    """Check the startup identity again under lifecycle custody, never adopt a replacement."""
    if kickoff:
        return True  # external Validator handoff has its own custody protocol
    if native is None:
        return False  # an unbound watcher cannot acquire retirement authority later
    current = _validator(root)
    if current is None:
        raise ValueError("native Validator generation cannot be established")
    return current == native


def _tmux(doc: dict[str, Any], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*run_record.tmux_command(doc), *args], text=True, capture_output=True, timeout=8,
        env={**os.environ, "TMUX_TMPDIR": doc["tmux_tmpdir"]},
    )


def _owned(root: Path, doc: dict[str, Any],
           table: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    owned, unseen = _seen(root, doc, table)
    if unseen:
        raise ValueError("run pane changed during observation")
    return owned


def _seen(root: Path, doc: dict[str, Any],
          table: dict[int, dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """The run's processes in the table, and whether it has a seat the table is too old for."""
    unseen = False
    sessions = _tmux(doc, "list-sessions", "-F", "#{session_name} #{pid}")
    if sessions.returncode:
        if "no server running" in sessions.stderr or "No such file" in sessions.stderr:
            pids: list[int] = []
        else:
            raise ValueError("run socket cannot be observed")
    else:
        rows = sessions.stdout.splitlines()
        if len(rows) != 1:
            raise ValueError("run socket does not contain exactly its own session")
        name, _, server = rows[0].partition(" ")
        if name != root.name or not server.isdigit() or int(server) not in table:
            raise ValueError("run server identity cannot be established")
        server_id = int(server)
        panes = _tmux(doc, "list-panes", "-s", "-t", f"={root.name}", "-F",
                      "#{pane_dead} #{pane_pid}")
        if panes.returncode:
            raise ValueError("run session changed during observation")
        pids = []
        for line in panes.stdout.splitlines():
            dead, _, pid = line.strip().partition(" ")
            if dead == "1":
                continue  # remain-on-exit keeps the pane but may omit its PID.
            if dead != "0" or not pid.isdigit():
                raise ValueError("run pane identity cannot be established")
            pids.append(int(pid))
        unseen = any(pid not in table for pid in pids)
        pids = [pid for pid in pids if pid in table]
        # Capture pipe-pane helpers owned directly by the private server as well as
        # the pane trees, but leave the server itself to exact-session teardown.
        pids.extend(pid for pid, row in table.items() if row["ppid"] == server_id)
    identities = [{"pid": pid, "started": table[pid]["started"]} for pid in pids]
    return lane_watchdog.process_tree(table, identities), unseen


def _close_ended_panes(root: Path, doc: dict[str, Any]) -> None:
    """Close what a finished run left on screen; its session goes with the last pane.

    Killing the session instead could take a seat that opened a moment ago out of sight
    while its process, which may ignore the hang-up, goes on."""
    panes = _tmux(doc, "list-panes", "-s", "-t", f"={root.name}", "-F", "#{pane_dead} #{pane_id}")
    for line in panes.stdout.splitlines():
        ended, _, pane = line.strip().partition(" ")
        if ended == "1":
            _tmux(doc, "kill-pane", "-t", pane)


def _retire(root: Path, doc: dict[str, Any], terminal: dict[str, Any]) -> None:
    """End every process of the run, with force if asking is not enough, and see them gone.

    A seat can open or fork while this looks, so each look signals whatever it finds. All of
    them go by that one look: another before every signal could not keep up with the forks."""
    owned = terminal.get("owned", [])
    begun = time.monotonic()
    asked: set[tuple[int, str]] = set()
    while True:
        forced = time.monotonic() - begun >= ASK_SECONDS
        table = _processes()
        failure: ValueError | None = None
        try:
            seen, unseen = _seen(root, doc, table)
        except ValueError as error:  # a window closed between two looks, or tmux won't say
            seen, unseen, failure = [], True, error
        merged = lane_watchdog.process_tree(table, [*owned, *seen])
        if merged != owned:
            owned = merged
            terminal = {**terminal, "owned": owned}
            store(root / TERMINAL, terminal)
        living = [p for p in owned if _alive(p, table)]
        # tmux may have taken seconds to answer, long enough for a process number to be reused.
        now = _processes() if living else table
        for identity in reversed(living):
            key = (identity["pid"], identity["started"])
            if forced or key not in asked:
                asked.add(key)
                lane_watchdog.signal_identity(
                    identity, signal.SIGKILL if forced else signal.SIGTERM,
                    processes=lambda now=now: now)
        if not living and not unseen:
            if _tmux(doc, "has-session", "-t", f"={root.name}").returncode:
                break
            _close_ended_panes(root, doc)
        if time.monotonic() - begun >= ASK_SECONDS + FORCE_SECONDS:
            raise failure or ValueError("run process exit not verified")
        time.sleep(0.2)
    if terminal["reason"] == "time-limit":
        # A kickoff conversation is external. End its wait without signalling its process.
        importlib.import_module("harness.inbox_wake").stop(root)
    store(root / TERMINAL, {**terminal, "teardown": "stopped"})


def _processes() -> dict[int, dict[str, Any]]:
    table = lane_watchdog.process_snapshot()
    if table is None:
        raise OSError("cannot verify run processes")
    return table


def _live(root: Path, doc: dict[str, Any],
          table: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every process of this run still going, its seats' and its Validator's."""
    owned = _owned(root, doc, table)
    return lane_watchdog.process_tree(table, [*owned, *_live_validator(root, table)])


def _live_validator(root: Path, table: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    identity = _validator(root)
    return [identity] if identity and _alive(identity, table) else []


def stop_unfinished(root: Path, doc: dict[str, Any]) -> None:
    """Stop a run so that it can be resumed. Returns only once nothing of it is left."""
    table = _processes()
    owned, _ = _seen(root, doc, table)
    owned = [*owned, *_live_validator(root, table), *_recorded(root)]
    path = root / TERMINAL
    terminal = run_record.read_json(path) if path.exists() else {
        "reason": "validator-exited", "outcome": "incomplete",
        "observed_at": dt.datetime.now(dt.UTC).isoformat(), "teardown": "pending",
    }
    terminal["owned"] = lane_watchdog.process_tree(table, [*terminal.get("owned", []), *owned])
    store(path, terminal)
    _retire(root, doc, terminal)


def _recorded(root: Path) -> list[dict[str, Any]]:
    """What the run's own records say it ran, for when neither tmux nor a watcher is left.

    Each seat and lane wrote down its two processes. The watcher noted all it ever saw."""
    found = list(importlib.import_module("harness.keeper_prepare").remembered(root))
    for path in (*root.glob("*-process.json"), *root.glob("tmux-lanes/*-process.json")):
        receipt = run_record.read_json(path)
        found += [receipt[key] for key in ("worker", "wrapper") if receipt.get(key)]
    if any(type(p["pid"]) is not int or p["pid"] <= 1 or not isinstance(p["started"], str)
           for p in found):
        raise ValueError("a record of the run's processes cannot be read")
    return [{"pid": p["pid"], "started": p["started"]} for p in found]


def claim_ending(root: Path) -> bool:
    """A keeper confirms its runs before its claim ends. This one has gone quiet too long."""
    keeper = importlib.import_module("harness.keeper_prepare")
    return keeper.claim_ending(root, time.time())


def claimed(root: Path) -> bool:
    return importlib.import_module("harness.keeper_prepare").claimed(root)


def _terminal_trigger(
    root: Path, doc: dict[str, Any], kickoff: bool, native: dict[str, Any] | None,
    table: dict[int, dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """What ends this run now: its time limit, else its Validator. Call under lifecycle custody."""
    if run_record.seconds_left(doc) == 0:
        return "time-limit", {"deadline_at": doc["deadline_at"]}
    return _validator_terminal(root, kickoff, native, table)


def _validator_terminal(
    root: Path, kickoff: bool, native: dict[str, Any] | None,
    table: dict[int, dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """Call under lifecycle custody so a handoff cannot race a terminal decision."""
    if not kickoff:
        # This watcher stops the run first, even with no keeper running, and leaves it resumable.
        # A Validator whose seat this watcher is handing on has not left the run.
        moving = importlib.import_module("harness.seat_takeover").under_way(root, "validator")
        return ("validator-exited", {"validator": native}) if native is not None and (
            not _alive(native, table) and not moving or claim_ending(root)
        ) else None
    inbox = importlib.import_module("harness.inbox_wake")
    if inbox.stopped(root):
        return "validator-closed", {"source": "inbox-wake/stop.json"}
    # Some kickoff conversations are remote or desktop-hosted, with no safe host
    # binding. They use explicit close. Never infer custody from a parent shell.
    supervisor = importlib.import_module("harness.seat_supervisor")
    seats = supervisor.Seats(root.name)
    seats.configure(root)
    try:
        external = seats.external(require_live=False)
        if _alive(external, table) or supervisor.validator_handoff_pending(root, external):
            return None
    except supervisor.SupervisorError:
        return None
    return "validator-exited", {"validator": external}


def _native_dialog_state(value: dict[str, Any]) -> tuple[str, tuple[Any, ...] | None]:
    """Classify the retained native report, without inferring from screen or elapsed time."""
    lane = importlib.import_module("harness.persistent_lane")
    session_id = value.get("session_id")
    if (value.get("transport") != lane.TERMINAL
            or not isinstance(session_id, str) or not session_id.strip()
            or "observed_session_id" in value or value.get("session_started") is not True):
        return "unknown", None
    worker, wrapper = value["worker"], value["wrapper"]
    last = value.get("last_native_event")
    if not isinstance(last, dict):
        return "unknown", None
    at = last.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return "unknown", None
    if not 0 <= at <= 2**63 - 1 or not math.isfinite(at):
        return "unknown", None
    if value.get("phase") != "asking-operator":
        if (last.get("event") in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd")
                or (last.get("event") == "Notification"
                    and value.get("phase") == "waiting-for-input")):
            return "clear", None
        return "unknown", None
    kind = value.get("asking")
    asking = importlib.import_module("harness.native_session").ASKING
    if last.get("event") != "Notification" or kind not in asking:
        return "unknown", None
    identity = (worker["pid"], worker["started"], wrapper["pid"], wrapper["started"],
                value["session_id"], at, kind)
    return "reported", identity


def _coordinator_session_matches(root: Path, value: dict[str, Any],
                                 role: str = "orchestrator") -> bool:
    """A retained coordinator marker, when present, must bind this report exactly."""
    retained = run_record._coordinator_session(root, role)
    return retained is None or retained == value.get("session_id")


def _native_asking(root: Path, role: str = "orchestrator") -> tuple[str, tuple[Any, ...] | None]:
    """Observe only a currently owned native report; unknown is not a clear or a blocker."""
    try:
        lane = importlib.import_module("harness.persistent_lane")
        value = lane.inspect(root, role)
        if not _coordinator_session_matches(root, value, role):
            return "unknown", None
        return _native_dialog_state(value)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError,
            subprocess.SubprocessError):
        return "unknown", None


def _native_report_current(root: Path, report: tuple[Any, ...]) -> bool:
    """Recheck immutable retained generation/report under publication custody.

    The preceding inspect proved process liveness and ownership. This last read
    checks the exact records were not replaced; it does not run ps under the lock.
    """
    try:
        lane = importlib.import_module("harness.persistent_lane")
        path = lane.state_path(root, "orchestrator")
        value = lane.read(path)
        receipt = lane.read(path.parent / "orchestrator-process.json")
        return (value.get("root") == str(root.resolve())
                and value.get("schema") in lane.SCHEMAS
                and value.get("slot") == "orchestrator"
                and receipt.get("schema") == "factory-worker-process/1"
                and receipt.get("slot") == "orchestrator"
                and receipt.get("status") == "running"
                and all(value[key] == receipt[key] for key in ("worker", "wrapper"))
                and _coordinator_session_matches(root, value)
                and _native_dialog_state(value) == ("reported", report))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError):
        return False


def _screen_generation(
    doc: dict[str, Any], target: str, role: str = "orchestrator",
) -> tuple[str, str, str, str, int, int] | None:
    shown = _tmux(doc, "display-message", "-p", "-t", target,
                  "#{session_id}\t#{window_id}\t#{pane_id}\t#{pane_pid}\t#{pane_width}"
                  "\t#{session_name}\t#{window_name}")
    fields = shown.stdout.rstrip("\r\n").split("\t")
    # tmux may resolve a missing named window to the active window instead of
    # rejecting the request. Verify the actual resolved session and window.
    if (shown.returncode or len(fields) != 7 or not re.fullmatch(r"\$[0-9]+", fields[0])
            or not re.fullmatch(r"@[0-9]+", fields[1]) or not re.fullmatch(r"%[0-9]+", fields[2])
            or not all(item.isdigit() for item in fields[3:5]) or int(fields[3]) <= 1
            or fields[6] != role or target != f"={fields[5]}:={fields[6]}"):
        return None
    return (str(doc["tmux_socket"]), fields[0], fields[1], fields[2],
            int(fields[3]), int(fields[4]))


def _orchestrator_watch(root: Path, doc: dict[str, Any], state: dict[str, Any]) -> None:
    """Report exits, current native questions and unverified screen indications separately.

    Two equal screen observations establish only an appearance, not that the agent is
    waiting or a human must approve anything. The existing native receipt owns that fact.
    """
    if importlib.import_module("harness.inbox_wake").stopped(root):
        return
    def publish(text: str, report: tuple[Any, ...] | None = None) -> bool:
        publisher = state.get("publish")
        if publisher is not None:
            return publisher(text, report)
        if report is not None and not _native_report_current(root, report):
            return False
        _tell(root, doc, text)
        return True

    run = root.name
    command = run_record.operator_command("resume", run, root.parent, "--seat", "orchestrator")
    restart = f"`{command}`"
    attach = f"`{run_record.operator_command('attach', run, root.parent)}`"
    exits = root / "orchestrator-exits.jsonl"
    try:
        size = exits.stat().st_size
    except OSError:
        size = 0
    if size > state["exits"]:
        with exits.open("rb") as stream:
            stream.seek(state["exits"])
            fresh = stream.read(size - state["exits"])
        codes = []
        for line in fresh.splitlines():
            try:
                codes.append(json.loads(line).get("rc"))
            except (ValueError, AttributeError):
                pass
        rc = f" (exit {codes[-1]})" if codes else ""
        if publish(
            f"FACTORY_SEAT_EXITED (from host): run {run}'s Orchestrator ended{rc} before the "
            "run finished, so nothing oversees the lanes, which keep working. Start it again "
            f"in the run's session with {restart}; it rereads its inbox and the run's records."
        ):
            state["exits"] = size  # only once told; a failed write is retried
    coverage, report = _native_asking(root)
    reported_kind = None
    if coverage == "reported" and report is not None:
        if state.get("native_told") != report and publish(
                f"FACTORY_SEAT_DIALOG (from host): run {run}'s Orchestrator's provider "
                f"reported an operator question ({report[-1]}). Inspect its window "
                f"({attach}, window orchestrator) "
                "for its current state; nothing here answers it.", report):
            state["native_told"] = report
        if state.get("native_told") == report:
            reported_kind = report[-1]
        # A retained native report is only the last reported question. A
        # later screen can show a distinct possible condition without a new
        # native event. Never suppress that observation.
    elif coverage == "clear":
        state["native_told"] = None

    # A failed capture breaks confirmation without clearing a notice already sent.
    previous_question = state.pop("question_seen", None)
    target = f"={run}:=orchestrator"
    try:
        generation = _screen_generation(doc, target)
        if generation is None:
            state["dialog_seen"] = None
            return  # unknown, not a clear
        # Capture the observed pane, then check it is still the target. Do not
        # join observations from successive panes even if their text is identical.
        shown = _tmux(doc, "capture-pane", "-pJ", "-t", generation[3], "-S", "-60")
        after = _screen_generation(doc, target)
        if shown.returncode != 0 or after != generation:
            state["dialog_seen"] = None
            return
    except (OSError, ValueError, subprocess.SubprocessError):
        state["dialog_seen"] = None  # failed observation breaks consecutiveness
        return
    # Width is presentation, not identity. A resize alone does not start an episode.
    identity = generation[:-1]
    if state.get("screen_generation") != identity:
        state.update(screen_generation=identity, dialog_seen=None, dialog_told=None,
                     screen_covered=None, question_told=None)
        previous_question = None
    dialog = lane_watchdog.LaneWatch._dialog(shown.stdout, generation[-1]) or {}
    question = dialog.get("digest") if "open_question" in dialog.get("kinds", []) else None
    state["question_seen"] = question
    if state.get("question_told") != question:
        state["question_told"] = None
        if question and previous_question == question and publish(
                f"FACTORY_SEAT_DIALOG_POSSIBLE (from host): run {run}'s Orchestrator "
                "shows an open question (open_question). The agent may still be working. "
                f"Inspect its window ({attach}, window orchestrator). "
                "Nothing here answers it."):
            state["question_told"] = question
    raw_kinds = [kind for kind in dialog.get("kinds", [])
                 if kind in (*lane_watchdog.HELD_DIALOGS, "usage_limit")]
    digest = dialog.get("digest")
    screen = hashlib.sha256(shown.stdout.encode()).hexdigest()
    key = (digest, screen) if raw_kinds else None
    seen, state["dialog_seen"] = state.get("dialog_seen"), key
    if key is None:
        state["dialog_told"] = None
        state["screen_covered"] = None
        return
    # A native notice covers its own observed screen kind for this episode.
    # Native read failures do not erase a prior confirmation or a screen notice.
    # Other dialog kinds remain independently eligible for uncertain reporting.
    covered_digest, covered = state.get("screen_covered") or (None, ())
    if covered_digest != digest:
        # A different raw dialog ends the previous episode, even if the
        # new one is covered by a native report and has nothing to publish.
        state["dialog_told"] = None
        covered = set()
    else:
        covered = set(covered)
    if reported_kind in raw_kinds:
        covered.add(reported_kind)
    state["screen_covered"] = (digest, tuple(sorted(covered)))
    kinds = [kind for kind in raw_kinds if kind not in covered]
    if kinds and seen == key and state.get("dialog_told") != digest and publish(
            f"FACTORY_SEAT_DIALOG_POSSIBLE (from host): run {run}'s Orchestrator screen "
            f"resembles a possible dialog or usage limit ({', '.join(kinds)}); whether the "
            "agent is blocked or asking the human is unverified. If needed, inspect its "
            f"window ({attach}, window orchestrator). "
            "Nothing here answers a prompt."):
        state["dialog_told"] = digest


def _seat_screen(root: Path, doc: dict[str, Any], role: str) -> tuple[tuple[Any, ...], str] | None:
    """The seat's window generation and what it shows now, or None when that is not known."""
    target = f"={root.name}:={role}"
    generation = _screen_generation(doc, target, role)
    if generation is None:
        return None
    # Capture the observed pane, then check that it is still the seat's.
    shown = _tmux(doc, "capture-pane", "-pJ", "-t", generation[3], "-S", "-60")
    if shown.returncode or _screen_generation(doc, target, role) != generation:
        return None
    return generation, shown.stdout


def _limit_watch(root: Path, doc: dict[str, Any], kickoff: bool, limits: dict[str, Any],
                 state: dict[str, Any]) -> str:
    """Tell both coordinators and the person when one of them seems to have used up its plan,
    and carry on a handoff one of them asked for (seat_takeover.py, docs/NEXT-BEST.md).

    A screen is not proof, so nothing here ends or moves a seat by itself. A Validator that is
    the conversation the run was started from is its owner's: nothing here sees it. Returns
    what became of an open handoff at this check, or an empty string."""
    if importlib.import_module("harness.inbox_wake").stopped(root):
        return ""
    next_best = importlib.import_module("harness.next_best")
    takeover = importlib.import_module("harness.seat_takeover")
    for role in ("orchestrator",) if kickoff else ("orchestrator", "validator"):
        log = root / f"{role}-lane.log"
        seat = limits.setdefault(role, {"limit": {}, "life": None})
        limit = next_best.Limit(seat["limit"])
        seen = _seat_screen(root, doc, role)
        life = seen[0][:-1] if seen else None
        if seen is None:
            limit.unknown()  # neither a limit nor the end of one
            takeover.standing(root, role, "")
            continue
        if seat["life"] != life:
            # The log is one file for every life of the seat: what an earlier one ended at is
            # past. A watcher that is new to a life it finds running reads the screen alone.
            seat.update(life=life, log=_size(log))
            limit.state.clear()
        notice = (next_best.at_limit(seen[1])
                  or lane_watchdog._log_limit({"lane_log": log}, seat["log"]))
        own = takeover.selection(root, role) if notice else {"agent": "", "model": ""}
        meaning = limit.see(
            notice, hashlib.sha256(seen[1].encode()).hexdigest(),
            bool(notice) and next_best.overage_approved(root, own), time.monotonic())
        takeover.standing(root, role, limit.standing(time.monotonic()))
        if notice is None or not meaning or takeover.under_way(root):
            continue
        who = f"the {role} ({next_best.spoken(own)})"
        if meaning == "paid":
            text = (f"{who} shows its plan's usage limit. Paid use past the plan is approved for "
                    "this model, so it keeps its seat; do not stop the work for it. What the "
                    "provider has charged is unknown here: look into the spend and tell the "
                    "human. You are told again if the limit still stands in a few minutes.")
        else:
            left = takeover.following(root, role, [own])
            command = run_record.operator_command(
                "hand-on", root.name, root.parent, "--slot", role)
            if why := takeover.held(root, doc, role):
                way_on = f"Its seat is not handed on ({why}), so it waits for the limit to reset."
            elif left:
                way_on = ("Look at its window. If it has really stopped there, hand its seat on "
                          f"now, without waiting for the reset and without asking: `{command}`. "
                          f"{next_best.spoken(left[0])} takes it over, even if it already holds "
                          "another role. If it is working, do nothing.")
            else:
                way_on = ("No other model is left to take its seat over, so it waits for the "
                          "limit to reset. The work goes on sooner with another model named in "
                          "[[next_best]] or paid use approved in [overage], and the run resumed "
                          "(docs/NEXT-BEST.md).")
            text = (f"{who} seems to have used up its plan. Its own output ends at: "
                    f"{notice[0][:300]!r}. That is what the screen or log says, not a report from "
                    f"the provider, so it keeps its seat. {way_on}")
        _tell_both(root, doc, f"FACTORY_SEAT_LIMIT (from host): {text}")
        limit.said(meaning)
        if meaning == "possible":
            _notify(f"Run {root.name}: {text}")

    def look(role: str) -> tuple[str, str, str, int] | None:
        """The seat as it is at this moment, against the limit this watcher has seen stand."""
        seat, seen = limits.get(role, {}), _seat_screen(root, doc, role)
        if seen is None or not seat or seen[0][:-1] != seat["life"]:
            return None
        notice = (next_best.at_limit(seen[1])
                  or lane_watchdog._log_limit({"lane_log": root / f"{role}-lane.log"},
                                              seat["log"]))
        stand = next_best.Limit(seat["limit"]).standing(time.monotonic())
        if (notice is None or not stand
                or seat["limit"].get("screen") != hashlib.sha256(seen[1].encode()).hexdigest()):
            return None
        return stand, notice[0], seen[0][2], seen[0][4]

    if not takeover.under_way(root):
        return ""
    phase: str = takeover.carry_on(root, doc, look)
    ended = takeover.handoff(root)
    if phase == "refused" and ended.get("observed") is False:
        next_best.Limit(limits[ended["role"]]["limit"]).asked_too_early()
    # An exit this watcher caused is not news to the Validator.
    state["exits"] = _size(root / "orchestrator-exits.jsonl")
    return phase


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _tell_both(root: Path, doc: dict[str, Any], text: str) -> None:
    for role in ("validator", "orchestrator"):
        run_record.message(root, role, "host", text, log=doc.get("log") or os.devnull,
                           wait_s=run_record.SUPERVISOR_WAIT_S)


def _tell(root: Path, doc: dict[str, Any], text: str) -> None:
    # Bounded like the lane watchdog's notices: a held inbox lock never stalls this watcher.
    run_record.message(root, "validator", "host", text, log=doc.get("log") or os.devnull,
                       wait_s=run_record.SUPERVISOR_WAIT_S)


#: How long Validator inbox events may sit with no wait running before the human is told, and
#: how often again while that lasts. Longer than a Validator's usual action between waits.
UNATTENDED_S = 15 * 60
UNATTENDED_AGAIN_S = 60 * 60


def _kickoff_unattended(root: Path, state: dict[str, Any], *, final: bool = False) -> None:
    """Tell the human when a kickoff Validator leaves inbox records unhanded for long.

    Nothing can wake a conversation outside the run: it hears of a lane's turn end, question
    or stall only through its own dispatcher wait, which records what it handed back
    (inbox_wake.hand_off). When its turn ends with no wait running, notices sit unread
    (PLAT-5399, 2026-12-17: a Tester idle two hours). Pending work is what no wait has handed
    back, durable across this watcher's restarts and a wait that ends before delivering. The
    person who owns the conversation is the only one who can continue it: a desktop notice."""
    inbox = importlib.import_module("harness.inbox_wake")
    if inbox.stopped(root):
        return
    pending = inbox.unhanded(root, "validator")
    if not pending:
        state.update(since=None, told=None)
        return
    now = time.monotonic()
    since = state["since"] = state.get("since") or now
    # The watcher's last check, its run gone, cannot wait out the delay.
    if not final and (now - since < UNATTENDED_S or (
            state.get("told") is not None and now - state["told"] < UNATTENDED_AGAIN_S)):
        return
    state["told"] = now
    minutes = int((now - since) // 60)
    text = (f"Run {root.name}: {pending} Validator inbox event(s) waiting "
            f"{minutes} min, and your Validator conversation has not received them. "
            "Ask it to continue the run.")
    print(f"lifecycle: FACTORY_VALIDATOR_UNATTENDED {text}", flush=True)
    _notify(text)


def _notify(text: str) -> None:
    """A desktop notice, best effort: the lifecycle log line above is the record."""
    if sys.platform == "darwin":
        # argv, never interpolation, so the text cannot become AppleScript.
        command = ["/usr/bin/osascript", "-e", "on run argv", "-e",
                   "display notification (item 1 of argv) with title \"Factory\"",
                   "-e", "end run", text]
    elif shutil.which("notify-send"):
        command = ["notify-send", "Factory", text]
    else:
        return
    try:  # never waited for: a hung desktop service must not hold up teardown checks
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def _finish(root: Path, doc: dict[str, Any], reason: str, evidence: dict[str, Any],
            outcome: str, observed: list[dict[str, Any]],
            table: dict[int, dict[str, Any]]) -> None:
    """Record one terminal decision, then retire the run. Call under lifecycle custody."""
    terminal = {
        "reason": reason, "observed_at": dt.datetime.now(dt.UTC).isoformat(),
        "outcome": outcome,
        "evidence": evidence, "owned": lane_watchdog.process_tree(
            table, [*observed, *_owned(root, doc, table)],
        ),
        "teardown": "pending",
    }
    store(root / TERMINAL, terminal)
    _retire(root, doc, terminal)


def _await_deadline(root: Path, doc: dict[str, Any], interval: float) -> None:
    """Hold only the time limit of a kickoff run with no session left to watch.

    Its external Validator may still be waiting on the inbox, and nothing else would end that
    wait. A resumed run has its own watcher; both decide under one lock, so either may finish.
    """
    while (root / "harness.json").is_file():
        try:
            if os.path.lexists(root / TERMINAL) or run_record.seconds_left(doc) == 0:
                with run_storage_lock(root, lifecycle=True):
                    if os.path.lexists(root / TERMINAL):
                        terminal = run_record.read_json(root / TERMINAL)
                        if terminal["teardown"] != "stopped":
                            _retire(root, doc, terminal)
                        return
                    table = lane_watchdog.process_snapshot()
                    if table is None:
                        raise ValueError("run process state cannot be verified")
                    # No session was seen, and a process can outlive one: go by the records.
                    _finish(root, doc, "time-limit", {"deadline_at": doc["deadline_at"]},
                            "incomplete", _recorded(root), table)
                    return
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(f"lifecycle: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        time.sleep(interval)


def watch(root: Path, *, interval: float = 5.0, ci_interval: float = 60.0) -> None:
    root, doc = run_record.load(root.parent, root.name)
    # Read the startup binding once. A replaced/reused process never becomes this Validator.
    validator = _validator(root)
    supervisor = importlib.import_module("harness.seat_supervisor")
    kickoff = supervisor.kickoff_validator(root)
    observed: list[dict[str, Any]] = []
    noted: list[dict[str, Any]] = []
    seen = told = False
    unattended: dict[str, Any] = {}
    orchestrator: dict[str, Any] = {"exits": _size(root / "orchestrator-exits.jsonl")}
    limits: dict[str, Any] = {}

    def own_generation() -> bool:
        """Whether this watcher still answers for the run. While it hands the Validator's seat
        on, that seat is empty or new by this watcher's own hand (seat_takeover.py)."""
        takeover = importlib.import_module("harness.seat_takeover")
        return takeover.under_way(root, "validator") or _same_validator_generation(
            root, kickoff, validator)

    def publish(text: str, report: tuple[Any, ...] | None) -> bool:
        # The read-only observation can take time. Hold custody only at
        # publication, where replacement startup cannot race a confirmed notice.
        with run_storage_lock(root, lifecycle=True):
            if not own_generation():
                return False
            if report is not None and not _native_report_current(root, report):
                return False
            _tell(root, doc, text)
            return True

    orchestrator["publish"] = publish
    next_ci = 0.0
    while True:
        try:
            if (root / TERMINAL).exists():
                with run_storage_lock(root, lifecycle=True):
                    terminal = run_record.read_json(root / TERMINAL)
                    if terminal["teardown"] != "stopped":
                        if not own_generation():
                            return
                        if (not kickoff and terminal.get("reason") == "validator-exited"
                                and terminal.get("evidence", {}).get("validator") != validator):
                            raise ValueError("terminal belongs to another Validator generation")
                        _retire(root, doc, terminal)
                    return
            # The run's tmux session going away while the run is unfinished stops every seat
            # and lane at once, and nothing writes to any inbox (some processes may outlive it).
            # A kickoff Validator lives outside the run and would never hear of it: tell it once.
            session = _tmux(doc, "has-session", "-t", f"={root.name}")
            if session.returncode == 0:
                seen = True
                try:
                    _orchestrator_watch(root, doc, orchestrator)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    # Retried at the next check; never in the way of retiring the run below.
                    print(f"lifecycle: orchestrator notice not written: {error}",
                          file=sys.stderr, flush=True)
                try:
                    if (_limit_watch(root, doc, kickoff, limits, orchestrator) == "unresolved"
                            and not kickoff):
                        # A Validator this watcher failed to start is still its own to answer
                        # for: the run is stopped below like any whose Validator ended.
                        validator = _validator(root)
                except BlockingIOError:
                    pass  # another operation holds the run: the next check
                except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                    print(f"lifecycle: a seat at its usage limit: {error}", file=sys.stderr,
                          flush=True)
            elif seen and not told and any(sign in session.stderr for sign in (
                    "no server running", "can't find session", "error connecting")):
                told = True
                run_record.message(root, "validator", "host", (
                    f"FACTORY_RUN_STOPPED (from host): run {root.name}'s tmux session is gone "
                    "before the run finished, so no lane or Orchestrator is working on it. "
                    "Restart it with "
                    f"`{run_record.operator_command('resume', root.name, root.parent)}`."),
                    log=doc.get("log") or os.devnull)
            table = lane_watchdog.process_snapshot()
            if table is not None:
                current = _owned(root, doc, table)
                if not current and not observed and validator is None:
                    if kickoff:
                        try:
                            _kickoff_unattended(root, unattended, final=True)
                        except (OSError, ValueError) as error:
                            print(f"lifecycle: unattended check: {error}", file=sys.stderr,
                                  flush=True)
                        if "deadline_at" in doc:
                            _await_deadline(root, doc, interval)
                    return
                observed = lane_watchdog.process_tree(
                    table, [p for p in observed if _alive(p, table)] + current,
                )
                if observed != noted and claimed(root):
                    importlib.import_module("harness.keeper_prepare").remember(root, observed)
                    noted = observed
                if kickoff:
                    try:
                        _kickoff_unattended(root, unattended)
                    except (OSError, ValueError) as error:
                        print(f"lifecycle: unattended check: {error}", file=sys.stderr,
                              flush=True)
                with run_storage_lock(root, lifecycle=True):
                    if not own_generation():
                        return
                    finishing = _terminal_trigger(root, doc, kickoff, validator, table)
                ci_evidence = None
                if finishing is None and time.monotonic() >= next_ci and (root / TRACK).is_file():
                    ci_evidence = green(root)
                    next_ci = time.monotonic() + ci_interval
                if finishing is not None or ci_evidence is not None:
                    with run_storage_lock(root, lifecycle=True):
                        # Startup holds this same lock through replacement
                        # registration. An old watcher may not retire its successors.
                        if not own_generation():
                            return
                        if os.path.lexists(root / TERMINAL):
                            continue
                        table = lane_watchdog.process_snapshot()
                        if table is None:
                            continue
                        finishing = _terminal_trigger(root, doc, kickoff, validator, table)
                        if finishing is not None:
                            reason, evidence = finishing
                            outcome = "incomplete"
                        elif ci_evidence is not None and (
                            run_record.read_json(root / TRACK) == ci_evidence["pr"]
                        ):
                            reason, evidence = "required-checks-green", ci_evidence
                            outcome = "ci-green"
                        else:
                            continue
                        _finish(root, doc, reason, evidence, outcome, observed, table)
                        return
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            # Status stays pending. An observation failure never turns into success.
            if not (root / "harness.json").is_file():
                return  # Its full archive/removal completed before this watcher.
            print(f"lifecycle: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        time.sleep(interval)



class StartupGuard:
    """The starter's side of the process that watches a keeper's run from before its first seat.

    A keeper can be killed, or hang, between opening a seat and handing the run to a watcher.
    Its claim then lapses and another machine starts the same task. So the watcher comes first:
    no seat opens until it has answered, and it becomes the run's ordinary watcher at the end."""

    def __init__(self, root: Path, spawn: Any) -> None:
        # The newest start owns the run. An earlier start's guard sees this and leaves.
        token = secrets.token_hex(16)
        store(root / GUARD, {"token": token})
        self.channel, theirs = socket.socketpair()
        with theirs:
            self.process = spawn(["--guard", str(theirs.fileno()), str(os.getpid()), token],
                                 pass_fds=(theirs.fileno(),))
        self.channel.settimeout(GUARD_READY_SECONDS)
        try:
            ready = self.channel.recv(1)
        except OSError:
            ready = b""
        if not ready:
            self.close()
            raise ValueError("the run's watcher did not start; nothing was started")

    def check(self) -> None:
        if self.process.poll() is not None:
            raise ValueError("the run's watcher ended during startup")

    def hand_over(self) -> None:
        self.channel.sendall(b"w")

    def close(self) -> None:
        self.channel.close()


def guard(root: Path, channel: socket.socket, starter: int, token: str,
          *, interval: float = 0.5) -> None:
    """Watch a start from outside it, then the run. Stop what it opened if it dies or overstays."""
    root, doc = run_record.load(root.parent, root.name)
    channel.sendall(b"r")
    starting = True  # the starter holds the run's locks for exactly this long
    swept = False
    said = ""
    while True:
        try:
            if starting and select.select([channel], [], [], interval)[0]:
                word = channel.recv(1)
                if word and not swept and not claim_ending(root):
                    watch(root)
                    return
                starting = starting and bool(word)
            elif not starting:
                time.sleep(interval)
            if not (root / "harness.json").is_file() or (
                    run_record.read_json(root / GUARD)["token"] != token):
                return
            orphaned = os.getppid() != starter
            ending = claim_ending(root)
            if orphaned or ending:
                if _live(root, doc, _processes()):
                    swept = True
                    _sweep(root, doc, token, waiting=not starting or orphaned)
                # A tmux command its starter left behind can still open a seat. Keep looking
                # until the claim ends, and for as long as the starter is in there.
                elif ending and (orphaned or not starting):
                    return
            elif not starting and (root / TERMINAL).exists() and (
                    run_record.read_json(root / TERMINAL)["teardown"] == "stopped"):
                return  # the start failed and its keeper stopped what it had opened
        except (OSError, ValueError, KeyError, RuntimeError,
                subprocess.SubprocessError) as error:
            # It never gives up, so it says each thing once.
            if said != (said := f"lifecycle: startup guard: {type(error).__name__}: {error}"):
                print(said, file=sys.stderr, flush=True)
            time.sleep(interval)


def _sweep(root: Path, doc: dict[str, Any], token: str, *, waiting: bool) -> None:
    if not waiting:
        # The starter still holds the locks, so no other start can be under way, and a
        # starter that hangs would hold them for ever.
        stop_unfinished(root, doc)
        return
    with run_storage_lock(root, lifecycle=True):
        if run_record.read_json(root / GUARD)["token"] == token:
            stop_unfinished(root, doc)


if __name__ == "__main__":
    if sys.argv[1] == "--guard":
        guard(Path(sys.argv[5]), socket.socket(fileno=int(sys.argv[2])), int(sys.argv[3]),
              sys.argv[4])
    else:
        watch(Path(sys.argv[1]))
