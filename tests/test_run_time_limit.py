"""One optional elapsed time limit shared across Factory launches and checks."""

import datetime as dt
import json
import os
import subprocess
import sys

import pytest

from harness import run_record, validate_candidate
from tests.test_validation_failure_paths import task as task


def test_run_limit_survives_failed_start_and_resume(task, tmp_path, monkeypatch):
    runs, _, repo, _ = task
    command = [sys.executable, "-m", "factory_runtime.cli", "run", "timed", "brief",
               "--repo", str(repo), "--runs", str(runs), "--max-minutes", "17"]
    # Stop before any real provider launches. The original run record must survive the retry.
    env = {**os.environ, "FACTORY_TMUX": str(tmp_path / "missing"), "FACTORY_OTEL": "off"}
    denied = subprocess.run(command, env=env, text=True, capture_output=True)
    assert denied.returncode != 0 and "FACTORY_TMUX" in denied.stderr, denied.stderr
    root, doc = run_record.load(runs, "timed")
    end = dt.datetime.fromisoformat(doc["created_at"]) + dt.timedelta(minutes=17)
    assert doc["deadline_at"] == end.isoformat()
    assert doc["deadline_at"] in run_record.status_summary(root, doc)
    monkeypatch.setattr(run_record, "utc_now", lambda: end)
    for seat in ("", "orchestrator"):
        with pytest.raises(ValueError, match="time limit"):
            run_record.start(runs, "timed", only=seat)
    with pytest.raises(ValueError, match="time limit"):
        run_record.context(runs, "timed", with_agent_bin=True)
    assert run_record.load(runs, "timed")[1] == doc


def test_expiry_refuses_validation_and_publication_before_the_next_poll(task, monkeypatch):
    runs, _, repo, commit = task
    root = run_record.create(runs, "timed", repo, b"brief", max_minutes=1)
    _, doc = run_record.load(runs, "timed")
    end = dt.datetime.fromisoformat(doc["deadline_at"])
    monkeypatch.setattr(run_record, "utc_now", lambda: end)
    monkeypatch.setattr(run_record, "github_command", lambda *_: pytest.fail("contacted GitHub"))
    with pytest.raises(ValueError, match="time limit"):
        validate_candidate.validate(runs, "timed", repo, commit, ["true"])
    assert not (root / "validation").exists()
    with pytest.raises(ValueError, match="time limit"):
        run_record.publish_pr(runs, "timed", repo, commit, "create", title="Test",
                              body_file=root / "TASK.md", head="feature", github_repo="o/r")


@pytest.mark.parametrize("seconds_left, expected", [
    (0, "validation-unavailable"), (0.1, "tests-timed-out"),
])
def test_check_uses_only_time_left_after_preparation(task, monkeypatch, seconds_left, expected):
    runs, _, repo, commit = task
    run_record.create(runs, "timed", repo, b"brief", max_minutes=1)
    _, doc = run_record.load(runs, "timed")
    end = dt.datetime.fromisoformat(doc["deadline_at"])

    def prepare(*_):
        now = end - dt.timedelta(seconds=seconds_left)
        monkeypatch.setattr(run_record, "utc_now", lambda: now)
        return {"status": "not-reused"}

    monkeypatch.setattr(validate_candidate, "reuse_dependencies", prepare)
    command = [sys.executable, "-c", "print('started', flush=True); import time; time.sleep(1)"]
    code, attempt = validate_candidate.validate(runs, "timed", repo, commit, command, timeout=5)
    result = json.loads((attempt / "result.json").read_text())
    assert result["status"] == expected and code != 0
    assert "time limit" in result["error"]
    if seconds_left == 0:
        assert not (attempt / "output.log").read_bytes()


@pytest.mark.parametrize("minutes", [0, -1, 10**30])
def test_invalid_limit_leaves_no_run(task, minutes):
    runs, root, repo, _ = task
    assert "deadline_at" not in run_record.load(runs, root.name)[1]
    with pytest.raises(ValueError, match="max-minutes"):
        run_record.create(runs, "bad", repo, b"brief", max_minutes=minutes)
    assert not (runs / "bad").exists()
