"""Malformed guidance must leave both tasks' verified role views intact."""

import random
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from harness.run_guidance import (
    MARKERS,
    GuidancePlan,
    RunGuidanceError,
    assessment_state,
    projection,
    verify_plan,
)
from tests.test_run_guidance import guidance_fixture

STRATEGY = "testing-strategy.md"


def views(plan: GuidancePlan) -> dict[str, dict[str, Any]]:
    return {role: projection(plan, role) for role in ("coder", "tester")}


def files(directory: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}


class Task:
    def __init__(self, directory: Path) -> None:
        directory.mkdir()
        self.root, self.artifacts, admission = guidance_fixture(directory)
        self.digest = admission["selection_digest"]
        self.path = self.artifacts / STRATEGY
        self.original = self.path.read_text()
        plan = verify_plan(self.root, self.artifacts)
        assert plan is not None
        self.plan = plan
        self.retained = views(plan)
        self.expected = deepcopy(self.retained)
        assert [row["obligation_id"] for row in self.retained["tester"]["obligations"]] == [
            "G-UNSIGNED-REFUSAL"
        ]
        assert {row["obligation_id"] for row in self.retained["coder"]["obligations"]} == {
            "G-ENTRYPOINT",
            "G-PACKAGE-SMOKE",
            "G-UNSIGNED-REFUSAL",
        }

    def revise(self, action: str, revision: int) -> None:
        opening, closing = MARKERS[STRATEGY]
        before, region = self.original.split(opening)
        body, after = region.split(closing)
        if action == "reverse":
            text = before + closing + body + opening + after
        elif action == "omit-open":
            text = before + body + closing + after
        elif action == "omit-close":
            text = before + opening + body + after
        else:
            assert action == "heading"
            _, newline, rest = self.original.partition("\n")
            text = f"# Verification {revision}" + newline + rest
        self.path.write_text(text)

    def check(self, invalid: bool) -> None:
        expected = {
            "state": "noncompliant" if invalid else "routing-verified",
            "findings": ["guidance-application-invalid"] if invalid else [],
            "selection_digest": self.digest,
            "application_digest": None if invalid else self.plan.application_digest,
            "evidence_digest": None,
        }
        original_files = files(self.root)
        for _ in range(2):
            assert assessment_state(self.root, self.artifacts) == expected
            assert files(self.root) == original_files
        if invalid:
            with pytest.raises(RunGuidanceError):
                verify_plan(self.root, self.artifacts)
        else:
            current = verify_plan(self.root, self.artifacts)
            assert current is not None
            assert views(current) == self.expected
        assert self.retained == self.expected
        assert views(self.plan) == self.expected


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("damage", ["reverse", "omit-open", "omit-close"])
def test_marker_failure_is_local_and_read_only(tmp_path: Path, seed: int, damage: str) -> None:
    """Catch an escaping lookup error, a stale refusal after repair, or cross-task edits."""
    tasks = [Task(tmp_path / name) for name in ("first", "second")]
    actions = [iter((damage, "heading")) for _ in tasks]
    schedule = [0, 0, 1, 1]
    random.Random(seed).shuffle(schedule)
    invalid = [False, False]
    for step, index in enumerate(schedule):
        action = next(actions[index])
        tasks[index].revise(action, seed * 10 + step)
        invalid[index] = action == damage
        before = files(tmp_path)
        for i in (index, 1 - index):
            tasks[i].check(invalid[i])
            assert files(tmp_path) == before
