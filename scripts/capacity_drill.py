"""Offline reproduction of the host charge and recovery safety invariant.

The Coder wrote this critical check under TESTING T3. Independent acceptance is
separate. Do not weaken the invariant casually. Issuing a second start or recycling
an uncertain generation can overload a host or put two workers in control of one seat.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from factory_runtime.kindex_workspace import mark_no_index  # noqa: E402
from factory_runtime.storage import run_storage_lock  # noqa: E402
from harness.capacity_pressure import Pressure  # noqa: E402
from harness.capacity_registry import Policy, Registry  # noqa: E402
from harness.capacity_scope import Evidence, Lease, Owner, Process  # noqa: E402
from harness.host_capacity import MAX_TRIES, UNITY_WINDOW, WINDOW, Broker, Decision  # noqa: E402

record = importlib.import_module("harness.run_record")


def require(condition: object, message: str) -> None:
    if not condition:
        raise AssertionError(message)


class Simulation:
    """Immutable, fabricated process receipts. No PIDs come from the operating system."""

    def __init__(self, registry: Registry, clock: Callable[[], float] = time.monotonic):
        self.registry = registry
        self.clock = clock
        self.boot = str(uuid.uuid4())
        self.calls: list[tuple[Lease, str]] = []
        self.owners: dict[str, Evidence] = {}
        self.samples = 0
        self.load = 0.0

    def pressure(self) -> Pressure:
        self.samples += 1
        now = self.clock()
        return Pressure(self.boot, self.load, 2, now, now)

    def launch(self, lease: Lease, only: str) -> Evidence:
        # A different connection must see the charge before *any* simulated spawn.
        with self.registry.connect() as db:
            row = db.execute("SELECT * FROM leases WHERE scope=?", (lease.scope,)).fetchone()
            require(row and row["state"] == "reserved" and row["revision"] == lease.revision,
                    "launch before durable reservation")
        self.calls.append((lease, only))
        base = 100 * len(self.calls)

        def owner(slot: str, pid: int) -> Owner:
            return Owner(slot, Process(pid, pid, str(pid)), Process(pid + 1, pid, str(pid + 1)))

        validator = self.observe(lease).validator if only else owner("validator", base)
        orchestrator = owner("orchestrator", base + 2)
        table = {}
        for seat in (validator, orchestrator):
            for process in (seat.worker, seat.wrapper):
                parent = seat.wrapper.pid if process == seat.worker else 42
                table[process.pid] = dict(pid=process.pid, pgid=process.pgid, state="S",
                                          started=process.started, ppid=parent)
        evidence = Evidence(lease, validator, orchestrator, table, True, True, self.clock())
        self.owners[lease.scope] = evidence
        return evidence

    def observe(self, lease: Lease) -> Evidence:
        return self.owners[lease.scope]


def _clone(root: Path, name: str) -> Path:
    """Only local Git, no hooks, network transports, submodules or checkout filters."""
    repo = root / name
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "clone", "--local",
                    "--no-checkout", "--no-hardlinks", "--quiet", "--", str(ROOT), str(repo)],
                   check=True, capture_output=True,
                   env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ALLOW_PROTOCOL": "file"})
    return repo


def _priority(root: Path, incumbent: Path, candidate: Path, entrant: Path, case: str) -> str:
    """Same retained records, labels and environment. Only the owner can assign priority."""
    now = 100.0

    def clock() -> float:
        nonlocal now
        now += 0.001
        return now

    host = root / case
    host.mkdir(mode=0o700)
    policy = Policy(str(uuid.uuid4()), 3, 1.0, 10.0)
    key = uuid.uuid4()
    binding = record._capacity_binding(candidate)
    ordinary = record._capacity_binding(entrant)
    registry = Registry.simulate(host, policy, {
        record._capacity_binding(incumbent): (3, "regular"),
        binding: (2, "regular" if case == "bait" else "unity"),
        ordinary: (2, "regular"),
    }, cancel_key=key)
    sim = Simulation(registry, clock)

    def reopen() -> Broker:
        return Broker(Registry._bind(host, policy.host, True), lambda: sim.boot,
                      sim.pressure, sim, clock=clock, sleep=lambda _: None)

    def start(path: Path) -> Decision:
        return record.start(path.parent, path.name, capacity=reopen())

    with registry.connect() as db:
        attempt = db.execute("SELECT attempt FROM grants WHERE run=?", (binding.key,)).fetchone()[0]
    first = start(incumbent).lease
    if first is None:
        raise AssertionError("missing incumbent")
    deferred = start(candidate)
    require(deferred.status == "deferred" and deferred.reason == "capacity"
            and deferred.attempt == attempt and deferred.tries == MAX_TRIES
            and deferred.lease is None and len(sim.calls) == 1, "caller did not finish deferred")

    def windows() -> list[tuple[str, float, float]]:
        with reopen().registry.connect() as db:
            return [tuple(r) for r in db.execute("SELECT attempt,opened,until FROM interest")]

    original = windows()
    if case == "bait":
        require(not original, "priority from task, label or environment")
    else:
        require(len(original) == 1 and original[0][0] == attempt, "lost pending assignment")
        _, opened, until = original[0]
        require(now < until == opened + UNITY_WINDOW, "wrong priority window")
        # Even a retry after expiry while the incumbent still owns all units
        # cannot extend the original window or silently create another one.
        now = until if case == "expiry" else now + 2 * WINDOW
        again = start(candidate)
        require(again.status == "deferred" and again.attempt == attempt
                and windows() == original, "retry renewed or replaced the pending attempt")
        for run, token, auth in ((ordinary, attempt, key), (binding, str(uuid.uuid4()), key),
                                 (binding, attempt, uuid.UUID(attempt))):
            require(reopen().cancel_interest(run, token, key=auth).status == "refused",
                    "untrusted cancellation")
        if case in ("cancel", "expiry"):
            response = reopen().cancel_interest(binding, attempt, key=key)
            require(response.status == ("cancelled" if case == "cancel" else "refused"),
                    "unexpected cancellation result")
            require(reopen().cancel_interest(binding, attempt, key=key).status == "refused",
                    "stale cancellation")
        if case == "cancel":
            require(start(candidate).status == "refused", "cancelled retry ran again")

    require(reopen().control(first).status == "live" and len(sim.calls) == 1,
            "interest affected the incumbent")
    if case == "expiry":
        require(reopen().control(first, reconcile=True).status == "held",
                "interest expiry made stale scope proof fresh")
    sim.owners[first.scope] = replace(sim.observe(first), snapshot={}, session_live=False,
                                      fenced_empty=True, observed=clock())
    require(reopen().control(first, reconcile=True).status == "retired",
            "verified incumbent still charged")
    result = start(entrant)
    require(result.accounting and result.accounting["used_before"] == 0,
            "priority counted as a lease")
    if case == "claim":
        require(result.status == "deferred" and result.tries == MAX_TRIES and len(sim.calls) == 1,
                "ordinary entrant overtook returned Unity caller")
        claimed = start(candidate)
        require(claimed.status == "simulated" and claimed.lease
                and claimed.lease.attempt == attempt and not windows(), "claim lost its assignment")
        require(reopen().cancel_interest(binding, attempt, key=key).status == "refused"
                and start(candidate).status == "refused", "claimed assignment replayed")
    else:
        require(result.status == "simulated" and result.tries == 1,
                f"ordinary entrant blocked by {case}")
    require(len(sim.calls) == 2, "unexpected launch count")
    return result.status


def drill(root: Path) -> None:
    mark_no_index(root)
    left, right = (_clone(root, name) for name in ("left", "right"))
    paths = [record.create(repo / ".factory/runs", "same", repo, b"local capacity drill")
             for repo in (left, right)]
    unity = record.create(left / ".factory/runs", "gate", left, b"local capacity drill")
    regular = record.create(right / ".factory/runs", "unity", right, b"Priority Unity")
    pins = {p: (p / "harness.json").read_bytes() for p in [*paths, unity, regular]}
    host = root / "owner"
    host.mkdir(mode=0o700)
    # Data for this synthetic host only. No installed policy or default limit.
    registry = Registry.simulate(host, Policy(str(uuid.uuid4()), 3, 1.0, 10.0), {
        record._capacity_binding(p): (2, "unity" if p == unity else "regular") for p in pins
    })
    sim = Simulation(registry)
    broker = Broker(registry, lambda: sim.boot, sim.pressure, sim)

    def start(p: Path, selected: Broker = broker, only: str = "") -> Decision:
        return record.start(p.parent, p.name, only, capacity=selected)

    forbidden: list[str] = []

    def offline(event: str, args: object) -> None:
        if event.startswith(("socket.", "subprocess.", "os.exec", "os.kill", "os.posix_spawn",
                             "os.system", "os.fork")):
            forbidden.append(event)
            raise RuntimeError("external action in offline drill")

    sys.addaudithook(offline)
    gate = threading.Barrier(2)

    def compete(p: Path) -> Decision:
        first = True

        def pressure() -> Pressure:
            nonlocal first
            if first:
                first = False
                gate.wait(timeout=5)
            return sim.pressure()

        return start(p, replace(broker, registry=replace(registry), sample=pressure))

    with ThreadPoolExecutor(max_workers=2) as pool:
        decisions = list(pool.map(compete, paths))
    require(sorted(d.status for d in decisions) == ["deferred", "simulated"]
            and len(sim.calls) == 1, f"cross-clone admission: {decisions}")
    winner = next(i for i, decision in enumerate(decisions) if decision.status == "simulated")
    run, other = paths[winner], paths[1 - winner]
    lease = decisions[winner].lease
    if lease is None:
        raise AssertionError("missing reservation")
    require(start(run).status == "refused" and start(other, only="orchestrator").status == "refused"
            and start(run, only="orchestrator").status == "refused", "duplicate or stray seat")
    live = sim.observe(lease)
    remaining = {pid: row for pid, row in (live.snapshot or {}).items()
                 if pid in (live.validator.worker.pid, live.validator.wrapper.pid)}
    sim.owners[lease.scope] = replace(live, snapshot=remaining, seat_fenced=True)
    recovered = start(run, only="orchestrator").lease
    require(recovered == replace(lease, revision=1) and len(sim.calls) == 2,
            "seat did not reuse exactly one reservation")
    if recovered is None:
        raise AssertionError("missing recovery generation")
    require(broker.control(lease, reconcile=True).status == "refused", "stale proof accepted")
    current = sim.observe(recovered)
    empty = replace(current, session_live=False, snapshot={})
    sim.owners[lease.scope] = empty
    require(broker.control(recovered, reconcile=True).status == "held",
            "disappearance released capacity")
    require(broker.control(recovered).status == "held", "capacity lost on exit")
    proof = replace(empty, fenced_empty=True)
    pid = current.orchestrator.worker.pid
    for bad in (replace(proof, snapshot={pid: {"started": "reused"}}),
                replace(proof, snapshot={pid + 10: {"ppid": pid}}),
                replace(proof, snapshot=None), replace(proof, healthy=False),
                replace(proof, observed=proof.observed - 100),
                replace(proof, observed=proof.observed + 100),
                replace(proof, lease=lease), replace(proof, session_live=True)):
        sim.owners[lease.scope] = bad
        require(broker.control(recovered, reconcile=True).status == "held",
                "ambiguous observation released a charge")
    sim.owners[lease.scope] = proof
    old_boot = replace(broker, boot=lambda: str(uuid.uuid4()))
    require(old_boot.control(recovered, reconcile=True).status == "held", "reboot released charge")

    def free_during_wait(delay: float) -> None:
        with run_storage_lock(unity), run_storage_lock(unity, lifecycle=True):
            require(0 < delay <= 0.25, "unbounded wait")
            require(broker.control(recovered, reconcile=True).status == "retired",
                    "verified empty scope not retired")
            require(broker.control(recovered, reconcile=True).status == "refused",
                    "duplicate retirement")
        # While the trusted Unity invocation is backing off, a regular caller with
        # a suggestive name cannot take the next slot or use the control path.
        with patch.dict(os.environ, {"FACTORY_PRIORITY": "unity", "FACTORY_ROLE": "control"}):
            refused = start(regular, replace(broker, sleep=lambda _: None))
        require(refused.status == "deferred" and refused.tries == MAX_TRIES
                and refused.retry_after_s, "untrusted priority or unbounded backoff")

    priority = start(unity, replace(broker, sleep=free_during_wait))
    require(priority.status == "simulated" and priority.tries == 2, "priority lost")
    require(len(sim.calls) == 3 and start(run).status == "refused", "replayed attempt")
    sim.load = 10.0
    samples = sim.samples
    pressure = start(other, replace(broker, sleep=lambda _: None))
    require(pressure.reason == "pressure" and sim.samples - samples == MAX_TRIES,
            "pressure retries did not resample")
    reads = sim.samples - samples
    sim.load = 0
    with registry.transaction():
        busy = start(other, replace(broker, sleep=lambda _: None))
        require(busy.reason == "broker-busy" and busy.tries == MAX_TRIES, "unbounded lock retry")
    require(len(sim.calls) == 3, "unexpected launch while blocked")
    # Interrupt after the synthetic child exists but before the start seam registers it.
    # Even with a new broker instance the attempt must stay charged, never replayed.
    active = priority.lease
    if active is None:
        raise AssertionError("missing priority lease")
    sim.owners[active.scope] = replace(sim.observe(active), session_live=False, snapshot={},
                                       fenced_empty=True)
    require(broker.control(active, reconcile=True).status == "retired", "priority still live")
    simulate = sim.launch

    def interrupt(ticket: Lease, only: str) -> Evidence:
        simulate(ticket, only)
        raise KeyboardInterrupt

    with patch.object(sim, "launch", interrupt):
        try:
            start(other)
        except KeyboardInterrupt:
            pass
        else:
            raise AssertionError("interruption swallowed")
    replay = start(other, replace(broker, registry=replace(registry)))
    require(replay.lease == sim.calls[-1][0] and replay.status == "held"
            and len(sim.calls) == 4 and not forbidden, "uncertain launch replayed")
    with registry.connect() as db:
        require(db.execute("SELECT COUNT(*) FROM interest").fetchone()[0] == 0,
                "orphaned priority interest")
        charged = db.execute("SELECT SUM(weight) FROM leases WHERE state!='retired'").fetchone()[0]
        require(charged == 2, "incorrect remaining charge")
    with patch.dict(os.environ, {"FACTORY_PRIORITY": "unity", "FACTORY_ROLE": "control"}):
        after_return = {case: _priority(root, paths[1], regular, paths[0], case)
                        for case in ("claim", "bait", "expiry", "cancel")}
    require(not forbidden, "external action during priority drill")
    for path, original in pins.items():
        require((path / "harness.json").read_bytes() == original, "changed run identity")
    print(json.dumps(dict(competing_clones=2, initial_starts=1, seat_recoveries=1,
                          retirements=2, next="trusted Unity", simulated_calls=len(sim.calls),
                          pressure_samples=reads, busy_tries=busy.tries, interrupted="held",
                          remaining_units=charged, ordinary_after_return=after_return,
                          forbidden_events=forbidden), sort_keys=True))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="factory-capacity-") as temporary:
        work = Path(temporary).resolve()
        with patch.dict(os.environ, {"PATH": os.defpath, "HOME": str(work)}, clear=True):
            drill(work)
