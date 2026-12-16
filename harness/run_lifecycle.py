"""Observe exact-head GitHub CI; retire on Validator close or exit, a merged PR, or long idling.

Green CI is a dated observation, not a verdict: the run stays up for late reviews. Only a native
Validator's run can retire for idling after it. A watcher acts only for the start that launched it.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import os
import re
import signal
import stat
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
CI_OBSERVATION = "lifecycle-ci-observation.json"
GENERATION = "lifecycle-watch.json"
VALIDATOR_MODE = "validator-mode.json"
VALIDATOR_EVENTS = "validator-native-events.jsonl"
IDLE_AFTER_GREEN_S = 24 * 3600.0
#: Paths that change only when someone works on the run: messages to either coordinator, the
#: Orchestrator's reviews, the Validator's turn events, validation attempts, PR tracking and
#: each full start, so a resumed run is idle only from its resume (lane records are added in
#: _last_activity). Panes and polling loops are left out: they print while nothing happens.
ACTIVITY = ("validator/inbox.jsonl", "orchestrator/inbox.jsonl", "orchestrator/reports.jsonl",
            VALIDATOR_EVENTS, "validation", TRACK, GENERATION)
#: A lane's records of work: launch and each message it is sent, its turn state and native
#: events (both reported by its own hooks), and its exits. Its watchdog's state is left out.
LANE_ACTIVITY = ("-launch.jsonl", "-turn.json", "-persistent.json", "-native-events.jsonl",
                 "-exits.jsonl")
#: Written by dispatcher.py while a Validator waits in its inbox (harness.dispatcher).
INBOX_WAIT = "validator/inbox-wait.json"
#: Stops a later `factory resume` may reopen: nobody closed the run.
REOPENABLE = ("validator-exited", "idle-after-ci-green")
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


def reopen_incomplete(root: Path) -> bool:
    """Let `factory resume` reopen a run after a native Validator exit or an idle stop.

    A crashed or killed native Validator, or a run retired for idling after green CI, must not
    strand the run's work: once teardown is verified, the stop record moves aside (kept as
    evidence) and the run starts again. Every other stop stays final: an old CI-green stop, a
    merged PR, a deliberate close (including an inbox stop left beside an exit, which would end
    the new start's inbox delivery at once), a kickoff Validator (its conversation holds custody,
    which a new start cannot rebind) or a teardown still pending. Call under the lifecycle lock.
    """
    path = root / TERMINAL
    if not os.path.lexists(path):
        return False
    terminal = run_record.read_json(path)
    supervisor = importlib.import_module("harness.seat_supervisor")
    if (terminal.get("outcome") != "incomplete" or terminal.get("reason") not in REOPENABLE
            or terminal.get("teardown") != "stopped" or supervisor.kickoff_validator(root)
            or importlib.import_module("harness.inbox_wake").stopped(root)):
        refuse_terminal(root)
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


def record_validator_mode(root: Path, agent: str) -> None:
    """Pin startup selection under the lifecycle lock without changing task provenance."""
    path = root / VALIDATOR_MODE
    recorded = {"agent": agent}
    if os.path.lexists(path):
        if run_record.read_json(path) != recorded:
            raise ValueError("Validator selection differs from the retained run; create a new run")
    else:
        store(path, recorded)


def begin_generation(root: Path) -> str:
    """Mark a full start. Call under the lifecycle lock, before the new seats start.

    An earlier start's watcher can outlive a crash; bound to that start's Validator, it would
    read the old one's exit as this run's and retire the fresh seats. Each watcher carries the
    token of the start that launched it and does nothing once a later start has replaced it.
    """
    generation = os.urandom(16).hex()
    store(root / GENERATION, {"generation": generation})
    return generation


def current_generation(root: Path) -> str | None:
    try:
        value = run_record.read_json(root / GENERATION).get("generation")
    except (OSError, ValueError):
        return None
    return value if isinstance(value, str) else None


def retrack(root: Path, url: str, commit: str, remote_head: str) -> bool:
    """Follow a repair push: a provenance check of the tracked PR at its new head tracks it.

    Without this the observation stays bound to the old head. Only the same PR, only the head
    GitHub reports for it, never a stopped run; the expected checks carry forward.
    """
    if remote_head != commit or os.path.lexists(root / TERMINAL):
        return False
    try:
        prior = run_record.read_json(root / TRACK)
    except (OSError, ValueError):
        return False
    if prior.get("url") != url or prior.get("head") == commit:
        return False
    try:
        track(root, url, commit, preserve_checks=True)
    except ValueError:
        return False  # Stopped meanwhile: tracking a retired run would mean nothing.
    return True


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
        try:
            prior = run_record.read_json(root / TRACK)
        except FileNotFoundError:
            prior = {}
        except (OSError, ValueError):
            # An explicit replacement need not inherit unreadable metadata. A body-only
            # edit must instead refuse if it cannot prove which checks to carry forward.
            if preserve_checks and not checks:
                raise
            prior = {}
        if preserve_checks and not checks and prior.get("url") == url:
            checks = tuple(prior["expected_checks"])
            validate_check_names(checks)
        candidate = {"url": url, "head": head, "expected_checks": sorted(set(checks))}
        if candidate != prior:
            # A retained observation is a memo of the currently tracked candidate only.
            # Invalidate it under the same lock before publishing replacement tracking.
            (root / CI_OBSERVATION).unlink(missing_ok=True)
            store(root / TRACK, candidate)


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


def observed_green(root: Path) -> dict[str, Any] | None:
    """Return the last successful observation only for the current tracking record.

    An observation describes checks at a point in time. In particular, it
    does not establish review disposition, current remote state or acceptance.
    """
    try:
        record = run_record.read_json(root / CI_OBSERVATION)
        pr = run_record.read_json(root / TRACK)
        url, head, expected = pr.get("url"), pr.get("head"), pr.get("expected_checks")
        checks = record.get("checks")
        observed_at = record.get("observed_at")
        if (record.get("pr") != pr or not isinstance(url, str) or not PR_URL.fullmatch(url)
                or not isinstance(head, str) or not SHA.fullmatch(head)
                or not isinstance(expected, list) or not all(isinstance(n, str) for n in expected)
                or record.get("acceptance") != "not-evaluated"
                or not isinstance(observed_at, str)
                or dt.datetime.fromisoformat(observed_at).tzinfo is None
                or not isinstance(checks, list) or not checks):
            return None
        validate_check_names(tuple(expected))
        if not all(isinstance(check, dict)
                   and isinstance(check.get("name"), str) and check["name"]
                   and check.get("state") == "SUCCESS" for check in checks):
            return None
        names = sorted(f"{check.get('workflow') or ''}/{check['name']}" for check in checks)
        if expected and names != sorted(expected):
            return None
        return record
    except (OSError, ValueError):
        pass
    return None


def _pr_state(url: str) -> dict[str, Any] | None:
    """One read of the tracked PR's state and head; None when GitHub cannot say."""
    try:
        response = run_record.github_command(
            ["pr", "view", url, "--json", "headRefOid,state"], timeout=5)
        response.check_returncode()
        pr = json.loads(response.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if (not isinstance(pr, dict) or not isinstance(pr.get("headRefOid"), str)
            or pr.get("state") not in ("OPEN", "CLOSED", "MERGED")):
        return None
    return pr


def _last_activity(root: Path, observed: dict[str, Any]) -> float:
    latest = dt.datetime.fromisoformat(observed["observed_at"]).timestamp()
    paths = [root / name for name in ACTIVITY]
    lanes = root / "tmux-lanes"
    if lanes.is_dir() and not lanes.is_symlink():
        paths += [path for path in lanes.iterdir() if path.name.endswith(LANE_ACTIVITY)]
    for path in paths:
        try:
            latest = max(latest, path.lstat().st_mtime)
        except OSError:
            pass
    return latest


def _observe_pr(
    root: Path, idle_s: float,
) -> tuple[dict[str, Any] | None, tuple[str, dict[str, Any], str] | None]:
    """Poll the tracked PR once: new green evidence, or a reason to retire (reason, evidence,
    outcome). A moved head drops the old head's observation, so status never shows it green."""
    tracked = run_record.read_json(root / TRACK)
    pr = _pr_state(tracked["url"])
    if pr is None:
        return None, None
    if pr["state"] == "MERGED":
        return None, ("pr-merged", {"pr": tracked, "merged_head": pr["headRefOid"]}, "pr-merged")
    if pr["headRefOid"] != tracked["head"]:
        with run_storage_lock(root, lifecycle=True):
            if (run_record.read_json(root / TRACK) == tracked
                    and os.path.lexists(root / CI_OBSERVATION)):
                (root / CI_OBSERVATION).unlink()
                print(f"lifecycle: PR head moved to {pr['headRefOid']}; the observation for "
                      f"{tracked['head']} no longer applies", file=sys.stderr, flush=True)
        return None, None
    observed = observed_green(root)
    if observed is None:
        return green(root), None
    return None, _idle(root, tracked, observed, idle_s)


def _waiting(root: Path) -> bool:
    """Does the native Validator appear idle?

    Claude Code's journal records turn starts, stops and questions. If Claude resumes on
    its own after `Stop`, the watcher sees no work until the next event. Other native
    Validators can work while their inbox wait runs in the background. The journal and
    the wait are the best signs available, but neither proves idleness. `factory resume`
    reopens a run stopped for idling.
    """
    try:
        if run_record.read_json(root / VALIDATOR_MODE).get("agent") == "claude":
            native_session = importlib.import_module("harness.native_session")
            waiting = False  # Require a deciding event, even after a long silence.
            fd = os.open(root / VALIDATOR_EVENTS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, encoding="utf-8") as stream:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return False
                for line in stream:
                    row = json.loads(line)
                    event = row.get("event")
                    notice = row.get("notification_type") if event == "Notification" else None
                    if event == "UserPromptSubmit" or notice in native_session.ASKING:
                        waiting = False
                    elif (event in ("Stop", "SessionEnd")
                          or (event == "SessionStart" and row.get("source") != "compact")
                          or notice == native_session.WAITING):
                        waiting = True
            return waiting
        record = run_record.read_json(root / INBOX_WAIT)
        identity = {"pid": record["pid"], "started": record["started"]}
    except (OSError, KeyError, ValueError, AttributeError):
        return False
    if type(identity["pid"]) is not int or not isinstance(identity["started"], str):
        return False
    table = lane_watchdog.process_snapshot()
    return table is not None and _alive(identity, table)


def _idle(root: Path, tracked: dict[str, Any], observed: dict[str, Any],
          idle_s: float) -> tuple[str, dict[str, Any], str] | None:
    last = _last_activity(root, observed)
    if time.time() - last < idle_s:
        return None
    # A resume cannot rebind the kickoff conversation.
    supervisor = importlib.import_module("harness.seat_supervisor")
    try:
        if supervisor.kickoff_validator(root) or not _waiting(root):
            return None
    except (OSError, ValueError, supervisor.SupervisorError):
        return None
    return "idle-after-ci-green", {
        "pr": tracked, "observed_at": observed["observed_at"],
        "last_activity": dt.datetime.fromtimestamp(last, dt.UTC).isoformat(),
    }, "incomplete"


def _ending_holds(root: Path, ending: tuple[str, dict[str, Any], str], idle_s: float) -> bool:
    """Recheck a PR-side ending under the lifecycle lock: tracking unchanged, still idle."""
    reason, evidence, _ = ending
    if run_record.read_json(root / TRACK) != evidence["pr"]:
        return False
    if reason != "idle-after-ci-green":
        return True
    observed = observed_green(root)
    return observed is not None and _idle(root, evidence["pr"], observed, idle_s) is not None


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


def _tmux(doc: dict[str, Any], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*run_record.tmux_command(doc), *args], text=True, capture_output=True, timeout=8,
        env={**os.environ, "TMUX_TMPDIR": doc["tmux_tmpdir"]},
    )


def _owned(root: Path, doc: dict[str, Any],
           table: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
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
        panes.check_returncode()
        pids = []
        for line in panes.stdout.splitlines():
            dead, _, pid = line.strip().partition(" ")
            if dead == "1":
                continue  # remain-on-exit keeps the pane but may omit its PID.
            if dead != "0" or not pid.isdigit():
                raise ValueError("run pane identity cannot be established")
            pids.append(int(pid))
        if any(pid not in table for pid in pids):
            raise ValueError("run pane changed during observation")
        # Capture pipe-pane helpers owned directly by the private server as well as
        # the pane trees, but leave the server itself to exact-session teardown.
        pids.extend(pid for pid, row in table.items() if row["ppid"] == server_id)
    identities = [{"pid": pid, "started": table[pid]["started"]} for pid in pids]
    return lane_watchdog.process_tree(table, identities)


def _retire(root: Path, doc: dict[str, Any], terminal: dict[str, Any]) -> None:
    owned = terminal.get("owned", [])
    for signum, grace in ((signal.SIGTERM, 12.0), (signal.SIGKILL, 3.0)):
        for identity in reversed(owned):
            lane_watchdog.signal_identity(identity, signum)
        deadline = time.monotonic() + grace
        while True:
            table = lane_watchdog.process_snapshot()
            if table is None:
                raise ValueError("run process state cannot be verified")
            new = _owned(root, doc, table)
            merged = lane_watchdog.process_tree(table, [*owned, *new])
            if merged != owned:
                owned = merged
                terminal = {**terminal, "owned": owned}
                store(root / TERMINAL, terminal)
            if not any(_alive(p, table) for p in owned) or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        if not any(_alive(p, table) for p in owned):
            break
    session = _tmux(doc, "has-session", "-t", f"={root.name}")
    if session.returncode == 0:
        _tmux(doc, "kill-session", "-t", f"={root.name}").check_returncode()
    table = lane_watchdog.process_snapshot()
    if table is None or any(_alive(p, table) for p in [*owned, *_owned(root, doc, table)]):
        raise ValueError("run process exit not verified")
    store(root / TERMINAL, {**terminal, "teardown": "stopped"})


def _validator_terminal(
    root: Path, kickoff: bool, native: dict[str, Any] | None,
    table: dict[int, dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    """Call under lifecycle custody so a handoff cannot race a terminal decision.

    Stopping the run's inbox is the completion step every seat prompt gives, so it closes the
    run for a native Validator too: a native seat stays in its conversation after it, and
    green CI no longer ends the run in its place.
    """
    inbox = importlib.import_module("harness.inbox_wake")
    if inbox.stopped(root):
        return "validator-closed", {"source": "inbox-wake/stop.json"}
    if not kickoff:
        return ("validator-exited", {"validator": native}) if (
            native is not None and not _alive(native, table)
        ) else None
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


def _orchestrator_watch(root: Path, doc: dict[str, Any], state: dict[str, Any]) -> None:
    """Tell the Validator when the Orchestrator seat ends or waits at its agent's own dialog.

    Lanes have their own watcher; nothing else reads the Orchestrator's window or its exits
    journal, so a kickoff Validator (outside the run) never heard of either. Only while the
    run's session is live and the Validator has not stopped its inbox: an Antigravity
    Orchestrator leaves by design once it has. Each exit row and each dialog is told once; a
    dialog only once the whole window has stayed the same on two checks in a row."""
    if importlib.import_module("harness.inbox_wake").stopped(root):
        return
    run = root.name
    restart = f"`factory resume {run} --runs {root.parent} --seat orchestrator`"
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
        _tell(root, doc, (
            f"FACTORY_SEAT_EXITED (from host): run {run}'s Orchestrator ended{rc} before the "
            "run finished, so nothing oversees the lanes, which keep working. Start it again "
            f"in the run's session with {restart}; it rereads its inbox and the run's records."))
        state["exits"] = size  # only once told: a failed write is retried at the next check
    target = f"={run}:=orchestrator"
    shown = _tmux(doc, "capture-pane", "-pJ", "-t", target, "-S", "-60")
    if shown.returncode != 0:
        return  # an unreadable pane decides nothing
    width = _tmux(doc, "display-message", "-p", "-t", target, "#{pane_width}").stdout.strip()
    dialog = lane_watchdog.LaneWatch._dialog(
        shown.stdout, int(width) if width.isdigit() else None) or {}
    kinds = [kind for kind in dialog.get("kinds", [])
             if kind in (*lane_watchdog.HELD_DIALOGS, "usage_limit")]
    # A held dialog freezes the whole window; a seat at work changes it (a spinner, a timer),
    # so lane text its dispatcher printed is never read as its own dialog.
    screen = hashlib.sha256(shown.stdout.encode()).hexdigest()
    key = f"{dialog.get('digest')}:{screen}" if kinds else None
    seen, state["dialog_seen"] = state.get("dialog_seen"), key
    if key is None:
        state["dialog_told"] = None
    elif seen == key and state.get("dialog_told") != dialog.get("digest"):
        what = ("has reached its provider's usage limit and does nothing until it resets"
                if kinds == ["usage_limit"] else
                f"is stopped at its agent's own dialog ({', '.join(kinds)}) and does nothing "
                "until it is answered; nothing in the harness answers it")
        _tell(root, doc, (
            f"FACTORY_SEAT_DIALOG (from host): run {run}'s Orchestrator {what}. Tell the human "
            "in their conversation that the Orchestrator waits in its window (`factory attach "
            f"{run} --runs {root.parent}`, window orchestrator), and what it asks if you know. "
            "If they would rather not answer it, its window can be closed and the seat started "
            f"again with {restart}."))
        state["dialog_told"] = dialog.get("digest")


def _tell(root: Path, doc: dict[str, Any], text: str) -> None:
    # Bounded like the lane watchdog's notices: a held inbox lock never stalls this watcher.
    run_record.message(root, "validator", "host", text, log=doc.get("log") or os.devnull,
                       wait_s=run_record.SUPERVISOR_WAIT_S)


def watch(root: Path, *, interval: float = 5.0, ci_interval: float = 60.0,
          idle_s: float = IDLE_AFTER_GREEN_S, generation: str | None = None) -> None:
    root, doc = run_record.load(root.parent, root.name)
    # Read the startup binding once. A replaced/reused process never becomes this Validator.
    validator = _validator(root)
    supervisor = importlib.import_module("harness.seat_supervisor")
    kickoff = supervisor.kickoff_validator(root)
    observed: list[dict[str, Any]] = []
    seen = told = False
    try:
        orchestrator = {"exits": (root / "orchestrator-exits.jsonl").stat().st_size}
    except OSError:
        orchestrator = {"exits": 0}
    next_ci = 0.0
    while True:
        try:
            if generation is not None and current_generation(root) != generation:
                return  # A later start runs its own watcher; this one's bindings are stale.
            if (root / TERMINAL).exists():
                with run_storage_lock(root, lifecycle=True):
                    terminal = run_record.read_json(root / TERMINAL)
                    if terminal["teardown"] != "stopped":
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
            elif seen and not told and any(sign in session.stderr for sign in (
                    "no server running", "can't find session", "error connecting")):
                told = True
                run_record.message(root, "validator", "host", (
                    f"FACTORY_RUN_STOPPED (from host): run {root.name}'s tmux session is gone "
                    "before the run finished, so no lane or Orchestrator is working on it. "
                    f"Restart it with `factory resume {root.name}`."),
                    log=doc.get("log") or os.devnull)
            table = lane_watchdog.process_snapshot()
            if table is not None:
                current = _owned(root, doc, table)
                if not current and not observed and validator is None:
                    return
                observed = lane_watchdog.process_tree(
                    table, [p for p in observed if _alive(p, table)] + current,
                )
                with run_storage_lock(root, lifecycle=True):
                    finishing = _validator_terminal(root, kickoff, validator, table)
                ci_evidence = ending = None
                if finishing is None and time.monotonic() >= next_ci and (root / TRACK).is_file():
                    # A successful observation is historical, not a live "green" state: after
                    # one, only the PR's head and state are read (a merge, a repair push).
                    next_ci = time.monotonic() + ci_interval
                    ci_evidence, ending = _observe_pr(root, idle_s)
                if finishing is not None or ci_evidence is not None or ending is not None:
                    with run_storage_lock(root, lifecycle=True):
                        if generation is not None and current_generation(root) != generation:
                            return
                        if os.path.lexists(root / TERMINAL):
                            continue
                        table = lane_watchdog.process_snapshot()
                        if table is None:
                            continue
                        finishing = _validator_terminal(root, kickoff, validator, table)
                        outcome = "incomplete"
                        if finishing is None and ending is not None and _ending_holds(
                                root, ending, idle_s):
                            reason, evidence, outcome = ending
                            finishing = reason, evidence
                        if finishing is None:
                            # A green check may still carry findings, and a PR may have
                            # another review outstanding. Keep the existing Validator and
                            # author sessions alive; no CI state can stand in for closure.
                            if ci_evidence is not None and (
                                run_record.read_json(root / TRACK) == ci_evidence["pr"]
                                and observed_green(root) is None
                            ):
                                store(root / CI_OBSERVATION, {
                                    **ci_evidence,
                                    "observed_at": dt.datetime.now(dt.UTC).isoformat(),
                                    "acceptance": "not-evaluated",
                                })
                        else:
                            reason, evidence = finishing
                            terminal = {
                                "reason": reason,
                                "observed_at": dt.datetime.now(dt.UTC).isoformat(),
                                "outcome": outcome,
                                "evidence": evidence, "owned": lane_watchdog.process_tree(
                                    table, [*observed, *_owned(root, doc, table)],
                                ),
                                "teardown": "pending",
                            }
                            store(root / TERMINAL, terminal)
                            _retire(root, doc, terminal)
                            return
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            # Status stays pending. An observation failure never turns into success.
            if not (root / "harness.json").is_file():
                return  # Its full archive/removal completed before this watcher.
            print(f"lifecycle: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    watch(Path(sys.argv[1]), generation=sys.argv[2] if len(sys.argv) > 2 else None)
