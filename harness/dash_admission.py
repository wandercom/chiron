"""Single-controller Dash dispatch. Only local transitions hold the resident locks.

The run journal proves what happened. A private mirror survives a damaged or replayed run
directory. Neither a receipt nor a running Dash row can be spent as a second launch permit.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import dash_policy as rules
    import lane_watchdog
    import run_lifecycle as lifecycle
    import run_record as records
    from dash_client import Dash
else:
    from harness import dash_policy as rules
    from harness import lane_watchdog
    from harness import run_lifecycle as lifecycle
    from harness import run_record as records

DashError = rules.DashError
MAX_PROOF_AGE = 30.0


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _scope(doc: dict, binding: dict) -> dict:
    return {**binding, "run_id": doc["run_id"],
            "record_sha256": rules.digest(rules.canonical(doc))}


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    from factory_runtime.storage import run_storage_lock

    with run_storage_lock(root), run_storage_lock(root, lifecycle=True):
        yield


def initialize(root: Path, doc: dict, owner: rules.Policy) -> None:
    """Reserve the task on this controller before publishing the startable harness record."""
    doc["dash_admission"] = owner.binding
    initial = {**_scope(doc, owner.binding), "kind": "dash-ready", "generation": 0}
    try:
        # Provision the two ordinary lock files here. Even a first refused identity
        # check can then leave the entire retained run and controller unchanged.
        with _locked(root):
            records.write_new(owner.fence, rules.canonical(initial))
            directory = os.open(owner.directory, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            lifecycle.store(root / rules.MARKER, initial)
    except OSError:
        raise DashError("controller fence unavailable or task already reserved") from None


def _append(root: Path, row: dict) -> int:
    journal = root / "events.jsonl"
    with suppress(FileNotFoundError):
        info = journal.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise DashError("unsafe lifecycle journal")
    offsets: list[int] = []
    if not records.append_record(journal, rules.canonical(row) + b"\n", wait_s=2,
                                 at_offset=offsets.append) or len(offsets) != 1:
        raise DashError("lifecycle append failed", "unknown")
    return offsets[0]


def _prove(root: Path, state: dict) -> None:
    """A detached snapshot, lost journal or concurrent conflicting append cannot admit."""
    event = dict(state)
    offset = event.pop("offset")
    expected = rules.canonical(event) + b"\n"
    fd = os.open(root / "events.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or type(offset) is not int or offset < 0
                or os.pread(fd, len(expected), offset) != expected):
            raise DashError("missing or stale lifecycle proof", "unknown")
    finally:
        os.close(fd)


def capacity_files(root: Path, doc: dict, key: str) -> set[str]:
    """No controller access in shadow. Accept only ready or this exact synthetic scope."""
    state = rules.decode(rules.private(root / rules.MARKER))
    scope = _scope(doc, doc["dash_admission"])
    initial = {**scope, "kind": "dash-ready", "generation": 0}
    if rules.canonical(state) == rules.canonical(initial):
        return {rules.MARKER}
    if (any(state.get(k) != v for k, v in scope.items())
            or state.get("synthetic_capacity", {}).get("run") != key):
        raise DashError("unaccounted run state requires reconciliation")
    _prove(root, state)
    return {rules.MARKER, "events.jsonl"}


def _history(root: Path, state: dict) -> tuple[set[str], dict[str, dict]]:
    """Recover used attempts and latest seat identities from the existing controller rows.

    The journal must reach exactly the mirrored phase. Native journals may interleave
    unrelated activity. A simulation has no other writers and must never adopt it.
    """
    phases = ("dash-admission-attempt", "dash-receipt", "dash-dispatch-attempt",
              "dash-process-start")
    synthetic = "synthetic_capacity" in state
    attempts: set[str] = set()
    workers: dict[str, dict] = {}
    step = 0
    fields: dict[str, Any] = {}
    last: dict[str, Any] = {}
    try:
        fd = os.open(root / "events.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError
            for raw in stream:
                if not synthetic and b'"dash-admission"' not in raw:
                    continue
                row = rules.decode(raw)
                if not synthetic and row.get("source") != "dash-admission":
                    continue
                if (row.get("source") != "dash-admission" or row["task_id"] != state["task_id"]
                        or row["record_sha256"] != state["record_sha256"]
                        or ("synthetic_capacity" in row) != synthetic):
                    raise ValueError
                if row["kind"] in ("dash-progress", "dash-blocked"):
                    if step or not last or row["operation_id"] != last["operation_id"]:
                        raise ValueError
                    continue
                if row["kind"] != phases[step]:
                    raise ValueError
                if step == 0:
                    attempt = row["attempt"]
                    generation = len(attempts) + 1
                    operation = [state["task_id"], generation, attempt]
                    if (attempt in attempts or row["generation"] != generation
                            or row["operation_id"] != rules.digest(rules.canonical(operation))):
                        raise ValueError
                    attempts.add(attempt)
                    fields = {k: v for k, v in row.items() if k not in ("kind", "ts")}
                if step == 1:
                    fields.update({k: row[k] for k in
                                   ("expected_version", "version", "status", "verified_at")})
                actual = {k: v for k, v in row.items() if k not in ("kind", "ts", "workers")}
                if rules.canonical(fields) != rules.canonical(actual):
                    raise ValueError
                if row["kind"] == "dash-process-start":
                    started = row["workers"]
                    if (not isinstance(started, dict) or "orchestrator" not in started
                            or set(started) - {"orchestrator", "validator"}
                            or (row["seat"] == "orchestrator" and "validator" in started)
                            or any(not isinstance(w, dict) or set(w) != {"pid", "started"}
                                   for w in started.values())):
                        raise ValueError
                    workers.update(started)
                last = row
                step = (step + 1) % len(phases)
        if (len(attempts) != state["generation"]
                or rules.canonical({**last, "offset": state["offset"]}) != rules.canonical(state)):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise DashError("incomplete or conflicting dispatch history", "unknown") from None
    return attempts, workers


class Controller:
    def __init__(self, root: Path, doc: dict):
        self.root = root
        self.doc = doc
        self.owner = rules.policy(root, doc)
        if doc.get("dash_admission") != self.owner.binding:
            raise DashError("run has no matching retained Dash contract")
        self.scope = _scope(doc, self.owner.binding)
        self.state = self._load()
        self.claim: dict[str, Any] = {}
        self.receipt: dict[str, Any] = {}
        self.proof_deadline = 0.0
        self.preclaim_deadline = 0.0
        self.terminal: dict | None = None
        self.previous_workers: dict[str, dict] = {}
        self._synthetic_dispatch = False

    def _load(self) -> dict:
        try:
            local = rules.decode(rules.private(self.root / rules.MARKER))
            fence = rules.decode(rules.private(self.owner.fence))
            if (rules.canonical(local) != rules.canonical(fence)
                    or any(local.get(key) != val for key, val in self.scope.items())
                    or type(local["generation"]) is not int):
                raise DashError("controller and run evidence disagree", "unknown")
            if local["kind"] == "dash-ready":
                if local != {**self.scope, "kind": "dash-ready", "generation": 0}:
                    raise DashError("invalid initial Dash fence", "unknown")
            else:
                _prove(self.root, local)
            return local
        except DashError:
            raise
        except (KeyError, OSError, ValueError, RecursionError, OverflowError):
            raise DashError("controller or lifecycle proof unavailable", "unknown") from None

    def _record(self, kind: str, **extra: Any) -> None:
        if self.state != self._load():
            raise DashError("controller state changed", "unknown")
        event = {**self.operation, **extra, "kind": "dash-" + kind, "ts": _now(),
                 "source": "dash-admission", "wake": False}
        if kind == "admission-attempt":
            # A crash between append and mirror publication must not leave two
            # matching *previous* fences from which the attempt could be replayed.
            lifecycle.store(self.owner.fence, event)
        event["offset"] = _append(self.root, event)
        _prove(self.root, event)
        lifecycle.store(self.owner.fence, event)
        lifecycle.store(self.root / rules.MARKER, event)
        self.state = event

    def select(self, only: str, *, synthetic: bool = False) -> None:
        previous = self.state
        if previous["kind"] not in ("dash-ready", "dash-process-start"):
            state = "held" if previous["kind"] == "dash-held" else "unknown"
            raise DashError("prior attempt unresolved; reconcile the named task and processes",
                            state)
        if previous["generation"] and ("synthetic_capacity" in previous) != synthetic:
            raise DashError("cannot switch between a simulation and a native dispatch")
        self.terminal = lifecycle.restartable_terminal(self.root)
        if only and self.terminal is not None:
            raise DashError("cannot restart a seat in a stopped run")
        grant = self.owner.authorize(only)
        generation = grant["generation"]
        if generation != previous["generation"] + 1 or (only and not previous["generation"]):
            raise DashError("generation already spent or unauthorized restart")
        if previous["generation"]:
            attempts, workers = _history(self.root, previous)
            if grant["attempt"] in attempts:
                raise DashError("dispatch attempt already used")
            if not synthetic:
                self.previous_workers = workers
                self._previous()
        operation = [self.scope["task_id"], generation, grant["attempt"]]
        self.operation = {
            **self.scope, "generation": generation, "attempt": grant["attempt"],
            "seat": grant["seat"], "dispatch_sha256": rules.digest(rules.canonical(grant)),
            "operation_id": rules.digest(rules.canonical(operation)), "requested_at": _now(),
        }
        self.only = only
        self.grant = grant
        self._synthetic_dispatch = synthetic

    def _previous(self, selected: str = "", *, stopped: bool = False) -> None:
        # Check the exact registered seat before spending its grant and again at
        # the window boundary. The other seat may still be running during recovery.
        for role in ("validator", "orchestrator"):
            if role not in self.previous_workers or (selected and role != selected):
                continue
            try:
                row = records.read_json(self.root / f"{role}-process.json")
                if (row.get("schema") != "factory-worker-process/1" or row.get("slot") != role
                        or any(row["worker"][k] != v
                               for k, v in self.previous_workers[role].items())):
                    raise ValueError
                if stopped and (not self.only or role == self.only):
                    snapshot = lane_watchdog.process_snapshot()
                    if lane_watchdog.recorded_owners(row, snapshot) != []:
                        raise ValueError
            except (OSError, KeyError, TypeError, ValueError):
                raise DashError("previous seat registration or exit unconfirmed") from None

    def _token_stamp(self) -> tuple[int, ...]:
        # One bearer read by Policy.session. A replacement invalidates this claim,
        # even if the service still accepts the original authenticated session.
        info = (self.owner.directory / "dash.token").lstat()
        return (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)

    def _session(self) -> Dash:
        try:
            self.token_stamp = self._token_stamp()
            session = self.owner.session(self.grant)
            if self._token_stamp() != self.token_stamp:
                raise DashError("controller token changed")
            return session
        except OSError:
            raise DashError("protected Dash token unavailable") from None

    def _current(self) -> None:
        _, doc = records.load(self.root.parent, self.root.name)
        if (rules.canonical(doc) != rules.canonical(self.doc)
                or rules.policy(self.root, doc) != self.owner
                or self.owner.authorize(self.only) != self.grant
                or self._token_stamp() != self.token_stamp
                or self._load() != self.state):
            raise DashError("dispatch inputs or evidence changed")
        if self.state["generation"]:
            _history(self.root, self.state)

    def _prelaunch(self) -> None:
        self._current()
        if lifecycle.restartable_terminal(self.root) != self.terminal:
            raise DashError("run retirement changed during admission")
        if self.guard is not None:
            self.guard()

    def admit(self) -> int:
        previous = self.state.get("version", 0)
        session = self._session()
        # The run's own deadline bounds every request, so an expired run cannot claim a task.
        left = records.seconds_left(self.doc)
        run_end = math.inf if left is None else time.monotonic() + left
        session.deadline = min(session.deadline, run_end)
        # A valid bearer digest says nothing about the authenticated principal. Refuse
        # before writing even a local attempt. Fence before the first mutating request.
        self.operation.update(session.identify())
        self.preclaim_deadline = session.deadline
        with _locked(self.root):
            self._prelaunch()
            self._previous(stopped=True)
            session.require_identity()
            self._record("admission-attempt")
            self.claim = self.state
            self._prelaunch()
        version = session.verify(previous=previous, claim=True)
        self.proof_deadline = min(session.identity_deadline, time.monotonic() + MAX_PROOF_AGE,
                                  run_end)
        return version

    def _commit(self, version: int) -> None:
        self._prelaunch()
        self._previous()
        if time.monotonic() >= self.proof_deadline:
            raise DashError("expired prelaunch proof")
        self.operation.update(version=version, status="in_progress", verified_at=_now(),
                              expected_version=version - 1)
        self._record("receipt")
        self.receipt = self.state
        self._record("dispatch-attempt")
        self.require_dispatch()

    def require_dispatch(self, role: str = "") -> None:
        self._prelaunch()
        if role:
            self._previous(role, stopped=True)
        if self.state["kind"] != "dash-dispatch-attempt" or not self.receipt:
            raise DashError("expired or missing prelaunch proof")
        _prove(self.root, self.claim)
        _prove(self.root, self.receipt)
        # Readiness and evidence checks above may consume the remaining proof lifetime.
        if (time.monotonic() >= self.proof_deadline
                or time.time() >= min(self.receipt["identity_expires_at"],
                                      self.grant["expires_at"])):
            raise DashError("expired or missing prelaunch proof")

    @contextmanager
    def dispatch(self, guard: Callable[[], None] | None = None, *,
                 synthetic_registration: bool = False) -> Iterator[None]:
        """One attempt, including registration. No MCP operation holds either run lock."""
        if synthetic_registration and (
            not self._synthetic_dispatch or guard is None
            or not isinstance(self.operation.get("synthetic_capacity"), dict)
        ):
            raise DashError("unlocked registration requires a synthetic capacity binding")
        if self.state["generation"] + 1 != self.grant["generation"]:
            raise DashError("dispatch already spent")
        self.guard = guard
        try:
            version = self.admit()
            with _locked(self.root):
                self._commit(version)
                if not synthetic_registration:
                    yield
                    if self.state["kind"] != "dash-process-start":
                        raise DashError("coordinator start unconfirmed", "unknown")
                    return
            # Only the offline capacity broker owns this recovery seam. It holds
            # the run locks for launch and each registration, never while waiting
            # for a pre-transaction SQLite contention failure to clear.
            yield
            with _locked(self.root):
                if self.state["kind"] != "dash-process-start" or self._load() != self.state:
                    raise DashError("synthetic start unconfirmed", "unknown")
        except BaseException as error:
            # No provider commands, response bodies or secrets reach diagnostics. A
            # failure before reservation spends nothing. An interrupted fence holds.
            failure = (error if isinstance(error, DashError) else
                       DashError("dispatch interrupted; inspect task and processes", "unknown"))
            if self.state.get("operation_id") == self.operation["operation_id"]:
                with suppress(OSError, ValueError), _locked(self.root):
                    self._record(failure.state, reason=failure.reason)
            if not isinstance(error, Exception):
                raise
            raise failure from None

    def registered(self, roles: list[str], earlier: dict[str, dict]) -> None:
        """Called only after the existing ready-channel and exit checks for every seat."""
        workers: dict[str, dict[str, Any]] = {}
        for role in roles:
            row = records.read_json(self.root / f"{role}-process.json")
            worker = row.get("worker")
            if (row.get("schema") != "factory-worker-process/1" or row.get("slot") != role
                    or row.get("status") != "running" or not isinstance(worker, dict)
                    or type(worker.get("pid")) is not int or worker["pid"] <= 1
                    or not isinstance(worker.get("started"), str)
                    or not 0 < len(worker["started"]) <= 128):
                raise DashError("missing seat process proof", "unknown")
            identity = {"pid": worker["pid"], "started": worker["started"]}
            prior = earlier.get(role, {})
            if all(prior.get(k) == v for k, v in identity.items()) or identity in workers.values():
                raise DashError("stale or duplicate seat process proof", "unknown")
            workers[role] = identity
        self.confirm(workers)

    def confirm(self, workers: dict[str, dict]) -> None:
        """Native registration or the verified worker subset of a synthetic scope."""
        if not workers or self.state["kind"] != "dash-dispatch-attempt":
            raise DashError("unconfirmed coordinator start", "unknown")
        _history(self.root, self.state)
        self._record("process-start", workers=workers)

    def check(self) -> dict:
        """A later progress decision must use this same principal, task and exact version."""
        if self.state["kind"] != "dash-process-start":
            raise DashError("no confirmed dispatch for this task")
        _history(self.root, self.state)
        scope = {k: v for k, v in self.state.items() if k not in ("offset", "workers")}
        self.only = "" if self.state["seat"] == "all" else self.state["seat"]
        self.grant = self.owner.authorize(self.only)
        if (rules.digest(rules.canonical(self.grant)) != self.state["dispatch_sha256"]
                or self.state != self._load()):
            raise DashError("dispatch evidence no longer current")
        session = self._session()
        scope.update(session.identify())
        with _locked(self.root):
            self._current()
        try:
            session.verify(previous=self.state["version"], claim=False)
        except DashError as error:
            with _locked(self.root):
                self._current()
                _append(self.root, {**scope, "kind": "dash-blocked", "ts": _now(),
                                    "reason": error.reason})
            raise
        with _locked(self.root):
            self._current()
            session.require_identity()
            event = {**scope, "kind": "dash-progress", "ts": _now()}
            _append(self.root, event)
            return event
