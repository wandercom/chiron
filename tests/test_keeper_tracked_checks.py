"""Regression for the ticket requiring every named shutdown check on Keeper replay.

The tracking record names the jobs required for shutdown (docs/HARNESS.md:1687-1701).
A ci-green label cannot substitute for exactly one successful observation of each job.
"""

import json

import pytest

from harness import keeper_cli
from harness.keeper_driver import FactoryDriver, completion
from tests.keeper_support import ScriptedDriver, World

URL = "https://github.com/fixture/sample/pull/17"
HEAD = "ab12" * 10
EVIDENCE = f"required checks green on {URL} at {HEAD}"
INVALID = "completion-evidence-invalid"
REQUIRED = ("ci/lint", "ci/test")
LINT = {"workflow": "ci", "name": "lint", "state": "SUCCESS"}
TEST = {"workflow": "ci", "name": "test", "state": "SUCCESS"}
STATUS = {"name": "test", "state": "SUCCESS"}


def save_green(root, expected_checks, checks):
    pr = {"url": URL, "head": HEAD}
    if expected_checks is not None:
        pr["expected_checks"] = expected_checks
    terminal = {"outcome": "ci-green", "evidence": {"pr": pr, "checks": checks}}
    (root / "lifecycle-pr.json").write_text(json.dumps(pr), encoding="utf-8")
    (root / "lifecycle-terminal.json").write_text(json.dumps(terminal), encoding="utf-8")


@pytest.mark.parametrize(
    ("expected_checks", "checks"),
    [
        pytest.param(REQUIRED, [LINT], id="missing-test"),
        pytest.param(REQUIRED, [LINT, LINT, TEST], id="duplicate-lint"),
        pytest.param(REQUIRED, [], id="no-observations"),
        pytest.param(REQUIRED, [LINT, {**TEST, "name": "build"}], id="wrong-job"),
        pytest.param(REQUIRED, [LINT, {**TEST, "workflow": "other"}], id="wrong-workflow"),
        pytest.param(REQUIRED, [LINT, {**TEST, "state": "FAILURE"}], id="failed-test"),
        pytest.param(REQUIRED, [LINT, STATUS], id="status-in-place-of-job"),
        pytest.param(("ci/lint", "/test"), [LINT, TEST], id="job-in-place-of-status"),
        pytest.param(("/test",), [STATUS, {**STATUS, "workflow": ""}], id="duplicate-status"),
    ],
)
def test_invalid_checks_withhold_both_evidence_and_commit(tmp_path, expected_checks, checks):
    """Counting rows can credit the wrong job. Deduplicating them hides ambiguity."""
    save_green(tmp_path, expected_checks, checks)

    result = completion(tmp_path)

    assert result is not None
    assert (result.evidence, result.commit, result.issue) == (None, None, INVALID)


@pytest.mark.parametrize(
    ("expected_checks", "checks"),
    [
        pytest.param(REQUIRED, [TEST, LINT], id="reversed"),
        pytest.param(("ci/test", "/test"), [STATUS, TEST], id="same-name-status-and-job"),
        pytest.param(("/test",), [{**STATUS, "workflow": ""}], id="empty-workflow"),
        pytest.param((), [LINT, LINT], id="empty-configuration"),
        pytest.param(None, [LINT], id="no-configuration"),
    ],
)
def test_green_replay_credits_the_recorded_head(tmp_path, expected_checks, checks):
    """Rejecting reordered, workflow-less or unconfigured green checks would strand a run."""
    save_green(tmp_path, expected_checks, checks)

    result = completion(tmp_path)

    assert result is not None
    assert (result.evidence, result.commit, result.issue) == (EVIDENCE, HEAD, None)


def test_descriptive_only_legacy_result_does_not_grant_commit_credit(tmp_path):
    """A head in an old description alone cannot establish typed check evidence."""
    legacy = {"outcome": "ci-green", "evidence": {"pr": {"url": URL, "head": HEAD}}}
    (tmp_path / "lifecycle-terminal.json").write_text(json.dumps(legacy), encoding="utf-8")

    result = completion(tmp_path)

    assert result is not None
    assert (result.evidence, result.commit, result.issue) == (EVIDENCE, None, None)


class ReplayDriver(ScriptedDriver):
    """Read the actual terminal record while keeping seat and GitHub operations offline."""

    def observe(self, name):
        return FactoryDriver(self.home).observe(name)


def test_missing_job_keeps_claim_and_reports_reason(tmp_path, fixture_coordinator_env, capsys):
    """After restart, a partial result must neither finish nor release the claimed task."""
    world = World(tmp_path)
    world.add_task("t1", "alpha")
    world.start_working(world.keeper(), "alpha")
    save_green(world.home / "runs" / "alpha", REQUIRED, [LINT])

    world.driver = ReplayDriver(world.home)
    world.keeper().tick()

    assert keeper_cli.main(["list", "--home", str(world.home)]) == 0
    listing = capsys.readouterr().out.split()
    assert "task=t1" in listing
    assert "state=undecided" in listing
    assert f"reason={INVALID}" in listing
    assert world.source().holder("t1") == world.worker
