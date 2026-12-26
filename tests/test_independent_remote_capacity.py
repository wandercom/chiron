"""Blind tests for a durable remote fixture scheduler. No provider or authorization."""

from __future__ import annotations

import hashlib
import threading
import uuid
from dataclasses import asdict, replace

import pytest

from harness.capacity_remote import Assignment, Receipt, RemoteError, RemoteScheduler
from harness.capacity_scope import Lease, digest


def uid(name):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "synthetic-worker-" + name))


def pin(name):
    return hashlib.sha256(name.encode()).hexdigest()


HOST, BOOT = uid("host"), uid("boot")


def assignment(name, weight=1, **changes):
    values = dict(
        host=HOST,
        boot=BOOT,
        run=pin("run-" + name),
        attempt=uid("attempt-" + name),
        scope=uid("scope-" + name),
        revision=0,
    )
    values.update(changes)
    return Assignment(Lease(**values), weight, pin("work-" + name))


def key(a):
    return digest("factory-remote-job/1", asdict(a.lease), a.weight, a.work_digest)


def receipt(a, seq=1, state="queued", code=None, job=None):
    return Receipt(key(a), job or ("job-" + a.lease.run[:12]), seq, state, code)


class Transport:
    def __init__(self):
        self.calls = []
        self.responses = {}

    def result(self, op, a, k, job, timeout_s):
        assert k == key(a)
        assert timeout_s == 1.25
        self.calls.append((op, a, k, job))
        value = self.responses.get(op, receipt(a))
        if isinstance(value, BaseException):
            raise value
        if callable(value):
            return value(a)
        return value

    def launch(self, a, k, *, timeout_s):
        return self.result("launch", a, k, None, timeout_s)

    def observe(self, a, k, job_id, *, timeout_s):
        return self.result("observe", a, k, job_id, timeout_s)

    def cancel(self, a, k, job_id, *, timeout_s):
        return self.result("cancel", a, k, job_id, timeout_s)


class Harness:
    def __init__(self, path, limit=2):
        self.path = path
        path.mkdir(mode=0o700)

        self.limit = limit
        self.transport = Transport()
        self.allowed = True
        self.admissions = []

        def admit(a):
            self.admissions.append(a)
            if isinstance(self.allowed, BaseException):
                raise self.allowed
            return self.allowed

        self.admit = admit
        self.settings = dict(
            host=HOST,
            boot=BOOT,
            max_units=limit,
            timeout_s=1.25,
            transport=self.transport,
            admission=self.admit,
        )
        self.s = RemoteScheduler.provision(path, **self.settings)

    def reopen(self):
        self.s = RemoteScheduler.open(self.path, **self.settings)
        return self.s


def assert_projection(p, a, state, charged, used, limit=2):
    assert set(p) == {
        "key",
        "host",
        "boot",
        "run",
        "attempt",
        "scope",
        "revision",
        "weight",
        "work_digest",
        "state",
        "reason",
        "job_id",
        "seq",
        "receipt_digest",
        "exit_code",
        "cancel_requested",
        "charged_units",
        "pool_used",
        "pool_limit",
        "source",
        "execution",
        "validator_accepted",
    }
    assert p["key"] == key(a)
    for name, value in asdict(a.lease).items():
        assert p[name] == value
    assert p["weight"] == a.weight and p["work_digest"] == a.work_digest
    assert p["state"] == state and p["charged_units"] == charged
    assert p["pool_used"] == used and p["pool_limit"] == limit
    assert p["source"] == "observed" and p["execution"] == "remote"
    assert p["validator_accepted"] is False
    assert type(p["cancel_requested"]) is bool
    assert isinstance(p["reason"], str) and p["reason"]
    if state != "exited":
        assert p["exit_code"] is None


def assert_receipt(p, r):
    assert p["job_id"] == r.job_id and p["seq"] == r.seq
    assert p["receipt_digest"] == digest("factory-remote-receipt/1", asdict(r))
    assert p["exit_code"] == r.exit_code


def test_exact_admission_capacity_deferred_then_exit_and_retry(tmp_path):
    h = Harness(tmp_path / "pool")
    a, b = assignment("a", 2), assignment("b")
    queued = h.s.submit(a)
    assert_projection(queued, a, "queued", 2, 2)
    assert_receipt(queued, receipt(a))
    assert h.s.submit(a) == queued
    assert h.reopen().submit(a) == queued
    assert len(h.transport.calls) == 1 and h.admissions == [a]
    denied = h.s.submit(b)
    assert_projection(denied, b, "deferred", 0, 2)
    assert len(h.transport.calls) == 1

    running = receipt(a, 3, "running")
    h.transport.responses["observe"] = running
    observed = h.s.poll(a)
    assert_projection(observed, a, "running", 2, 2)
    assert_receipt(observed, running)
    exited = receipt(a, 7, "exited", 11)
    h.transport.responses["observe"] = exited
    result = h.s.poll(a)
    assert_projection(result, a, "exited", 0, 0)
    assert_receipt(result, exited)
    assert result["validator_accepted"] is False
    calls = len(h.transport.calls)
    assert h.reopen().poll(a) == result
    assert h.s.submit(a) == result
    assert len(h.transport.calls) == calls
    assert_projection(h.s.submit(b), b, "queued", 1, 1)


def test_lost_launch_remains_charged_across_restart_and_lookup_not_launch(tmp_path):
    h = Harness(tmp_path / "pool")
    a, b = assignment("a", 2), assignment("b")
    h.transport.responses["launch"] = TimeoutError("private synthetic upstream detail")
    first = h.s.submit(a)
    assert_projection(first, a, "unknown", 2, 2)
    assert first["job_id"] is None and first["seq"] is None
    assert "private synthetic" not in first["reason"]
    assert h.reopen().submit(a) == first
    assert_projection(h.s.submit(b), b, "deferred", 0, 2)
    assert [x[0] for x in h.transport.calls] == ["launch"]
    refused = h.s.cancel(a)
    assert_projection(refused, a, "unknown", 2, 2)
    assert refused["reason"] == "cancel-job-unknown"
    assert refused["cancel_requested"] is False
    assert [x[0] for x in h.transport.calls] == ["launch"]
    observed = receipt(a, 4, "running")
    h.transport.responses["observe"] = observed
    result = h.s.poll(a)
    assert h.transport.calls[-1][0] == "observe" and h.transport.calls[-1][-1] is None
    assert_projection(result, a, "running", 2, 2)
    assert_receipt(result, observed)
    h.transport.responses["observe"] = receipt(a, 8, "exited", 1)
    assert_projection(h.s.poll(a), a, "exited", 0, 0)
    assert h.transport.calls[-1][-1] == observed.job_id


def test_cancel_exact_owned_job_once_and_no_capacity_release_until_exit(tmp_path):
    h = Harness(tmp_path / "pool")
    a, b = assignment("a", 2), assignment("b")
    h.s.submit(a)
    h.transport.responses["cancel"] = TimeoutError("private cancellation detail")
    pending = h.s.cancel(a)
    assert_projection(pending, a, "unknown", 2, 2)
    assert pending["cancel_requested"] is True
    assert len(h.admissions) == 2
    calls = len(h.transport.calls)
    h.reopen().cancel(a)
    assert len(h.transport.calls) == calls
    assert_projection(h.s.submit(b), b, "deferred", 0, 2)
    h.transport.responses["observe"] = receipt(a, 2, "running")
    running = h.s.poll(a)
    assert_projection(running, a, "running", 2, 2)
    assert running["cancel_requested"] is True
    h.transport.responses["observe"] = receipt(a, 3, "exited", 137)
    done = h.s.poll(a)
    assert_projection(done, a, "exited", 0, 0)
    assert done["cancel_requested"] is True
    calls = len(h.transport.calls)
    h.s.cancel(a)
    assert len(h.transport.calls) == calls


@pytest.mark.parametrize(
    "bad", ["old", "same-seq-conflict", "wrong-job", "wrong-key", "backward", "timeout"]
)
def test_bad_observation_never_releases_or_asserts_current_running(tmp_path, bad):
    h = Harness(tmp_path / "pool")
    a = assignment("a")
    h.transport.responses["launch"] = receipt(a, 3, "running")
    running = h.s.submit(a)
    r = receipt(a, 4, "exited", 0)
    if bad == "old":
        r = receipt(a, 2, "exited", 0)
    elif bad == "same-seq-conflict":
        r = receipt(a, 3, "exited", 0)
    elif bad == "wrong-job":
        r = receipt(a, 4, "exited", 0, job="different-job")
    elif bad == "wrong-key":
        r = replace(r, key=pin("wrong"))
    elif bad == "backward":
        r = receipt(a, 4, "queued")
    else:
        r = TimeoutError("private observation error")
    h.transport.responses["observe"] = r
    p = h.s.poll(a)
    assert_projection(p, a, "unknown", 1, 1)
    assert p["job_id"] == running["job_id"]
    assert p["seq"] == running["seq"] and p["receipt_digest"] == running["receipt_digest"]
    h.transport.responses["observe"] = receipt(a, 5, "exited", 4)
    assert_projection(h.s.poll(a), a, "exited", 0, 0)


@pytest.mark.parametrize(
    "name", ["run", "attempt", "scope", "host", "boot", "revision", "weight", "work_digest"]
)
def test_identity_substitution_never_dispatches_another_effect(tmp_path, name):
    h = Harness(tmp_path / "pool")
    a = assignment("a")
    h.s.submit(a)
    if name == "weight":
        bad = replace(a, weight=2)
    elif name == "work_digest":
        bad = replace(a, work_digest=pin("new-work"))
    else:
        value = getattr(assignment("other").lease, name)
        if name in {"host", "boot"}:
            value = uid("foreign-" + name)
        if name == "revision":
            value = 1
        # A single changed field retains other immutable lease identifiers.
        bad = replace(a, lease=replace(a.lease, **{name: value}))
    before = list(h.transport.calls)
    admissions = list(h.admissions)
    original = h.s.status(a)
    with pytest.raises(RemoteError):
        h.s.submit(bad)
    assert h.transport.calls == before and h.admissions == admissions
    assert h.s.status(a) == original
    assert_projection(original, a, "queued", 1, 1)


@pytest.mark.parametrize("approval", [False, 1, None, RuntimeError("synthetic admission fault")])
def test_admission_literal_true_only(tmp_path, approval):
    h = Harness(tmp_path / "pool")
    h.allowed = approval
    a = assignment("a")
    result = h.s.submit(a)
    assert_projection(result, a, "refused", 0, 0)
    assert not h.transport.calls
    h.allowed = True
    assert_projection(h.s.submit(a), a, "queued", 1, 1)


def test_cancel_rechecks_admission_and_never_targets_unassigned_job(tmp_path):
    h = Harness(tmp_path / "pool")
    a, b = assignment("a"), assignment("b")
    h.s.submit(a)
    h.allowed = False
    denied = h.s.cancel(a)
    assert_projection(denied, a, "queued", 1, 1)
    assert denied["reason"] == "cancel-admission-refused"
    assert denied["cancel_requested"] is False
    assert_projection(h.s.cancel(b), b, "refused", 0, 1)
    assert_projection(h.s.poll(b), b, "refused", 0, 1)
    assert [x[0] for x in h.transport.calls] == ["launch"]
    h.allowed = True
    h.transport.responses["cancel"] = receipt(a, 2, "queued")
    p = h.s.cancel(a)
    assert_projection(p, a, "queued", 1, 1)
    assert p["cancel_requested"] is True


def test_launch_intent_committed_before_io_duplicate_concurrent_and_reopen(tmp_path):
    h = Harness(tmp_path / "pool")
    a, b = assignment("a", 2), assignment("b")
    entered = threading.Event()
    release = threading.Event()
    completed = []
    failure = []

    def delayed(a):
        entered.set()
        assert release.wait(3), "fixture timed out waiting for other caller"
        return receipt(a)

    def worker():
        try:
            completed.append(h.s.submit(a))
        except BaseException as e:
            failure.append(e)

    h.transport.responses["launch"] = delayed
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        assert entered.wait(2)
        other = RemoteScheduler.open(h.path, **h.settings)
        assert_projection(other.status(a), a, "unknown", 2, 2)
        assert_projection(other.submit(a), a, "unknown", 2, 2)
        assert_projection(other.submit(b), b, "deferred", 0, 2)
        assert len(h.transport.calls) == 1
    finally:
        release.set()
        thread.join(4)
    assert not thread.is_alive() and not failure
    assert len(completed) == 1
    assert_projection(completed[0], a, "queued", 2, 2)


def test_reopen_wrong_boot_or_policy_and_reprovision_refuse(tmp_path):
    h = Harness(tmp_path / "pool")
    a = assignment("a")
    h.s.submit(a)
    for wrong in ({"boot": uid("new-boot")}, {"max_units": 3}, {"timeout_s": 2.0}):
        with pytest.raises(ValueError):
            RemoteScheduler.open(h.path, **dict(h.settings, **wrong))
    with pytest.raises((ValueError, FileExistsError)):
        RemoteScheduler.provision(h.path, **h.settings)
    assert_projection(h.reopen().status(a), a, "queued", 1, 1)
    assert len(h.transport.calls) == 1


def test_job_id_collision_is_unknown_and_preserves_both_capacity_charges(tmp_path):
    h = Harness(tmp_path / "pool")
    a, b = assignment("a"), assignment("b")
    active = h.s.submit(a)
    duplicate = receipt(b, job=active["job_id"])
    h.transport.responses["launch"] = duplicate
    uncertain = h.s.submit(b)
    assert_projection(uncertain, b, "unknown", 1, 2)
    assert_projection(h.s.status(a), a, "queued", 1, 2)
    assert len(h.transport.calls) == 2
    h.transport.responses["observe"] = receipt(b, 2, "exited", 0, job="distinct-owned-job")
    assert_projection(h.s.poll(b), b, "exited", 0, 1)


@pytest.mark.parametrize(
    "invalid",
    [
        "bool-weight",
        "zero-weight",
        "uppercase-work",
        "bool-seq",
        "zero-seq",
        "bad-job-id",
        "queued-code",
        "exit-no-code",
        "exit-bool",
    ],
)
def test_closed_assignment_receipt_inputs(invalid):
    a = assignment("a")
    with pytest.raises(ValueError):
        if invalid == "bool-weight":
            Assignment(a.lease, True, a.work_digest)
        elif invalid == "zero-weight":
            Assignment(a.lease, 0, a.work_digest)
        elif invalid == "uppercase-work":
            Assignment(a.lease, 1, a.work_digest.upper())
        elif invalid == "bool-seq":
            receipt(a, True)
        elif invalid == "zero-seq":
            receipt(a, 0)
        elif invalid == "bad-job-id":
            receipt(a, job="illegal job")
        elif invalid == "queued-code":
            receipt(a, code=0)
        elif invalid == "exit-no-code":
            receipt(a, state="exited")
        else:
            receipt(a, state="exited", code=True)
