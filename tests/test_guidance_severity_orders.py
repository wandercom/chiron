"""An invalid severity must never hide or replace another revision's open finding."""

import json
import random
from pathlib import Path
from typing import NamedTuple

import pytest

from harness.run_guidance import assessment_state
from tests.test_run_guidance import guidance_fixture, write_canonical, write_complete_evidence


class Revision(NamedTuple):
    root: Path
    artifacts: Path
    finding: str
    digest: str
    severity: str

    def set_severity(self, value: object) -> None:
        path = self.artifacts / "guidance" / "evidence.json"
        evidence = json.loads(path.read_bytes())
        evidence["findings"][0]["severity"] = value
        write_canonical(path, evidence)

    def check(self, damaged: bool) -> None:
        summary = assessment_state(self.root, self.artifacts)
        assert summary["state"] == "noncompliant"
        assert summary["findings"] == (["guidance-evidence-invalid"] if damaged else [self.finding])
        assert summary["evidence_digest"] == (None if damaged else self.digest)


def open_revision(directory: Path, revision: str, severity: str) -> Revision:
    directory.mkdir()
    root, artifacts, _ = guidance_fixture(directory)
    write_complete_evidence(root, artifacts, revision * 40)
    path = artifacts / "guidance" / "evidence.json"
    evidence = json.loads(path.read_bytes())
    finding_id = f"GUIDE-FINDING-{revision.upper()}"
    evidence["findings"] = [
        {
            "finding_id": finding_id,
            "severity": severity,
            "status": "open",
            "basis": "The output lacks a marker.",
            "resolution_evidence": None,
        }
    ]
    digest = write_canonical(path, evidence)
    return Revision(root, artifacts, finding_id, digest, severity)


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("order", ["ab", "ba"])
@pytest.mark.parametrize(
    "invalid", [[], {}, "unknown", None], ids=["list", "object", "text", "null"]
)
def test_severity_is_local_to_revision(
    tmp_path: Path, seed: int, order: str, invalid: object
) -> None:
    """Reject malformed evidence on each read and recover the original digest after repair."""
    rng = random.Random(seed)
    first, second = rng.sample(["critical", "standard", "cosmetic"], 2)
    severities = {"a": first, "b": second}
    revisions = {}
    for key in order:
        revisions[key] = open_revision(tmp_path / key, key, severities[key])
        for revision in revisions.values():
            revision.check(damaged=False)

    # Shuffle only which revision acts next. Each keeps its own dependent sequence.
    actions = {key: iter(("damage", "reread", "restore", "reread")) for key in order}
    schedule = list(order * 4)
    rng.shuffle(schedule)
    damaged = set()
    for key in schedule:
        action = next(actions[key])
        if action == "damage":
            revisions[key].set_severity(invalid)
            damaged.add(key)
        elif action == "restore":
            revisions[key].set_severity(revisions[key].severity)
            damaged.remove(key)

        for name, revision in revisions.items():
            revision.check(damaged=name in damaged)
