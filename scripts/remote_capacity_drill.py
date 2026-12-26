#!/usr/bin/env python3
"""Exercise the dispatch journal through a synthetic transport, never a real provider."""
from __future__ import annotations

import json
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harness.capacity_remote import Assignment, Receipt, RemoteScheduler
from harness.capacity_scope import Lease


class FixtureTransport:
    def __init__(self) -> None:
        self.launched: dict[str, int] = {}
        self.jobs: dict[str, Receipt] = {}

    def launch(self, assignment: Assignment, key: str, *, timeout_s: float) -> Receipt:
        self.launched[key] = self.launched.get(key, 0) + 1
        receipt = Receipt(key, "fixture-" + key[:16], 1, "queued")
        self.jobs[key] = receipt
        if assignment.work_digest == "f" * 64:
            raise TimeoutError("synthetic lost response")
        return receipt

    def observe(self, assignment: Assignment, key: str, job_id: str | None, *,
                timeout_s: float) -> Receipt:
        prior = self.jobs[key]
        receipt = Receipt(key, prior.job_id, prior.seq + 1, "running")
        self.jobs[key] = receipt
        return receipt

    def cancel(self, assignment: Assignment, key: str, job_id: str, *,
               timeout_s: float) -> Receipt:
        prior = self.jobs[key]
        receipt = Receipt(key, prior.job_id, prior.seq + 1, "exited", 0)
        self.jobs[key] = receipt
        return receipt


def main() -> None:
    host, boot = str(uuid.uuid4()), str(uuid.uuid4())
    first = Assignment(Lease(host, boot, "a" * 64, str(uuid.uuid4()), str(uuid.uuid4())),
                       2, "b" * 64)
    second = Assignment(Lease(host, boot, "c" * 64, str(uuid.uuid4()), str(uuid.uuid4())),
                        1, "f" * 64)
    transport = FixtureTransport()
    with tempfile.TemporaryDirectory() as folder:
        broker = RemoteScheduler.provision(
            Path(folder).resolve(), host=host, boot=boot, max_units=2, timeout_s=1,
            transport=transport, admission=lambda a: a in (first, second),
        )
        steps = [broker.submit(first), broker.submit(first), broker.submit(second),
                 broker.poll(first), broker.cancel(first), broker.submit(second),
                 broker.submit(second), broker.poll(second)]
        print(json.dumps({
            "mode": "fixture-only", "states": [row["state"] for row in steps],
            "pool_used": [row["pool_used"] for row in steps],
            "launches": list(transport.launched.values()), "provider_live": False,
        }, sort_keys=True))


if __name__ == "__main__":
    main()
