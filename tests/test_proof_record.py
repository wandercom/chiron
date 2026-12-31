"""A successful check cannot stand in for a configured proof decision."""

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]


@pytest.fixture
def target(tmp_path):
    env = {
        "PATH": os.pathsep.join([str(tmp_path), str(Path(sys.executable).parent),
                                 "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(BASE),
        "PYTHONDONTWRITEBYTECODE": "1",
        "HARNESS_DIR": str(tmp_path / ".harness"),
    }

    def run(*args):
        return subprocess.run(args, cwd=tmp_path, env=env, capture_output=True,
                              text=True, timeout=15, check=True).stdout.strip()

    run("git", "init", "-q")
    run("git", "-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
        "commit", "-q", "--allow-empty", "-m", "sample")
    return env, run


def evidence_paths(value):
    """Allow either relative paths or structured entries without guessing metadata keys."""
    if isinstance(value, str):
        yield Path(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield Path(key)
            yield from evidence_paths(item)
    elif isinstance(value, list):
        for item in value:
            yield from evidence_paths(item)


def test_probe_evidence_identifies_exact_commit(tmp_path, target):
    """An unbound report or a report for the previous revision loses the evidence."""
    env, run = target
    harness = Path(env["HARNESS_DIR"])
    harness.mkdir()
    (harness / "target.conf").write_text(
        "provision: true\nprobe: sample:: echo observed\nteardown: true\n"
    )
    for name in ("first", "second"):
        root = harness / "runs" / name
        root.mkdir(parents=True)
        head = run("git", "rev-parse", "HEAD")
        run("bash", str(BASE / "harness/proof.sh"), name)
        assert (root / "proof/sample.out").read_text().strip() == "observed"
        records = list(root.rglob("proof.json"))
        assert len(records) == 1, records
        record = records[0]
        report = json.loads(record.read_text())
        assert report["commit"] == head
        output = root / "proof/sample.out"
        assert any(
            base / path == output
            for path in evidence_paths(report["evidence"])
            for base in (root, record.parent, output.parent, tmp_path)
        )
        if name == "first":
            run("git", "-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
                "commit", "-q", "--allow-empty", "-m", "revision")


START = """
from pathlib import Path
import json
from harness import run_record, run_lifecycle
repo = Path.cwd()
runs = repo / ".harness/runs"
root = run_record.create(runs, "sample", repo, b"Check the sample.")
_, doc = run_record.load(runs, root.name)
run_lifecycle.track(root, "https://github.com/example/sample/pull/7",
                    %r, ("CI/verify",))
print(json.dumps([run_record.tmux_command(doc), run_lifecycle.TERMINAL]))
"""
WATCH = """
from pathlib import Path
import json
import sys
from harness import lane_watchdog, run_lifecycle
root = Path.cwd() / ".harness/runs/sample"
pid = int(sys.argv[1])
worker = {"pid": pid, "started": lane_watchdog.process_snapshot()[pid]["started"]}
(root / "validator-process.json").write_text(json.dumps({
    "schema": "factory-worker-process/1", "slot": "validator", "worker": worker,
}))
run_lifecycle.watch(root, interval=0.05, ci_interval=0.1)
"""


def executable(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o700)


def passing_checks(tmp_path, head):
    view = {"headRefOid": head, "state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN"}
    checks = [{"name": "verify", "workflow": "CI", "state": "SUCCESS"}]
    executable(tmp_path / "gh",
               'case "$2" in\n'
               f"view) echo {shlex.quote(json.dumps(view))} ;;\n"
               f"checks) echo {shlex.quote(json.dumps(checks))} ;;\n"
               "*) exit 90 ;;\nesac\n")


@pytest.mark.parametrize("answer", [None, "invalid", "failed", "unbound"])
def test_green_checks_respect_proof_requirement(tmp_path, target, answer):
    """Ignoring the command, silently blocking or finishing without proof all fail."""
    env, run = target
    head = run("git", "rev-parse", "HEAD")
    passing_checks(tmp_path, head)
    called = tmp_path / "called"
    if answer:
        command = tmp_path / "judge"
        reply = {"invalid": "echo '{'", "failed": "exit 7", "unbound": "echo done"}[answer]
        executable(command, f"touch {shlex.quote(str(called))}\n{reply}\n")
        env["FACTORY_PROOF_ARBITER"] = str(command)
    tmux, terminal = json.loads(run(sys.executable, "-c", START % head))
    root = Path(env["HARNESS_DIR"]) / "runs/sample"
    inbox = root / "validator/inbox.jsonl"
    run(*tmux, "new-session", "-d", "-s", "sample", "-n", "validator", "exec sleep 60")
    try:
        pid = run(*tmux, "list-panes", "-t", "sample:validator", "-F", "#{pane_pid}")
        argv = [sys.executable, "-c", WATCH, pid]
        with subprocess.Popen(argv, cwd=tmp_path, env=env) as watcher:
            try:
                if answer is None:
                    assert watcher.wait(timeout=15) == 0
                    report = json.loads((root / terminal).read_text())
                    assert report["outcome"] == "ci-green"
                    assert report["teardown"] == "stopped"
                    return
                deadline = time.monotonic() + 12
                while watcher.poll() is None and time.monotonic() < deadline:
                    assert not (root / terminal).exists()
                    if called.exists() and inbox.exists():
                        rows = inbox.read_text().splitlines()
                        messages = [json.loads(row)["text"] for row in rows]
                        if any("proof" in msg.lower() for msg in messages):
                            run(*tmux, "has-session", "-t", "=sample")
                            assert not (root / terminal).exists()
                            return
                    time.sleep(0.05)
                pytest.fail(f"No proof notice, called={called.exists()}, exit={watcher.poll()}")
            finally:
                if watcher.poll() is None:
                    watcher.kill()
    finally:
        subprocess.run([*tmux, "kill-session", "-t", "=sample"], env=env, timeout=5,
                       capture_output=True)
