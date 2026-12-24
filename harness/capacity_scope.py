"""Bind a simulated launch to its exact process journal and fenced generation.

The watchdog supplies *negative* evidence, never an assertion that a scope is empty.
No real host has a scope verifier here. The only implementation is an offline drill.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from harness.capacity_pressure import finite, generation

lane_watchdog = importlib.import_module("harness.lane_watchdog")
spawn = importlib.import_module("harness.spawn")


def digest(*parts: object) -> str:
    data = json.dumps(parts, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass(frozen=True)
class Binding:
    key: str
    socket: str
    repository: Path

    @classmethod
    def retained(cls, root: Path, record: dict[str, Any]) -> Binding:
        """After run_record.load has checked schema, name, socket, repository and task."""
        commit, tree = record["resolved_commit"], record["resolved_tree"]
        if (not isinstance(commit, str) or not isinstance(tree, str)
                or len(commit) != len(tree) or len(commit) not in (40, 64)
                or not re.fullmatch("[0-9a-f]+", commit + tree)
                or datetime.fromisoformat(record["created_at"]).tzinfo is None):
            raise ValueError("missing immutable run pins")
        repo = Path(record["repository"]).resolve(strict=True)
        if str(repo) != record["repository"] or root.resolve(strict=True) != root:
            raise ValueError("repository binding changed")
        # A replacement directory at an old path cannot inherit a grant. Neither
        # dirty files nor a moving HEAD changes the retained commit/tree pins.
        directories = [(s.st_dev, s.st_ino) for s in (root.stat(), repo.stat())]
        key = digest("factory-capacity/1", str(root), record, directories)
        return cls(key, record["tmux_socket"], repo)


@dataclass(frozen=True)
class Lease:
    host: str
    boot: str
    run: str
    attempt: str
    scope: str
    revision: int = 0  # advances only when replacing an explicitly fenced seat

    def __post_init__(self) -> None:
        if (any(generation(v) != v for v in (self.host, self.boot, self.attempt, self.scope))
                or not re.fullmatch("[0-9a-f]{64}", self.run)
                or type(self.revision) is not int or self.revision < 0):
            raise ValueError("invalid lease generation")


@dataclass(frozen=True)
class Process:
    pid: int
    pgid: int
    started: str

    def journal(self, role: str) -> dict[str, object]:
        if (type(self.pid) is not int or self.pid <= 1
                or type(self.pgid) is not int or self.pgid <= 1
                or not isinstance(self.started, str) or not self.started.strip()
                or len(self.started) > 128):
            raise ValueError("incomplete process identity")
        return spawn.process_record(role, self.pid, self.pgid, self.started)


@dataclass(frozen=True)
class Owner:
    slot: str
    wrapper: Process
    worker: Process

    def receipt(self) -> dict[str, Any]:
        return {"schema": "factory-worker-process/1", "slot": self.slot,
                "wrapper": self.wrapper.journal("wrapper"),
                "worker": self.worker.journal("worker")}


@dataclass(frozen=True)
class Evidence:
    """The verifier's scoped snapshot includes any unregistered descendants it sees."""

    lease: Lease
    validator: Owner
    orchestrator: Owner
    snapshot: Mapping[int, Mapping[str, Any]] | None
    session_live: bool | None
    healthy: bool
    observed: float
    # These two are independent synthetic scope attestations. No process observation,
    # session state, exit code, clock or caller-supplied configuration can set them.
    seat_fenced: bool = False
    fenced_empty: bool = False

    def journal(self) -> str:
        return json.dumps([self.validator.receipt(), self.orchestrator.receipt()],
                          sort_keys=True, separators=(",", ":"))

    def verify(self, lease: Lease, previous: str | None, now: float, max_age: float, *,
               action: Literal["register", "replace", "live", "recover", "retire"]) -> str:
        """Reject missing, ambiguous and contradictory evidence, including PID reuse."""
        if (self.lease != lease or self.healthy is not True
                or not isinstance(self.snapshot, Mapping)
                or not finite(self.observed) or not finite(now)
                or not 0 <= self.observed <= now or now - self.observed > max_age
                or self.validator.slot != "validator" or self.orchestrator.slot != "orchestrator"):
            raise ValueError("unknown scope or owner")
        journal = self.journal()
        if action == "replace":
            if not previous:
                raise ValueError("missing previous seat registration")
            old, new = json.loads(previous), json.loads(journal)
            old_pids = {old[1][r]["pid"] for r in ("worker", "wrapper")}
            new_pids = {new[1][r]["pid"] for r in ("worker", "wrapper")}
            if old[0] != new[0] or old_pids & new_pids:
                raise ValueError("unverified seat replacement")
        elif action != "register" and previous != journal:
            raise ValueError("stale process receipt")
        seen: set[int] = set()
        for owner in (self.validator, self.orchestrator):
            matched = lane_watchdog.recorded_owners(owner.receipt(), self.snapshot)
            if matched is None:
                raise ValueError("unknown previous owner")
            ended = action == "retire" or (action == "recover" and owner.slot == "orchestrator")
            for proc in (owner.wrapper, owner.worker):
                if proc.pid in seen:
                    raise ValueError("ambiguous process ownership")
                seen.add(proc.pid)
                if ended:
                    # A malformed row, even a null one, cannot count as an absent PID.
                    if proc.pid in self.snapshot:
                        raise ValueError("previous owner present or PID reused")
                    continue
                row = self.snapshot.get(proc.pid)
                if (len(matched) != 2 or not row or row.get("pid") != proc.pid
                        or row.get("pgid") != proc.pgid or not isinstance(row.get("state"), str)
                        or row.get("state", "")[:1] not in ("S", "R", "I", "U", "D")):
                    raise ValueError("missing live owner")
            if not ended:
                parent = self.snapshot[owner.wrapper.pid].get("ppid")
                if (type(parent) is not int or parent in (owner.worker.pid, owner.wrapper.pid)
                        or self.snapshot[owner.worker.pid].get("ppid") != owner.wrapper.pid):
                    raise ValueError("worker outside registered wrapper")
        if any(pid not in seen for pid in self.snapshot):
            raise ValueError("unregistered process in scope")
        if action == "retire":
            if self.fenced_empty is not True or self.session_live is not False:
                raise ValueError("no fenced-empty scope proof")
        elif (self.session_live is not True or self.fenced_empty is not False
              or self.seat_fenced is not (action == "recover")):
            raise ValueError("no matching live session or seat fence")
        return journal


class SyntheticScope(Protocol):
    """Test-only authority injected in process. No command, environment or CLI equivalent."""

    def launch(self, lease: Lease, only: str) -> Evidence: ...

    def observe(self, lease: Lease) -> Evidence: ...
