"""Bounded admission at run start. No mode in this module starts a real process.

A committed reservation outlives the caller. Only an exact scope verifier can retire
it. This includes interruption between committing the charge and registering owners.
"""

from __future__ import annotations

import importlib
import random
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from harness.capacity_pressure import Pressure, darwin_boot, darwin_pressure, finite, generation
from harness.capacity_registry import Policy, Registry, RegistryBusy, cancel_digest
from harness.capacity_scope import Binding, Evidence, Lease, SyntheticScope

if TYPE_CHECKING:
    from dash_admission import Controller
    from dash_policy import DashError
else:
    from harness.dash_policy import DashError

# Bound just this invocation. A charge is never retried; only its registration
# may recover a proved pre-transaction conflict, without launching again.
MAX_TRIES = 5
WINDOW = 1.0
MAX_DELAY = 0.25
# One non-renewing turn per synthetic assignment, independent of a caller's retry budget.
UNITY_WINDOW = 30.0
TRANSIENT = ("pressure", "capacity", "broker-busy")
LIMITS = ("host admission unqualified", "legacy and out-of-band work unaccounted",
          "tmux descendants and runner isolation unverified", "no OS scope fence")
FAILURES = (OSError, ValueError, LookupError, TypeError, OverflowError, AttributeError,
            RuntimeError, ImportError, sqlite3.Error)


@dataclass(frozen=True)
class Grant:
    policy: Policy
    attempt: str
    weight: int
    priority: str
    prior: Lease | None


@dataclass(frozen=True)
class Decision:
    status: Literal["reserved", "live", "simulated", "shadow", "refused", "defer", "deferred",
                    "held", "retired", "cancelled"]
    reason: str
    lease: Lease | None = None
    tries: int = 1
    retry_after_s: float | None = None
    pressure: Pressure | None = None
    attempt: str | None = None
    accounting: dict[str, int | float | str] | None = None

    def report(self) -> dict[str, Any]:
        hint = ("Retry start on the same retained run after the indicated delay."
                if self.status == "deferred" else
                "Reconcile the exact generation before retrying." if self.status == "held" else
                "Dry run only. No worker started.")
        return {**asdict(self), "launched": False, "enforcement_eligible": False, "hint": hint,
                "limitations": LIMITS}


def _lease(row: sqlite3.Row) -> Lease:
    return Lease(row["host"], row["boot"], row["run"], row["attempt"], row["scope"],
                 row["revision"])


def _journal(db: sqlite3.Connection, lease: Lease) -> str:
    row = db.execute("SELECT journal FROM registrations WHERE scope=? AND revision=?",
                     (lease.scope, lease.revision)).fetchone()
    if not row:
        raise ValueError("registration missing")
    return row[0]


def _set(db: sqlite3.Connection, lease: Lease, state: str, detail: str) -> None:
    updated = db.execute(
        "UPDATE leases SET state=?, detail=? WHERE host=? AND boot=? AND run=? AND attempt=? "
        "AND scope=? AND revision=? AND state!='retired'",
        (state, detail, lease.host, lease.boot, lease.run, lease.attempt, lease.scope,
         lease.revision))
    if updated.rowcount != 1:
        raise ValueError("stale scope generation")


def _check_window(row: sqlite3.Row, now: float) -> None:
    opened, until = row["opened"], row["until"]
    if (not finite(opened) or not finite(until) or not 0 <= opened <= now
            or not opened < until <= opened + UNITY_WINDOW):
        raise ValueError("invalid priority interest")


def _waiting(db: sqlite3.Connection, policy: Policy, boot: str, now: float,
             attempt: str | None = None) -> bool:
    """Recheck the external grant at use. Interest never contributes to SUM(weight)."""
    if not finite(now) or now < 0:
        raise ValueError("invalid interest clock")
    row = db.execute(
        "SELECT i.* FROM interest i JOIN grants g "
        "ON (g.run,g.attempt,g.weight)=(i.run,i.attempt,i.weight) "
        "WHERE g.priority='unity' AND i.host=? AND i.boot=? AND i.cancelled=0 "
        "AND i.until>? AND (? IS NULL OR i.attempt=?) "
        "AND NOT EXISTS (SELECT 1 FROM leases WHERE run=i.run OR attempt=i.attempt) LIMIT 1",
        (policy.host, boot, now, attempt, attempt)).fetchone()
    if row is None:
        return False
    policy.check_grant(row["run"], row["weight"], "unity")
    if generation(row["attempt"]) != row["attempt"]:
        raise ValueError("invalid pending assignment")
    _check_window(row, now)
    return True


@dataclass
class _Request:
    run: Binding
    only: str
    boot: str
    deadline: float
    preview: bool = False
    pinned: Grant | None = None
    accounting: dict[str, int | float | str] | None = None


@dataclass(frozen=True)
class Broker:
    registry: Registry
    boot: Callable[[], str]
    sample: Callable[[], Pressure]
    scope: SyntheticScope | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    jitter: Callable[[float, float], float] = random.uniform

    def _owners(self, db: sqlite3.Connection, policy: Policy, lease: Lease, *,
                reconcile: bool = False) -> Literal["live", "recover", "retire"]:
        """Only a fresh, exact synthetic scope statement can authorize either transition."""
        if self.scope is None:
            raise ValueError("scope verifier unavailable")
        evidence = self.scope.observe(lease)
        if type(evidence) is not Evidence:
            raise ValueError("scope observation unavailable")
        action: Literal["live", "recover", "retire"] = "live"
        if evidence.fenced_empty is True and reconcile:
            action = "retire"
        elif evidence.seat_fenced is True:
            action = "recover"
        evidence.verify(lease, _journal(db, lease), self.clock(), policy.max_age, action=action)
        if generation(self.boot()) != lease.boot:
            raise ValueError("boot changed during observation")
        return action

    def _reserve(self, req: _Request, sample: Pressure) -> Decision:
        """Compare and charge under one host-wide writer lock, including seat replacement."""
        with self.registry.transaction(preview=req.preview) as (db, policy):
            grant = db.execute("SELECT * FROM grants WHERE run=?", (req.run.key,)).fetchone()
            if not grant:
                return Decision("refused", "no trusted scope grant")
            weight, priority = grant["weight"], grant["priority"]
            policy.check_grant(req.run.key, weight, priority)
            attempt = generation(grant["attempt"])
            if attempt != grant["attempt"]:
                return Decision("refused", "noncanonical assignment")
            # Permanent run/attempt/scope tombstones are distinct from active
            # socket ownership. Never resolve a stale run through a reused socket.
            row = db.execute("SELECT * FROM leases WHERE run=?", (req.run.key,)).fetchone()
            if row is None:
                row = db.execute("SELECT * FROM leases WHERE socket=? AND state!='retired'",
                                 (req.run.socket,)).fetchone()
            prior = _lease(row) if row else None
            pin = Grant(policy, attempt, weight, priority, prior)
            if req.pinned is None:
                req.pinned = pin
            if req.pinned != pin:
                return Decision("refused", "run, grant or generation changed")
            if prior:
                if (prior.host != policy.host or prior.boot != req.boot
                        or prior.run != req.run.key or prior.attempt != attempt
                        or row["weight"] != weight or row["socket"] != req.run.socket):
                    return Decision("held", "host, boot or attempt mismatch", prior)
                if row["state"] in ("held", "reserved"):
                    return Decision("held", f"already {row['state']}", prior)
                if not req.only or row["state"] != "live":
                    return Decision("refused", f"already {row['state']}", prior)
                if self.scope is None:
                    return Decision("held", "no seat verifier", prior)
                # These are injected in-memory observations only. Never poll or wait for
                # previous owners with either lock held. A running seat is a duplicate.
                try:
                    if self._owners(db, policy, prior) != "recover":
                        return Decision("refused", "seat still live", prior)
                except FAILURES:
                    if not req.preview:
                        _set(db, prior, "held", "uncertain previous owner")
                    return Decision("held", "uncertain previous owner", prior)
            elif req.only:
                return Decision("refused", "seat requires its existing live reservation")
            # Reboot cannot erase charges or turn an unknown owner into a free slot.
            used, foreign = db.execute(
                "SELECT COALESCE(SUM(weight),0), "
                "MAX(host!=? OR boot!=? OR typeof(weight)!='integer' OR weight<=0) FROM leases "
                "WHERE state!='retired'", (policy.host, req.boot)).fetchone()
            if foreign:
                return Decision("held", "unreconciled host, boot or charge")
            now = self.clock()
            try:
                load = sample.normalized(req.boot, now, policy.max_age)
            except ValueError:
                reason = "pressure outside policy freshness"
                return Decision("refused", reason,
                                pressure=sample.diagnostic(req.boot, reason, now=now))
            req.accounting = dict(used_before=used, capacity=policy.units, weight=weight,
                                  priority=priority, load_per_cpu=load)
            if now >= req.deadline:
                return Decision("refused", "observation exceeded invocation deadline")
            if not prior:
                own = db.execute("SELECT * FROM interest WHERE attempt=?", (attempt,)).fetchone()
                if own:
                    if (priority != "unity" or own["host"] != policy.host
                            or own["boot"] != req.boot or own["run"] != req.run.key
                            or own["weight"] != weight):
                        return Decision("refused", "pending assignment changed")
                    if own["cancelled"]:
                        return Decision("refused", "Unity request cancelled")
                    _check_window(own, now)
            waiting = not prior and priority == "regular" and _waiting(db, policy, req.boot, now)
            full = not prior and (used + weight > policy.units or waiting)
            if load >= policy.load_limit or full:
                if not prior and priority == "unity" and not req.preview:
                    # Only the first deferral opens the window. Keep an expired or
                    # cancelled row so a delayed retry cannot renew the same assignment.
                    db.execute(
                        "INSERT INTO interest (attempt,run,host,boot,weight,opened,until) "
                        "VALUES (?,?,?,?,?,?,?) ON CONFLICT(attempt) DO NOTHING",
                        (attempt, req.run.key, policy.host, req.boot, weight, now,
                         now + UNITY_WINDOW))
                reason = "pressure" if load >= policy.load_limit else "capacity"
                return Decision("defer", reason, prior)
            if req.preview:
                return Decision("shadow", "would fit, production launch unavailable")
            if prior:
                lease = replace(prior, revision=prior.revision + 1)
                db.execute("UPDATE leases SET revision=?, state='reserved', detail='recovery' "
                           "WHERE scope=?", (lease.revision, lease.scope))
            else:
                lease = Lease(policy.host, req.boot, req.run.key, attempt, str(uuid.uuid4()))
                db.execute("INSERT INTO leases VALUES (?,?,?,?,?,?,0,?,'reserved','start')",
                           (lease.run, req.run.socket, lease.host, lease.boot, lease.attempt,
                            lease.scope, weight))
                db.execute("DELETE FROM interest WHERE attempt=?", (attempt,))
            return Decision("reserved", "charged before launch", lease)

    def _reserved(self, db: sqlite3.Connection, policy: Policy, lease: Lease,
                  req: _Request) -> None:
        """Recheck the committed charge and the original grant without acquiring a new lease."""
        row = db.execute("SELECT * FROM leases WHERE scope=?", (lease.scope,)).fetchone()
        grant = db.execute("SELECT * FROM grants WHERE run=?", (lease.run,)).fetchone()
        pin = req.pinned
        if (not row or not grant or pin is None or policy != pin.policy
                or _lease(row) != lease or row["state"] != "reserved"
                or row["socket"] != req.run.socket or row["weight"] != pin.weight
                or grant["attempt"] != pin.attempt or grant["weight"] != pin.weight
                or grant["priority"] != pin.priority or generation(self.boot()) != lease.boot):
            raise ValueError("reservation or grant changed")

    def _launch(self, root: Path, lease: Lease, req: _Request, sample: Pressure,
                validate: Callable[[], Binding], controller: Controller | None) -> Decision:
        """One simulated launch after commit; retry only unstarted registration transactions."""
        from factory_runtime.storage import run_storage_lock

        if not self.registry.synthetic or self.scope is None or req.pinned is None:
            return Decision("held", "no synthetic scope", lease)

        def revalidate() -> None:
            if validate() != req.run:
                raise ValueError("run binding changed")
            with self.registry.transaction(preview=True) as (db, policy):
                self._reserved(db, policy, lease, req)
                if req.pinned and req.pinned.prior:
                    if self._owners(db, policy, req.pinned.prior) != "recover":
                        raise ValueError("previous seat fence changed")
            # SQLite commit may itself have taken the remaining observation budget.
            boot = generation(self.boot())
            now = self.clock()
            if boot != lease.boot or now >= req.deadline:
                raise ValueError("boot or deadline changed before launch")
            sample.normalized(boot, now, policy.max_age)

        try:
            if controller is not None:
                prior = asdict(req.pinned.prior) if req.pinned.prior else None
                if controller.state.get("synthetic_capacity") != prior:
                    raise ValueError("wrong capacity generation for this task")
                controller.operation["synthetic_capacity"] = asdict(lease)
            revalidate()
            dispatch = (controller.dispatch(revalidate, synthetic_registration=True)
                        if controller is not None else nullcontext())
            with dispatch:
                with run_storage_lock(root), run_storage_lock(root, lifecycle=True):
                    if controller is not None:
                        controller.require_dispatch()
                    else:
                        revalidate()
                    evidence = self.scope.launch(lease, req.only)
                    if (type(evidence) is not Evidence or evidence.lease != lease
                            or generation(self.boot()) != lease.boot):
                        raise ValueError("unverified launch")
                for attempt in range(MAX_TRIES):
                    conflict = None
                    with run_storage_lock(root), run_storage_lock(root, lifecycle=True):
                        if validate() != req.run:
                            raise ValueError("run binding changed")
                        if attempt and self.clock() >= req.deadline:
                            raise ValueError("registration retry deadline elapsed")
                        try:
                            if controller is not None:
                                controller.require_dispatch()
                            self._register(lease, req, evidence)
                        except RegistryBusy as error:
                            conflict = error
                        else:
                            if controller is not None:
                                controller.confirm({
                                    owner.slot: {"pid": owner.worker.pid,
                                                 "started": owner.worker.started}
                                    for owner in (evidence.validator, evidence.orchestrator)
                                    if not req.only or req.only == owner.slot
                                })
                    if conflict is None:
                        break
                    # Only a failure before SQLite acquired the transaction
                    # reaches this branch. No writes or ambiguous commits replay.
                    now = self.clock()
                    delay = min(MAX_DELAY, 0.04 * 2 ** attempt)
                    if (attempt + 1 >= MAX_TRIES or not finite(now)
                            or now + delay >= req.deadline or not finite(evidence.observed)
                            or now + delay - evidence.observed > req.pinned.policy.max_age):
                        raise conflict
                    self.sleep(delay)  # neither run lock nor a SQLite transaction is held
            return Decision("simulated", "registered", lease)
        except BaseException as error:
            # Even if recording this diagnostic fails, 'reserved' is durable and charged.
            try:
                with self.registry.transaction() as (db, _):
                    _set(db, lease, "held", "unconfirmed startup")
            except FAILURES:
                pass
            if not isinstance(error, Exception):
                raise
            reason = "unconfirmed startup, reconcile scope"
            if controller is not None:
                reason = "unconfirmed Dash dispatch, reconcile task and scope"
                if isinstance(error, DashError):
                    reason = f"{error}. Reconcile task and scope."
            return Decision("held", reason, lease)

    def _register(self, lease: Lease, req: _Request, evidence: Evidence) -> None:
        acquired = False
        try:
            with self.registry.transaction() as (db, policy):
                acquired = True
                self._reserved(db, policy, lease, req)
                previous = (_journal(db, replace(lease, revision=lease.revision - 1))
                            if req.only else None)
                journal = evidence.verify(lease, previous, self.clock(), policy.max_age,
                                          action="replace" if req.only else "register")
                if generation(self.boot()) != lease.boot:
                    raise ValueError("boot changed during registration")
                db.execute("INSERT INTO registrations VALUES (?,?,?)",
                           (lease.scope, lease.revision, journal))
                _set(db, lease, "live", "registered")
        except RegistryBusy:
            if acquired:
                raise ValueError("registration transaction unconfirmed") from None
            raise

    def invoke(self, root: Path, run: Binding, only: str,
               validate: Callable[[], Binding], *, preview: bool = False) -> Decision:
        from factory_runtime.storage import run_storage_lock

        if self.registry.synthetic != (self.scope is not None) or only not in ("", "orchestrator"):
            return Decision("refused", "incompatible verifier")
        if (self.registry.path.is_relative_to(run.repository)
                or self.registry.path.is_relative_to(root.parent)):
            return Decision("refused", "registry must be outside repository and runs")
        started = self.clock()
        try:
            boot = generation(self.boot())
        except FAILURES:
            reason = "boot observation unavailable"
            return Decision("refused", reason,
                            pressure=Pressure(None, None, None, None, None, reason))
        req = _Request(run, only, boot, started + WINDOW,
                       preview=preview or not self.registry.synthetic)
        controller = None
        last_sample = -1.0
        for number in range(1, MAX_TRIES + 1):
            req.accounting = None
            before = self.clock()
            sample = Pressure(None, None, None, None, None)
            bound_boot = None
            try:
                observation = self.sample()
                if type(observation) is not Pressure:
                    raise ValueError("invalid pressure sample")
                sample = observation
                if generation(self.boot()) != req.boot:
                    reason = "boot changed"
                    return Decision("refused", reason, tries=number,
                                    pressure=sample.diagnostic(None, reason))
                bound_boot = req.boot
                now = self.clock()
                # Reject before any registry access or accounting, then check
                # again under the writer lock against the actual owner policy.
                sample.normalized(req.boot, now, WINDOW)
                if (sample.started is None or sample.sampled is None or not finite(before)
                        or not started <= before <= sample.started
                        or sample.sampled <= last_sample):
                    raise ValueError("pressure is not newly observed")
                last_sample = sample.sampled
            except FAILURES:
                reason = "invalid or incomplete pressure observation"
                return Decision("refused", reason, tries=number,
                                pressure=sample.diagnostic(bound_boot, reason, now=self.clock()))
            with run_storage_lock(root), run_storage_lock(root, lifecycle=True):
                if validate() != run:
                    return Decision("refused", "run binding changed", tries=number)
                if not req.preview:
                    records = importlib.import_module("harness.run_record")
                    selected = records._select_dispatch(root, only, synthetic=True)
                    if number == 1:
                        controller = selected
                    elif ((selected.grant if selected else None)
                          != (controller.grant if controller else None)):
                        return Decision("refused", "dispatch grant changed", tries=number)
                try:
                    decision = self._reserve(req, sample)
                except RegistryBusy:
                    decision = Decision("defer", "broker-busy")
            if decision.status == "reserved" and decision.lease:
                decision = self._launch(root, decision.lease, req, sample, validate, controller)
            decision = replace(decision, tries=number, pressure=decision.pressure or sample,
                               accounting=req.accounting,
                               attempt=req.pinned.attempt if req.pinned else None)
            if decision.status != "defer" or decision.reason not in TRANSIENT:
                return decision
            cap = min(MAX_DELAY, 0.04 * 2 ** (number - 1))
            delay = self.jitter(cap / 2, cap)
            if not finite(delay) or not cap / 2 <= delay <= cap:
                return Decision("refused", "invalid retry delay", tries=number)
            if (req.preview or number == MAX_TRIES
                    or self.clock() + delay >= req.deadline):
                break
            self.sleep(delay)  # no SQLite transaction, lifecycle or storage lock
            if self.clock() >= req.deadline:
                break
        return replace(decision, status="deferred", retry_after_s=cap)

    def cancel_interest(self, run: Binding, attempt: str, *, key: uuid.UUID) -> Decision:
        """Owner-only withdrawal of one pending synthetic request. Never touches a lease."""
        try:
            if (not self.registry.synthetic or self.scope is None
                    or type(run) is not Binding or generation(attempt) != attempt):
                return Decision("refused", "invalid cancellation request")
            boot = generation(self.boot())
            with self.registry.transaction() as (db, policy):
                authorized = db.execute("SELECT 1 FROM policy WHERE id=1 AND cancel_digest=?",
                                        (cancel_digest(policy.host, key),)).fetchone()
                if (not authorized or not _waiting(db, policy, boot, self.clock(), attempt)
                        or generation(self.boot()) != boot):
                    return Decision("refused", "no authorized pending interest")
                updated = db.execute(
                    "UPDATE interest SET cancelled=1 WHERE run=? AND attempt=? AND cancelled=0",
                    (run.key, attempt))
                if updated.rowcount != 1:
                    return Decision("refused", "no matching pending interest")
                return Decision("cancelled", "Unity request cancelled", attempt=attempt)
        except FAILURES:
            return Decision("refused", "cancellation unavailable")

    def control(self, lease: Lease, *, reconcile: bool = False) -> Decision:
        """One nonblocking owner transaction. No work argument, worker path or retries."""
        try:
            if type(reconcile) is not bool or not isinstance(lease, Lease):
                return Decision("refused", "invalid diagnostic request")
            if not self.registry.synthetic or self.scope is None:
                return Decision("refused", "real scope verification unavailable")
            boot = generation(self.boot())
            with self.registry.transaction() as (db, policy):
                row = db.execute("SELECT * FROM leases WHERE scope=?", (lease.scope,)).fetchone()
                if not row or lease != _lease(row) or lease.host != policy.host:
                    return Decision("refused", "stale scope")
                if row["state"] == "retired":
                    return Decision("refused", "already retired", lease)
                if boot != lease.boot:
                    return Decision("held", "old boot, charge retained", lease)
                if not reconcile:
                    return Decision(row["state"], row["detail"], lease)
                if row["state"] == "reserved":
                    return Decision("held", "registration unresolved", lease)
                recoverable = row["detail"] in ("uncertain previous owner",
                                                 "no matching fenced-empty proof")
                try:
                    observation = self._owners(db, policy, lease, reconcile=True)
                    if observation != "retire":
                        if row["state"] == "held" and recoverable:
                            # Both live and recover were verified against this exact
                            # registration. Recover leaves the Validator live and
                            # the Orchestrator fenced; only a later explicit restart
                            # can reserve a replacement generation.
                            detail = ("registered owners verified" if observation == "live"
                                      else "registered Validator live; Orchestrator fenced")
                            _set(db, lease, "live", detail)
                            return Decision("live", detail, lease)
                        return Decision(row["state"], "session remains charged", lease)
                except FAILURES:
                    if row["state"] == "live" or recoverable:
                        _set(db, lease, "held", "no matching fenced-empty proof")
                    return Decision("held", "no matching fenced-empty proof", lease)
                _set(db, lease, "retired", "verified synthetic scope empty")
                return Decision("retired", "verified synthetic scope empty", lease)
        except FAILURES:
            return Decision("held", "control unavailable, charge retained", lease)


def start(root: Path, only: str, validate: Callable[[], Binding],
          broker: Broker | None, mode: str) -> Decision:
    """The sole opt-in branch. Neither malformed configuration nor refusal falls through."""
    if mode not in ("off", "shadow") or only not in ("", "orchestrator"):
        return Decision("refused", "unsupported capacity mode or seat")
    try:
        run = validate()
        if broker is None:
            try:
                registry = Registry.shadow()
            except FAILURES:
                try:
                    sample = darwin_pressure()
                    pressure = sample.diagnostic(sample.boot, "trusted host registry unavailable")
                except FAILURES:
                    pressure = Pressure(None, None, None, None, None,
                                        "pressure observation unavailable")
                return Decision("refused", "trusted host registry unavailable", pressure=pressure)
            broker = Broker(registry, darwin_boot, darwin_pressure)
        return broker.invoke(root, run, only, validate, preview=mode == "shadow")
    except BlockingIOError:
        return Decision("refused", "run storage or lifecycle busy")
    except DashError as error:
        return Decision("held", str(error))
    except FAILURES as error:
        return Decision("refused", str(error))
