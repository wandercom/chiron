"""Regression authority: a synthetic reservation is charged exactly once.

Uses the public capacity drill's fabricated ownership observations. No test
starts a real worker, reads PIDs, contacts a provider or probes host load.
"""

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from harness.capacity_pressure import Pressure
from harness.capacity_registry import Policy, Registry
from harness.capacity_scope import Binding, Lease
from harness.host_capacity import Broker, Decision, start
from scripts.capacity_drill import Simulation


class Offline:
    def __init__(self, root: Path, *, reuse_socket: bool = False) -> None:
        root = root.resolve()
        source = root / "source"
        source.mkdir()
        runs = root / "runs"
        runs.mkdir()
        self.roots = tuple(runs / name for name in ("one", "two"))
        for path in self.roots:
            path.mkdir()
            (path / "harness.json").write_text("{}", encoding="utf-8")
        self.bindings = (
            Binding("1" * 64, "fixture-a", source),
            Binding("2" * 64, "fixture-a" if reuse_socket else "fixture-b", source),
        )
        folder = root / "authority"
        folder.mkdir(mode=0o700)
        policy = Policy(str(uuid.uuid4()), 2, 1.0, 0.5)
        grants = dict.fromkeys(self.bindings, (2, "regular"))
        self.registry = Registry.simulate(folder, policy, grants)
        self.seconds = 20.0
        self.sample = Simulation(self.registry, self.clock)
        self.broker = Broker(
            self.registry, lambda: self.sample.boot, self.sample.pressure, self.sample,
            clock=self.clock, sleep=self.advance, jitter=lambda lo, _: lo,
        )

    def clock(self) -> float:
        self.seconds += 0.001
        return self.seconds

    def advance(self, seconds: float) -> None:
        self.seconds += seconds

    def begin(self, index: int = 0) -> Decision:
        return start(self.roots[index], "", lambda: self.bindings[index], self.broker, "off")

    def charged(self) -> int:
        with self.registry.connect(preview=True) as db:
            return db.execute(
                "SELECT COALESCE(SUM(weight),0) FROM leases WHERE state!='retired'"
            ).fetchone()[0]

    def observe(self, ticket: Lease, *, healthy: bool = True, empty: bool = False) -> None:
        scope = self.sample.observe(ticket)
        if empty:
            scope = replace(scope, snapshot={}, session_live=False, fenced_empty=True)
        self.sample.owners[ticket.scope] = replace(scope, observed=self.clock(), healthy=healthy)


@pytest.fixture(autouse=True)
def offline_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FACTORY_REQUIRE_DASH", "0")


def test_registration_recovers_after_one_writer_conflict_without_relaunch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    offline = Offline(tmp_path)
    transaction = Registry.transaction
    collisions = 0

    @contextmanager
    def transient(registry: Registry, *, preview: bool = False) -> Iterator:
        nonlocal collisions
        if registry != offline.registry or preview or not offline.sample.calls or collisions:
            with transaction(registry, preview=preview) as result:
                yield result
            return
        with registry.connect() as writer:
            writer.execute("BEGIN IMMEDIATE")
            collisions += 1
            try:
                with transaction(registry) as result:
                    yield result
            finally:
                writer.rollback()

    monkeypatch.setattr(Registry, "transaction", transient)
    decision = offline.begin()
    ticket = decision.lease
    assert collisions == 1 and ticket is not None
    assert offline.broker.control(ticket, reconcile=True).status == "live"
    assert offline.begin().status != "simulated"
    assert offline.sample.calls == [(ticket, "")] and offline.charged() == 2


@pytest.mark.parametrize("outcome", ["live", "stale", "retired", "unconfirmed"])
def test_hold_release_requires_the_right_kind_of_exact_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    offline = Offline(tmp_path)
    if outcome == "unconfirmed":
        perform = offline.sample.launch

        def interrupted(ticket: Lease, only: str) -> None:
            perform(ticket, only)
            raise ValueError("fixture did not acknowledge launch")

        monkeypatch.setattr(offline.sample, "launch", interrupted)
    first = offline.begin()
    ticket = first.lease
    assert ticket is not None
    if outcome == "unconfirmed":
        assert first.status == "held"
    else:
        assert first.status == "simulated"
        good = offline.sample.observe(ticket)
        offline.observe(ticket, healthy=False)
        assert offline.broker.control(ticket, reconcile=True).status == "held"
        assert offline.charged() == 2
        offline.sample.owners[ticket.scope] = good
    if outcome == "retired":
        offline.observe(ticket, empty=True)
    else:
        offline.observe(ticket)
        if outcome == "stale":
            offline.advance(1)
    expected = outcome if outcome in {"live", "retired"} else "held"
    assert offline.broker.control(ticket, reconcile=True).status == expected
    assert offline.charged() == (0 if outcome == "retired" else 2)
    assert offline.sample.calls == [(ticket, "")]


def test_socket_reuse_after_retirement_preserves_the_first_run_tombstone(tmp_path: Path) -> None:
    offline = Offline(tmp_path, reuse_socket=True)
    first = offline.begin()
    ticket = first.lease
    assert first.status == "simulated" and ticket is not None
    assert offline.begin(1).status != "simulated"
    offline.observe(ticket, empty=True)
    assert offline.broker.control(ticket, reconcile=True).status == "retired"
    assert offline.charged() == 0 and offline.begin().status != "simulated"
    second = offline.begin(1)
    successor = second.lease
    assert second.status == "simulated" and successor is not None
    assert successor.run != ticket.run and successor.attempt != ticket.attempt
    assert successor.scope != ticket.scope and offline.charged() == 2
    assert offline.broker.control(ticket, reconcile=True).status == "refused"
    assert offline.begin().status != "simulated"
    assert offline.sample.calls == [(ticket, ""), (successor, "")]


@pytest.mark.parametrize(("load", "cpus"), [(0.25, None), (float("nan"), 2)])
def test_partial_pressure_keeps_safe_diagnostics_but_never_admits(
    tmp_path: Path, load: float, cpus: int | None,
) -> None:
    offline = Offline(tmp_path)

    def broken() -> Pressure:
        at = offline.clock()
        return Pressure(offline.sample.boot, load, cpus, at, at, "private fixture diagnostic")

    normal = offline.broker
    offline.broker = replace(normal, sample=broken)
    refused = offline.begin()
    assert refused.status == "refused" and refused.accounting is None
    assert offline.sample.calls == [] and offline.charged() == 0
    receipt = refused.report()
    assert "private fixture" not in json.dumps(receipt, allow_nan=False)
    assert receipt["pressure"]["boot"] == offline.sample.boot
    assert receipt["pressure"]["load1"] == (load if cpus is None else None)
    assert receipt["pressure"]["cpus"] == cpus
    assert receipt["pressure"]["error"] and receipt["enforcement_eligible"] is False

    offline.broker = normal
    assert offline.begin().status == "simulated" and offline.charged() == 2

@pytest.mark.parametrize("held_by", ["reconcile", "restart"])
def test_reconcile_fenced_orchestrator_retains_existing_validator_and_charge(tmp_path, held_by):
    offline = Offline(tmp_path)
    first = offline.begin()
    assert first.status == "simulated" and first.lease is not None
    ticket = first.lease
    healthy = offline.sample.observe(ticket)

    def restart():
        return start(offline.roots[0], "orchestrator", lambda: offline.bindings[0],
                     offline.broker, "off")

    offline.observe(ticket, healthy=False)
    held = offline.broker.control(ticket, reconcile=True) if held_by == "reconcile" else restart()
    assert held.status == "held"
    assert healthy.snapshot is not None
    scoped = {pid: healthy.snapshot[pid]
              for pid in (healthy.validator.wrapper.pid, healthy.validator.worker.pid)}
    missing_fence = replace(healthy, snapshot=scoped, observed=offline.clock())
    if held_by == "reconcile":
        offline.sample.owners[ticket.scope] = missing_fence
        assert offline.broker.control(ticket, reconcile=True).status == "held"
    offline.sample.owners[ticket.scope] = replace(
        missing_fence, seat_fenced=True, observed=offline.clock())
    cleared = offline.broker.control(ticket, reconcile=True)
    assert cleared.status == "live" and cleared.lease == ticket
    assert offline.sample.calls == [(ticket, "")] and offline.charged() == 2
    repaired = restart()
    assert repaired.status == "simulated"
    assert repaired.lease == replace(ticket, revision=ticket.revision + 1)
    assert offline.sample.calls == [(ticket, ""), (repaired.lease, "orchestrator")]
    assert offline.charged() == 2
