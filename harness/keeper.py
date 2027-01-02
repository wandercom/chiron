"""Reconcile durable local slots with claims and observed runs, never process names."""

import fcntl
import hashlib
import json
import os
import shutil
import sys
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from traceback import extract_tb
from typing import Protocol
from uuid import uuid4

from harness import keeper_settings as defaults
from harness.keeper_driver import FactoryDriver, Observation, StartBlocked
from harness.keeper_prepare import (
    Base,
    checked,
    digests,
    hold_path,
    hold_state,
    lease_path,
    prepare,
    reminder,
    seen_path,
    set_stop_at,
    snapshot,
)
from harness.keeper_pull import UNREACHABLE, PullRequest, Undecided
from harness.keeper_request import NO_ANSWER, obtain
from harness.keeper_source import (
    FileSource,
    Refused,
    SourceUnavailable,
    Task,
    WorkSource,
    locked,
    now,
    read,
    run_name,
    save,
    stamp,
)
from harness.keeper_validation import Validation

__all__ = [
    "Keeper",
    "FactoryDriver",
    "FileSource",
    "Task",
    "WorkSource",
    "Refused",
    "SourceUnavailable",
    "StartBlocked",
    "Observation",
    "PullRequest",
    "Undecided",
    "RunDriver",
    "hold_state",
]

FINAL = {"stopped", "lost", "failed", "finished"}
# Over, with nothing left running, but its pull request still has to be settled by somebody.
RESTING = {"review", "undecided"}
WAIT = {"waiting", "parked", "limit", *RESTING}
# What this machine's settings refuse, whichever task is next. Each is a `StartBlocked` kind.
MACHINE = ("validator-unsupported", "setup-refused")
# What the source may still lack before it takes a finished build. None of it loses the claim.
LACKS = {
    "commit-needed", "no-draft", "wrong-commit", "not-validated", "receipts-unsupported",
    "contract-not-landed", "coding-waits",
}


class RunDriver(Protocol):
    def check(self) -> None:
        """Raise `StartBlocked` if this machine's settings can start no run at all."""
        ...

    def start(self, name: str, *, task_file: Path, repo: Path) -> None: ...
    def resume(self, name: str) -> None: ...
    def observe(self, name: str) -> Observation: ...
    def pull_request(self, name: str) -> PullRequest | None: ...
    def draft(self, name: str) -> PullRequest | None: ...
    def recover(self, name: str) -> PullRequest | None: ...
    def validation(self, name: str, commit: str) -> Validation: ...
    def left(self, name: str, url: str | None) -> PullRequest | None: ...
    def built(self, repo: Path, branch: str) -> str | None: ...
    def deliver(self, name: str, text: str) -> None: ...
    def stop(self, name: str) -> None: ...
    def foreign(self) -> int: ...


def temporary(home: Path) -> bool:
    roots = (*defaults.TEMPORARY_ROOTS, os.getenv("TMPDIR"))
    return any(home.is_relative_to(Path(p).resolve()) for p in roots if p)


def _accepted(run: dict) -> bool:
    """A startup question may block every clone, so only accepted runs can yield a slot."""
    return hold_state(Path(run["run_root"])) == "accepted"


class ReleasePending(Exception):
    """The run is stopped, but its source did not answer, so the task is still claimed."""


def free(path: Path) -> int:
    return shutil.disk_usage(path).free


class Keeper:
    def __init__(
        self,
        home: Path,
        source: WorkSource,
        driver: RunDriver,
        *,
        worker: str,
        slots: int = defaults.SLOTS,
        clock: Callable[[], datetime] = now,
        disk_free: Callable[[Path], int] = free,
        quiet_seconds: int = defaults.QUIET,
        answer_seconds: int = defaults.ANSWER,
        max_restarts: int = defaults.RESTARTS,
        lease_seconds: int = defaults.LEASE,
        min_free_bytes: int = defaults.FREE,
        sleep_gap_seconds: int = defaults.SLEEP_GAP,
        allow_temporary_home: bool = False,
    ) -> None:
        self.home = home.resolve()
        if temporary(self.home) and not allow_temporary_home:
            raise Refused("temporary-home")
        if lease_seconds < defaults.SHORTEST_LEASE:
            raise Refused("lease-too-short", {"shortest": defaults.SHORTEST_LEASE})
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.home / defaults.STATE
        self.source, self.driver, self.worker = source, driver, worker
        self.clock, self.disk_free = clock, disk_free
        self.slots, self.floor, self.lease = slots, min_free_bytes, lease_seconds
        self.quiet, self.answer, self.maximum = quiet_seconds, answer_seconds, max_restarts
        self.gap = sleep_gap_seconds

    @contextmanager
    def _urgent(self, *, write=True):
        """The session of a command that must not wait for every free slot to be filled first."""
        with locked(self.home / defaults.WAITING_LOCK, fcntl.LOCK_SH), self._session(write=write):
            yield

    def _someone_waits(self) -> bool:
        try:
            with locked(self.home / defaults.WAITING_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB):
                return False
        except BlockingIOError:
            return True

    def _same_source(self):
        """Another ledger can use the same task names, so runs of one never report to another."""
        name = getattr(self.source, "identity", None)
        # Older homes recorded the resolved task file path, which is its source identity.
        known = self.data.get("source", self.data.get("tasks"))
        if known and name != known and self._open():
            raise Refused("another-source", {"source": known})
        if known and name != known:
            # What the last source said is not this one's word, nor are the runs it planned.
            self.data.pop("copied_at", None)
            self.data.pop("silent", None)
            # Task IDs belong to the old source. Keep only episodes with no task in _once's key.
            self.data["episodes"] = [key for key in self.data["episodes"] if key[1] is None]
            for run in self.runs.values():
                run.setdefault("planned_by", known)
        self.data["source"] = name

    def _open(self) -> bool:
        return bool(self._live() or self.pending or any(map(self._owes, self.runs.values())))

    def use(self, **chosen: str | None) -> None:
        """Record which work source this home reads, for the commands that do not name it."""
        with self._session():
            if chosen.get("tasks") and self.data.get("planner"):
                # Two places would then say who has a task. Another home can use a file.
                raise Refused("planned-by-synedrion", {"source": self.data["planner"]})
            before = {key: self.data.get(key) for key in chosen}
            # A home from before sources had names shows only which file it was started with.
            if "source" not in self.data and any(before.values()):
                if before != chosen and self._open():
                    raise Refused("another-source", {"source": next(filter(None, before.values()))})
            self._same_source()
            for key, path in chosen.items():
                self.data.pop(key, None)
                if path:
                    self.data[key] = path

    @contextmanager
    def _session(self, *, write=True):
        with locked(self.home / defaults.STATE_LOCK):
            self.data = read(self.path, dict(paused=False, slots=self.slots, runs={}, episodes=[]))
            self.conditions: list = []
            self.blocked = self.offline = False
            # Runs whose claim nobody could confirm in this pass.
            self.unverified: dict = {}
            self.runs = self.data["runs"]
            # Claims asked for with no known answer, or whose return has not been confirmed.
            self.pending = self.data.setdefault("pending", {})
            self.retries = self.data.setdefault("retries", {})
            self._upgrade()
            for run in self.runs.values():
                run["since"] = stamp(datetime.fromisoformat(run["since"]))
            self.time = self.clock()
            self.seconds = self.time.timestamp()
            yield
            if write:
                save(self.path, self.data)

    def _upgrade(self):
        """Take over what a version that did not name its runs yet left on this machine."""
        for run in self.runs.values():
            run.setdefault("run", defaults.UNNAMED)
        for asked in self.pending.values():
            if "run" not in asked:
                # Nothing runs for it, so it goes back and is asked for again under a name.
                asked.update(run=defaults.UNNAMED, note=asked["note"] or "keeper upgraded")

    def event(self, kind: str, run: dict | None = None, /, **detail: object) -> None:
        row = run or {}
        entry = dict(
            schema="factory-keeper-event/1",
            ts=stamp(self.clock()),
            kind=kind,
            workstream=row.get("workstream"),
            task=row.get("task"),
            detail=detail,
        )
        with (self.home / defaults.EVENTS).open("a") as stream:
            stream.write(json.dumps(entry) + "\n")

    def _once(self, kind, run=None, /, **detail):
        about_one = (
            kind in {"start-refused", "not-confirmed-stopped"}
            and detail.get("reason") not in MACHINE  # Whichever task is next, it is the same news.
        )
        task = (run or {}).get("task") if about_one else None
        key = [kind, task, detail.get("reason") or detail.get("cause")]
        if key not in self.data["episodes"] and key not in self.conditions:
            self.event(kind, run, **detail)
        self.conditions.append(key)

    def _record_error(self, run: dict, where: str, exc: Exception) -> None:
        failures = self.data.setdefault("errors", [])
        key = [run["workstream"], where]
        if key not in failures:
            self.event("keeper-error", run, where=where, error=type(exc).__name__)
            failures.append(key)
            # Operator commands can leave the state lock via an exception.
            save(self.path, self.data)

    @contextmanager
    def _step(self, run: dict, where: str):
        """A failed operation stays in one episode until that operation succeeds."""
        try:
            yield
        except (Refused, SourceUnavailable, StartBlocked, Undecided):
            raise
        except Exception as exc:
            self._record_error(run, where, exc)
            raise
        else:
            failures = self.data.get("errors", [])
            key = [run["workstream"], where]
            if key in failures:
                failures.remove(key)

    def _observe(self, run: dict) -> Observation:
        with self._step(run, "observe"):
            return self.driver.observe(run["workstream"])

    def _deliver(self, run: dict, text: str) -> None:
        with self._step(run, "deliver"):
            self.driver.deliver(run["workstream"], text)

    def _stop(self, run: dict) -> None:
        with self._step(run, "stop"):
            self.driver.stop(run["workstream"])
        # The driver returns only once it saw every process of the run gone.
        run["stopped"] = True

    def _live(self):
        return {n: r for n, r in self.runs.items() if r["state"] not in FINAL}

    def _find(self, name):
        live = self._live()
        name = run_name(name)
        if name not in live:
            raise Refused("unknown-workstream", {"live": list(live)})
        return live[name]

    def _occupied(self, foreign):
        return foreign + sum(r["state"] not in {"parked", *RESTING} for r in self._live().values())

    def list(self) -> dict:
        with self._session():
            foreign = self.driver.foreign()
            fields = (
                "workstream full_name task state restarts since question branch run_root "
                "pull_request reason retry_of retried_as"
            ).split()
            return dict(
                paused=self.data["paused"],
                slots=self.data["slots"],
                foreign=foreign,
                occupied=self._occupied(foreign),
                # Who has each task is the source's word. This is what it said, and when.
                copy_of=self.data.get("source"),
                copied_at=self.data.get("copied_at"),
                silent=self.data.get("silent", []),
                retries=[
                    dict(task=key, name=q["name"], retry_of=q["retry_of"])
                    for key, q in self.retries.items()
                ],
                runs=[
                    {k: r.get(k) for k in fields}
                    | {"planned_by": r.get("planned_by", self.data.get("source"))}
                    for r in self.runs.values()
                ],
            )

    def _pause(self, value):
        if self.data["paused"] != value:
            self.data["paused"] = value
            self.event("paused" if value else "unpaused")

    def pause(self) -> None:
        with self._urgent():
            self._pause(True)

    def unpause(self) -> None:
        with self._session():
            self._pause(False)

    def say(self, name: str, text: str) -> None:
        with self._session():
            run = self._find(name)
            self._deliver(run, text)
            self.event("say", run, sha256=hashlib.sha256(text.encode()).hexdigest())

    def accept(self, name: str, *, by: str, source: str) -> None:
        with self._session():
            run = self._find(name)
            if self._observe(run).explained is False:
                raise Refused("not-explained")
            save(hold_path(Path(run["run_root"])), dict(state="accepted", by=by, source=source))
            if run["state"] in {"held", "quiet"}:
                self._state(run, "working")
            self.event("accepted", run, by=by, source=source)
            save(self.path, self.data)
            self._deliver(
                run, "The operator accepted your explanation. The author hold is released."
            )

    def retry(self, name: str) -> str:
        """Reserve a new branch without moving the old branch or claiming its task."""
        with self._urgent(write=False):
            old = self.runs.get(run_name(name))
            if not old:
                names = [n for n, r in self.runs.items() if r["state"] in FINAL - {"finished"}]
                raise Refused("unknown-workstream", {"retryable": names})
            key = old["task"]
            queued = self.retries.get(key)
            if queued and queued["retry_of"] == old["workstream"]:
                return queued["name"]
            self._same_source()
            source = self.data["source"]
            if old.get("planned_by", source) != source:
                raise Refused("another-source")
            if key in self.pending or any(
                r["task"] == key and (r["state"] not in FINAL or self._owes(r))
                for r in self.runs.values()
            ):
                raise Refused("running-here")
            if any(r["state"] == "finished" for r in self._history(key, old.get("request"))):
                raise Refused("already-finished")
            entry = snapshot(self.home, old, self.runs, self.retries)
            entry["closed"] = self._check_previous(old, Path(entry["repo"]))
            detail = dict(name=entry["name"], head=entry["head"], branch=old["branch"])
            if queued:
                self.runs[queued["retry_of"]].pop("retried_as", None)
                detail["replaced"] = queued["name"]
            entry.update(source=source, request=old.get("request"))
            self.retries[key] = entry
            old["retried_as"] = entry["name"]
            self.event("retry", old, **detail)
            save(self.path, self.data)
            return entry["name"]

    def _check_previous(self, old: dict, repo: Path) -> str | None:
        """Check each branch through a surviving checkout, even for deleted siblings."""
        closed = None
        for run in self._history(old["task"], old.get("request")):
            try:
                url = self.driver.built(repo, run["branch"])
                if url:
                    raise Refused("pull-request-exists", {"pull_request": url})
                pull = self.driver.left(run["workstream"], run.get("pull_request"))
            except Undecided as exc:
                raise Refused(UNREACHABLE) from exc
            if pull and pull.state != "CLOSED":
                raise Refused("pull-request-exists", {"pull_request": pull.url})
            if pull and run is old:
                closed = pull.url
        return closed

    def _history(self, key, request):
        source = self.data["source"]
        return [r for r in self.runs.values() if r["task"] == key
                and r.get("planned_by", source) == source and r.get("request") == request]

    def stop(self, name: str) -> None:
        with self._urgent():
            self._same_source()
            if name == "all":
                self._pause(True)
            failed = False
            owed = [r for n, r in self.runs.items() if name in (n, "all") and self._owes(r)]
            for run in owed:
                self._release_stop(run)
                failed = failed or not run.get("stopped")
            named = [] if owed and name != "all" else [name]
            for run in self._live().values() if name == "all" else map(self._find, named):
                try:
                    self._stop(run)
                except Exception as exc:
                    self._error(run, exc)
                    failed = True
                    continue
                run["release_pending"] = True
                self._state(run, "stopped")
                self.event("stop", run, branch=run["branch"])
                save(self.path, self.data)
                self._release_stop(run)
                owed.append(run)
            save(self.path, self.data)
            if failed:
                raise RuntimeError("could not stop every requested run")
            if any(map(self._owes, owed)):
                raise ReleasePending

    @staticmethod
    def _owes(run) -> bool:
        return bool(run.get("release_pending"))

    def _release_stop(self, run):
        try:
            if not run.get("stopped"):  # An older keeper did not note what it saw.
                self._stop(run)
            self._release(run, "operator stopped")
        except Refused as exc:
            print("factory keeper: release", run["workstream"], exc.reason, file=sys.stderr)
        except Exception as exc:
            self._error(run, exc)
            return
        run.pop("release_pending", None)

    def break_glass(self, task: str, *, run: str, by: str, why: str) -> None:
        """Take a task from a machine that is gone. Its run may still be going there."""
        with self._session():
            self._same_source()
            if task in self.pending or any(r["task"] == task for r in self._live().values()):
                raise Refused("running-here")
            self.source.break_glass(task, run=run, by=by, why=why)
            self.event("break-glass", dict(task=task), run=run, by=by, why=why, may_overlap=True)

    def _release(self, r, note):
        self._hand_back(r["task"], r["branch"], note, self._verified(r))

    def _hand_back(self, task, branch, note, run):
        def release(stopped):
            self.source.release(task, self.worker, note=note, branch=branch, stopped=stopped)

        try:
            release(run)
        except Refused as exc:
            if exc.reason != "nothing-kept":
                raise
            release(None)  # The word that this claim is kept never arrived.

    @staticmethod
    def _verified(r):
        """This run's name once it was seen to stop, which is what ends a kept claim."""
        return r["run"] if r.get("stopped") else None

    def _state(self, r, state):
        if r["state"] != state:
            r.update(state=state, since=stamp(self.time), changed=self.seconds)
            if state not in RESTING:
                r["reason"] = None
            if state in FINAL:
                # The claim is over, so what an operator does with the run is their own.
                for path in (lease_path, seen_path):
                    path(Path(r["run_root"])).unlink(missing_ok=True)

    def tick(self) -> None:
        with self._session():
            self._same_source()
            self.data["slots"] = self.slots
            slept = self.seconds - self.data.get("last", self.seconds) > self.gap
            self.data["last"] = self.seconds
            # Check every owner before any restart, even when no progress merits a beat.
            for run in self._live().values():
                self._reconcile(run, self._check_claim, slept)
            for run in self.runs.values():
                if run.get("release_pending"):
                    self._release_stop(run)
            for run in self._live().values():
                if not run.get("lost_to"):
                    self._reconcile(run, self._visit, slept)
            try:
                with self._step(dict(workstream=None), "schedule"):
                    self._schedule()
            except Exception as exc:
                self._error({}, exc)
            self.data["episodes"] = self.conditions

    def _schedule(self):
        space = self.disk_free(self.home)
        if space < self.floor:
            self._once("disk-low", free_bytes=space)
        # Keep source outage episodes accurate even while starts are paused.
        if not self.offline:
            ready = self.source.ready()
            self._report_silent()
            self.data["copied_at"] = stamp(self.clock())
            if self.data.get("synedrion"):
                # It answered, so from here on only it plans this home's work.
                self.data["planner"] = self.data["source"]
            if space >= self.floor and not self.data["paused"] and not self.blocked:
                self._fill(ready)
            for key in list(self.pending):
                self._give_back(key, "not started")

    def _report_silent(self):
        """Say whose word a task waits for when nobody can tell that its run has stopped."""
        mine = {*self.pending, *(r["task"] for r in self._live().values())}
        self.data["silent"] = [row for row in self.source.silent() if row["task"] not in mine]
        for row in self.data["silent"]:
            self._once(
                "not-confirmed-stopped",
                dict(task=row["task"]),
                holder=row["holder"],
                run=row["run"],
                since=row["since"],
            )

    def _reconcile(self, run, operation, *args):
        try:
            if run.get("lost_to"):
                self._lost(run)
            else:
                operation(run, *args)
        except Refused as exc:
            run["lost_to"] = exc.detail.get("holder") or exc.reason
            save(self.path, self.data)
            try:
                self._lost(run)
            except Exception as stop_error:
                self._error(run, stop_error)
        except Exception as exc:
            self._error(run, exc)
        save(self.path, self.data)

    def _error(self, run, exc):
        if isinstance(exc, SourceUnavailable):
            self.offline = True
            self._once("source-unreachable", cause=exc.cause)
        elif isinstance(exc, StartBlocked):
            self.blocked = True
            if exc.kind in MACHINE:
                self._once("start-refused", run, **{**exc.detail, "reason": exc.kind})
            else:
                self._once("sign-in-needed", run)
        else:
            # Provider exceptions can contain prompts. Correlate by call site instead.
            frame = extract_tb(exc.__traceback__)[-1]
            print(
                "factory keeper:",
                run.get("workstream"),
                type(exc).__name__,
                f"{Path(frame.filename).name}:{frame.lineno} ({frame.name})",
                file=sys.stderr,
            )

    def _lost(self, r):
        self._stop(r)
        try:
            # Refused for another reason than a new holder, such as changed terms.
            if self.source.holder(r["task"]) == self.worker:
                self._release(r, f"stopped: {r['lost_to']}")
        except Refused:
            pass
        self._state(r, "lost")
        self.event("claim-lost", r, holder=r["lost_to"])

    def _beat(self, r, waiting):
        try:
            self._own(r)
            self._renew(r, waiting)
            r["waiting"] = waiting
            r.pop("beat_due", None)
        except SourceUnavailable as exc:
            r["beat_due"] = True
            self._error(r, exc)

    def _own(self, r):
        """Raise unless this pass confirmed that the claim is this keeper's."""
        if r["workstream"] in self.unverified:
            raise self.unverified[r["workstream"]]

    def _held_from(self, r, time):
        """Count a lease from before it was asked for, so it never ends sooner than thought."""
        r["stop_at"] = time + self.lease - defaults.FENCE
        set_stop_at(Path(r["run_root"]), r["stop_at"])

    def _confirm(self, r):
        """Claim again on the very terms offered, for they can have moved or been withdrawn."""
        time = self.clock().timestamp()
        self.source.claim(
            r["task"],
            self.worker,
            branch=r["branch"],
            lease_seconds=self.lease,
            revision=r.get("revision"),
            keep=r["run"],
        )
        self._held_from(r, time)

    def _renew(self, r, waiting=False):
        time = self.clock().timestamp()
        # Kept, because from here on the run can outlive its keeper, its watcher and its lease.
        r["newer"] = self.source.beat(
            r["task"], self.worker, note=r["note"], waiting=waiting, keep=r["run"]
        )
        self._held_from(r, time)

    def _due(self, r):
        """Read the clock again each time: one pass can clone or start for many minutes."""
        return self.clock().timestamp() >= r["stop_at"]

    def _check_claim(self, r, slept):
        """Confirm the claim, taking a lapsed one back on this run's own terms, or stop it."""
        due = self._due(r)
        if due and slept:
            # Nobody was here to renew the claim, which says nothing about the run.
            r["excused"] = True
        try:
            holder = self.source.holder(r["task"])
            lapsed = self.clock().timestamp() >= r["stop_at"] + defaults.FENCE
            if holder is None or (holder == self.worker and lapsed):
                self._confirm(r)
            elif holder != self.worker:
                raise Refused("held-by", {"holder": holder})
            elif due and slept:
                self._renew(r)
        except SourceUnavailable as exc:
            self.unverified[r["workstream"]] = exc
            self._error(r, exc)
            if due and (r["state"] not in {"dead", *RESTING} or r.get("launching")):
                r["excused"] = True
                self._stop(r)
                self._state(r, "dead")
        except Refused as exc:
            if exc.reason != "already-done" or "evidence" not in r:
                raise
            # The source recorded the work as done, and only its answer was lost.
            self._finished(r)
            return
        if slept:
            r["changed"] = self.seconds
            if r["state"] == "quiet":
                self._state(r, "working")

    def _question(self, r, question):
        if question and question != r["question"]:
            self.event("question", r, **{"from": "run", "text": question})
        r["question"] = question

    def _visit(self, r, slept):
        if r["state"] in FINAL:
            return
        resting = r["state"] in RESTING
        if resting and self.seconds < r["look_at"]:
            self._beat(r, True)
            return
        obs = self._observe(r)
        if resting and not obs.final and not obs.alive:
            if r.get("restart"):
                self._restart(r, r["restart"])
            else:
                self._settle(r, r["ended"])
            self._make_way(r)
            return
        if obs.final:
            self._finish(r, obs)
            self._make_way(r)
            return
        if r.get("launching"):
            # That launch never finished, so nothing may be watching what it left running.
            self._own(r)
            self._state(r, "dead")
            self._restart(r, r["launching"])
            return
        changed = obs.progress != r["progress"]
        if changed:
            r.update(progress=obs.progress, changed=self.seconds)
            # A ledger that sees the same note twice counts the run as not moving.
            r["note"] = f"progress {obs.progress[: defaults.MARK]}"
        if obs.alive:
            r.pop("excused", None)
        previous = r["state"]
        self._question(r, obs.question)
        held = not _accepted(r)
        if obs.usage_limit:
            if previous != "limit":
                self.event("limit", r)
            self._state(r, "limit")
        elif not obs.alive:
            self._state(r, "dead")
        elif obs.question and (held or not changed or previous == "parked"):
            self._state(r, "parked" if previous == "parked" and not held else "waiting")
        elif changed or previous != "quiet":
            self._state(r, "held" if held else "working")
        if previous == "parked" and r["state"] != "parked":
            self.event("unparked", r)
        waiting = r["state"] in WAIT
        if waiting or r.get("waiting"):
            r["note"] = r["state"]
        if changed or r.get("beat_due") or waiting or r.get("waiting"):
            self._beat(r, waiting)
        age = self.seconds - r["changed"]
        if r["state"] == "dead":
            self._restart(r, "claim-ended" if r.get("excused") else "dead")
        elif self._due(r):
            # Nothing renewed the claim, so this run ends before anyone else can start.
            self._stop(r)
            self._state(r, "dead")
            self._restart(r, "no-progress")
        # A held run with no open question is waiting for nobody, so it is asked too.
        elif r["state"] in {"held", "working"} and age >= self.quiet and not slept:
            # Background work that never ends, such as a server left running, must not keep a
            # finished run open. So this asks even then, and the Validator can still carry on.
            draft = self._open_draft(r) if obs.turn_over and not held else None
            self._ask(r, defaults.ASK_HELD if held else defaults.ASK, draft)
            self._state(r, "quiet")
        elif r["state"] == "quiet" and age >= self.answer:
            self._own(r)
            self._stop(r)
            self._state(r, "dead")
            self._restart(r, "no-answer")
        elif r["state"] == "working" and not changed and self.seconds >= r.get("look_at", 0):
            # A finished Validator can forget to close its run. It hears this once for each commit.
            r["look_at"] = self.seconds + defaults.LOOK
            draft = self._open_draft(r) if obs.idle else None
            if draft and r.get("reminded") != [draft.url, draft.head]:
                self._ask(r, defaults.ASK, draft)

    def _ask(self, r, text, draft=None):
        if draft:
            text = defaults.ASK_DRAFT.format(url=draft.url)
        self._deliver(r, text)
        if draft:
            r["reminded"] = [draft.url, draft.head]
        self.event("question", r, **{"from": "keeper", "text": text})
        # The keeper's own inbox append cannot answer its question.
        r["progress"] = self._observe(r).progress

    def _open_draft(self, r):
        """The open draft that this run is proven to have opened."""
        try:
            with self._step(r, "draft"):
                return self.driver.draft(r["workstream"])
        except Exception:
            # Another commit, another run's, or no answer. `_step` noted anything unexpected, and
            # none of it may keep a quiet run from being asked.
            return None

    @staticmethod
    def _make_way(r):
        """Give up a build that waits for somebody once its ticket has a newer revision.

        The source can never finish it now, and lets the newer one start only after this claim.
        Its pull request stays as it is."""
        if r["state"] in RESTING and r.get("newer") and r["reason"] != UNREACHABLE:
            raise Refused("revision-superseded")

    def _finish(self, r, obs):
        if obs.completion_issue:
            self._rest(
                r, "undecided", reason=obs.completion_issue,
                pull_request=r.get("pull_request"),
            )
        elif obs.completed and self.source.receipts:
            # The checks were green once. A receipt is for what the pull request holds now.
            self._settle(r, "closed without completion evidence", obs.completed)
        elif obs.completed:
            self._complete(r, obs.completed, obs.completed_commit)
        else:
            # Closing a run is not finishing its task. Nothing that depends on it may start.
            self._settle(r, "closed without completion evidence")

    def _settle(self, r, ended, completed=None):
        """A run that is over left a pull request, or nothing. Only the second is a failure."""
        self._own(r)
        r.update(ended=ended, restart=None)
        try:
            pull = self._look(r, self.driver.pull_request)
        except Undecided as exc:
            self._undecided(r, exc)
            return
        if pull is None and completed:
            self._complete(r, completed)  # No head to confirm, so there is no commit to send.
        elif pull is None or pull.state == "CLOSED":
            r["note"] = ended if pull is None else f"its pull request {pull.url} was closed"
            self._fail(r)
        elif pull.completed:
            self._complete(r, pull.completed, pull.completed_commit, pull.url)
        else:
            self._rest(r, "review", pull_request=pull.url, head=pull.head)
            try:
                self.source.draft(r["task"], self.worker, commit=pull.head, link=pull.url)
            except Refused as exc:
                if exc.reason != "receipts-unsupported":
                    raise

    def _look(self, r, look):
        with self._step(r, "pull-request"):
            pull = look(r["workstream"])
        if pull and pull.adopted:
            r["pull_request"] = pull.url
            self.event("adopted", r, pull_request=pull.url, head=pull.head)
        return pull

    def _undecided(self, r, exc):
        if r["state"] in RESTING and exc.reason == UNREACHABLE:
            # Not hearing from GitHub changes nothing about what it said before.
            r["look_at"] = self.clock().timestamp() + defaults.LOOK
            self._beat(r, True)
        else:
            self._rest(r, "undecided", reason=exc.reason, pull_request=exc.url)

    def _rest(self, r, state, **detail):
        """Keep the task, so nobody builds it again, but not the slot, the seats or a question."""
        if r["state"] not in RESTING:
            self._stop(r)
            r.pop("launching", None)
        known = (r["state"], r.get("reason"))
        r.update(
            question=r["question"] if r.get("restart") else None,
            reason=detail.get("reason"),
            pull_request=detail.get("pull_request"),
            look_at=self.clock().timestamp() + defaults.LOOK,
        )
        if (state, r["reason"]) != known:
            self.event("awaiting-review" if state == "review" else state, r, **detail)
        self._state(r, state)
        r["note"] = r["reason"] if r["reason"] in defaults.WAITS else state
        self._beat(r, True)

    def _complete(self, r, completed, commit=None, link=None):
        self._own(r)
        r["evidence"] = f"Run {r['workstream']}: {completed}"
        # Finishing also gives up the paths, so nothing of the run may still touch them.
        self._stop(r)
        save(self.path, self.data)
        try:
            if commit:
                self.source.draft(r["task"], self.worker, commit=commit, link=link)
            self.source.done(
                r["task"], self.worker, evidence=r["evidence"],
                stopped=self._verified(r), commit=commit,
            )
        except Refused as exc:
            if exc.reason not in LACKS:
                raise
            # The source has NOT accepted completion. Keep the claim and its
            # paths, and report the missing receipt instead of releasing work.
            r.pop("evidence", None)
            detail = dict(reason=exc.reason, pull_request=link or r.get("pull_request"))
            if exc.reason == "not-validated":
                found = self.driver.validation(r["workstream"], commit)
                detail.update(reason=found.reason, commit=commit, results=list(found.results))
            self._rest(r, "undecided", **detail)
            return
        self._finished(r)

    def _finished(self, r):
        self._state(r, "finished")
        self.event("finished", r, evidence=r["evidence"])

    def _fail(self, r):
        self._own(r)
        # Whoever takes the task next must not find any part of this run still going.
        self._stop(r)
        self._release(r, r["note"])
        self._state(r, "failed")
        self.event("failure", r, branch=r["branch"], note=r["note"], restarts=r["restarts"])

    def _launch(self, r, step, why, begin):
        """Start a run under the claim just renewed, and stop it if that outlasted the claim."""
        r.update(launching=why, stopped=False)
        save(self.path, self.data)
        with self._step(r, step):
            begin()
        late = self._due(r)
        if late:
            self._stop(r)
            r["excused"] = True
            self._state(r, "dead")
        del r["launching"]
        return not late

    def _restart(self, r, why):
        name = r["workstream"]
        # A run stopped only because its claim could not be renewed did nothing wrong, and
        # neither did one whose keeper ended while starting it.
        spent = why not in {"claim-ended", "interrupted"}
        if spent and r["restarts"] >= self.maximum:
            self._settle(r, r["note"])
            return
        folder = self.home / defaults.HANDOVER / name
        if r.get("handover", {}) not in ({}, digests(folder, r["order"])):
            self._settle(r, "the private handover copy changed")
            return
        self._own(r)
        try:
            self._look(r, self.driver.recover)
        except Undecided as exc:
            # A resumed run that does not know of its pull request could open another.
            r["restart"] = why
            self._undecided(r, exc)
            return
        if r["state"] in RESTING:
            r["restart"] = None
            self._state(r, "dead")
        self._renew(r)
        if not r.get("stopped"):
            # A Validator that is gone does not show that its lanes are.
            self._stop(r)
        try:
            launched = self._launch(r, "resume", why, lambda: self.driver.resume(name))
        except StartBlocked:
            raise  # It waits for a person, however long that takes.
        except Exception as exc:
            obs = self._observe(r)
            if isinstance(exc, ValueError) and obs.final:
                self._finish(r, obs)
                return
            r["tries"] = r.get("tries", 0) + 1
            if r["tries"] < defaults.START_TRIES:
                raise
            self._settle(r, "could not be started again")
            return
        r["tries"] = 0
        r["restarts"] += spent
        if not launched:
            return
        self._state(r, "held" if hold_state(Path(r["run_root"])) == "held" else "working")
        self.event("restart", r, attempt=r["restarts"], why=why)
        text = reminder(self.home / defaults.HANDOVER / name, r["order"])
        if r.get("pull_request"):
            text += (
                f". This run already opened {r['pull_request']}, and its record names it. "
                "Continue with that one and open no other"
            )
        self._deliver(r, text)

    def _fill(self, ready: Sequence[Task]) -> None:
        foreign = self.driver.foreign()
        # A claim whose answer was lost comes first: nobody offers its task again.
        asked = [Task.unpacked(p["task"]) for p in self.pending.values() if not p["note"]]
        # A remote that hangs is not asked again for every task, or live runs lose their claims.
        silent = set()
        for task in [*asked, *ready]:
            if self.blocked or self.offline or self._someone_waits():
                break
            retry = self.retries.get(task.id)
            if retry and (
                retry["source"] != self.data["source"] or retry["request"] != task.request
            ):
                retry = None
            if retry:
                task = replace(task, workstream=retry["name"], full_name=retry["full_name"])
            if any(self._built_here(r, task, retry) for r in self.runs.values()):
                continue
            park = None
            if self._occupied(foreign) >= self.slots:
                park = next(
                    (r for r in self.runs.values() if r["state"] == "waiting" and _accepted(r)),
                    None,
                )
                if not park or self._occupied(foreign) > self.slots:
                    break
            task = task.named()
            row = dict(task=task.id, workstream=task.workstream, full_name=task.full_name)
            try:
                self.driver.check()  # Before the claim, which every pass would only hand back.
                reserved = {q["name"] for q in self.retries.values() if q is not retry}
                contents = checked(task, self.runs.keys() | reserved)
                root = self.home / defaults.RUNS / task.workstream
                clone = self.home / defaults.REPOS / task.workstream
                # Never adopt a hand-started run just because its name matches. An earlier run
                # of the keeper's can have left its hold, so the record must name its clone too.
                if root.exists() and (
                    hold_state(root) == "none"
                    or read(root / defaults.RECORD, {"repository": str(clone)})["repository"]
                    != str(clone)
                ):
                    raise Refused("name-in-use")
                branch = defaults.BRANCH_PREFIX + task.workstream
                if retry:
                    if not Path(retry["repo"]).is_dir() and not clone.is_dir():
                        raise Refused("old-clone-missing")
                    self._check_previous(self.runs[retry["retry_of"]], task.repo)
                branches = [branch]
                if task.request:
                    # An older keeper put every revision here, so this can be a build of this one.
                    branches.append(defaults.BRANCH_PREFIX + run_name(task.id))
                for built in branches:
                    if url := self.driver.built(task.repo, built):
                        raise Refused("pull-request-exists", {"pull_request": url})
                if task.repo in silent:
                    raise Refused(NO_ANSWER)
                base = obtain(self.home, task)
                if base.document is not None:
                    if defaults.DOCUMENT in contents:
                        raise Refused("handover-incomplete", {"reserved": defaults.DOCUMENT})
                    contents[defaults.DOCUMENT] = base.document
            except StartBlocked as exc:
                self._error(row, exc)
                break
            except Undecided as exc:
                self._once("start-refused", row, reason=exc.reason)
                continue
            except Refused as exc:
                if exc.reason == NO_ANSWER:
                    silent.add(task.repo)
                self._once("start-refused", row, reason=exc.reason, **exc.detail)
                continue
            except Exception as exc:
                self._record_error(row, "prepare", exc)
                self._error(row, exc)
                continue
            if not self._claim(task, branch):
                continue
            try:
                self._start(task, row, branch, contents, base, retry)
                if park and row["state"] in {"held", "waiting"}:
                    self._state(park, "parked")
                    self.event("parked", park)
            except Refused as exc:
                self._once("start-refused", row, reason=exc.reason, **exc.detail)
                self._give_back(task.id, exc.reason)
            except Exception as exc:
                self._error(row, exc)
                if task.workstream not in self.runs:
                    self._give_back(task.id, "start failed")

    def _built_here(self, r, task, retry):
        """Open work blocks all revisions. History counts only for its source and revision."""
        if r["task"] != task.id:
            return False
        if r["state"] not in FINAL or self._owes(r):
            return True
        if retry and r["state"] != "finished":
            return False
        source = self.data["source"]
        return r.get("planned_by", source) == source and r.get("request") == task.request

    def _claim(self, task, branch):
        """Claim one task, first noting it down in case the answer never comes."""
        repeated = task.id in self.pending
        run = self.pending.get(task.id, {}).get("run", defaults.UNNAMED)
        if run == defaults.UNNAMED:
            run = f"{task.workstream}-{uuid4().hex}"
        self.pending[task.id] = dict(task=task.packed(), branch=branch, note=None, run=run)
        save(self.path, self.data)
        try:
            self.source.claim(
                task.id,
                self.worker,
                branch=branch,
                lease_seconds=self.lease,
                revision=task.revision,
            )
        except Refused as exc:
            if repeated and exc.detail.get("holder") == self.worker:
                self.source.beat(task.id, self.worker, note="held")
                return True
            if repeated:
                self._give_back(task.id, exc.reason)
            else:
                del self.pending[task.id]
            return False
        return True

    def _give_back(self, key, note):
        """Release a claim that starts nothing. It stays noted until the source confirms."""
        self.pending[key]["note"] = note
        save(self.path, self.data)
        try:
            if self.source.holder(key) == self.worker:
                # A task noted here has no run, or one that was seen to stop.
                asked = self.pending[key]
                self._hand_back(key, asked["branch"], note, asked["run"])
        except Refused:
            pass
        del self.pending[key]
        save(self.path, self.data)

    def _start(self, task, r, branch, contents, base: Base, retry=None):
        name = task.workstream
        r.update(
            run=self.pending[task.id]["run"],
            branch=branch,
            run_root=str(self.home / defaults.RUNS / name),
            restarts=0,
            question=None,
            state="held",
            since=stamp(self.time),
            changed=self.seconds,
            note="held",
            progress="",
            order=list(contents),
            revision=task.revision,
            request=task.request,
        )
        with self._step(r, "prepare"):
            file, repo, base = prepare(self.home, task, contents, branch, base, retry)
        r["handover"] = digests(file.parent.parent / defaults.HANDOVER / name, r["order"])
        # During a slow clone the claim can end, and the approval can be withdrawn.
        self._confirm(r)
        if retry:
            r["retry_of"] = self.retries.pop(task.id)["retry_of"]
        self.runs[name] = r
        asked = self.pending.pop(task.id)
        save(self.path, self.data)
        try:
            self._launch(
                r,
                "start",
                "interrupted",
                lambda: self.driver.start(name, task_file=file, repo=repo),
            )
        except Exception:
            try:
                self._stop(r)
            except Exception as exc:
                # Part of it may still run, so the claim stays and the next pass tries again.
                self._error(r, exc)
            else:
                del self.runs[name]
                self.pending[task.id] = asked
                if retry:
                    self.retries[task.id] = retry
                save(self.path, self.data)
            raise
        Path(r["run_root"]).mkdir(parents=True, mode=0o700, exist_ok=True)
        named = {"full_name": task.full_name} if task.full_name else {}
        self.event("start", r, branch=branch, run_root=r["run_root"], base=base.commit,
                   newer_on_default_branch=base.newer, **named)
        if r["state"] == "held":
            obs = self._observe(r)
            r["progress"] = obs.progress
            if obs.question and obs.alive and not obs.usage_limit:
                self._question(r, obs.question)
                self._state(r, "waiting")
