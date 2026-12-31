"""Regression for #99. Replacement must leave a Tester's staged work for them to commit."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from harness import role_inputs, run_record

# The temporary path itself can contain "-staged-" or ".git/index".
STAGED_DIAGNOSTIC = re.compile(r"(?<![\w./-])(?:staged|staging area|index)\b", re.IGNORECASE)


def _git(repo, *args):
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env={"PATH": os.environ["PATH"], "HOME": str(repo.parent), "GIT_CONFIG_NOSYSTEM": "1"},
        capture_output=True,
        check=True,
    ).stdout


def _commit(repo, message):
    identity = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
    _git(repo, *identity, "commit", "-qm", message)


@pytest.fixture
def staged_tester(tmp_path):
    source, runs, tester = tmp_path / "source", tmp_path / "runs", tmp_path / "tester"
    source.mkdir()
    _git(source, "init", "-q")
    (source / "api.txt").write_text("original\n")
    (source / ".gitignore").write_text("/build/\n")
    _git(source, "add", "api.txt", ".gitignore")
    _commit(source, "public interface")

    root = run_record.create(runs, "task", source, b"Test the public interface")
    receipt = role_inputs.prepare(runs, "task", "tester", tester, ["api.txt", ".gitignore"], [])
    assert role_inputs.verify(runs, "task", "tester", tester, replacing=False) == receipt
    lanes = root / "tmux-lanes"
    lanes.mkdir(exist_ok=True)
    launch = {
        "schema_version": "factory-tmux-lane/1",
        "run_id": "task",
        "role": "tester",
        "slot": "tester",
        "lane": "tester",
        "repository": str(tester),
        "status": "active",
    }
    (lanes / "tester-launch.jsonl").write_text(json.dumps(launch) + "\n")

    (tester / "api.txt").write_text("round one\n")
    _git(tester, "add", "api.txt")
    _commit(tester, "round one")

    (tester / "api.txt").write_text("round two\n")
    _git(tester, "add", "api.txt")
    assert _git(tester, "diff", "--cached", "--name-status", "HEAD") == b"M\tapi.txt\n"
    return runs, tester, receipt


def _files(root):
    """Include the raw Git index, worktree, launch record and receipt in the no-write check."""
    return {
        path.relative_to(root): (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


def _commit_with_ignored_output(tester):
    _commit(tester, "round two")
    (tester / "build").mkdir()
    (tester / "build/output.txt").write_text("generated\n")
    _git(tester, "check-ignore", "-q", "build/output.txt")


def test_replacement_refuses_staged_work_until_committed(tmp_path, staged_tester):
    """Accepting a staged edit, losing it on refusal or blocking the retry breaks #99."""
    runs, tester, receipt = staged_tester
    staged = _git(tester, "diff", "--cached", "HEAD")
    before = _files(tmp_path)
    with pytest.raises(ValueError, match=STAGED_DIAGNOSTIC):
        role_inputs.verify(runs, "task", "tester", tester, replacing=True)
    assert _files(tmp_path) == before
    assert _git(tester, "diff", "--cached", "HEAD") == staged

    _commit_with_ignored_output(tester)
    before = _files(tmp_path)
    assert role_inputs.verify(runs, "task", "tester", tester, replacing=True) == receipt
    assert _files(tmp_path) == before


def _verify_command(runs, tester):
    command = [sys.executable, "-B", "-P", "-m", "harness.role_inputs", "verify", "--replacing"]
    return subprocess.run(
        [*command, "--runs", str(runs), "--run", "task", "--role", "tester", "--repo", str(tester)],
        cwd=tester.parent,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tester.parent),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("restore_worktree", [False, True], ids=["staged-only", "worktree-at-head"])
def test_replacement_cli_refuses_staged_edits(tmp_path, staged_tester, restore_worktree):
    runs, tester, _ = staged_tester
    if restore_worktree:
        # A worktree comparison against HEAD alone would now miss the staged version.
        (tester / "api.txt").write_bytes(_git(tester, "show", "HEAD:api.txt"))
    before = _files(tmp_path)
    refused = _verify_command(runs, tester)
    assert refused.returncode == 70, (refused.stdout, refused.stderr)
    assert STAGED_DIAGNOSTIC.search(refused.stderr), refused.stderr
    assert not refused.stdout
    assert _files(tmp_path) == before


def test_replacement_cli_returns_the_receipt_despite_ignored_output(tmp_path, staged_tester):
    runs, tester, receipt = staged_tester
    _commit_with_ignored_output(tester)
    before = _files(tmp_path)
    accepted = _verify_command(runs, tester)
    assert accepted.returncode == 0, accepted.stderr
    assert json.loads(accepted.stdout) == receipt
    assert _files(tmp_path) == before
