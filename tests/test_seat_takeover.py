"""A coordinator at its provider's usage limit gives its seat to the next best model.

Real tmux, real processes and the real start command run stub CLIs: nothing reaches a provider.
"""

import json
import os
import shutil
import subprocess
import sys
import time

import pytest

from harness import lane_watchdog, next_best, run_lifecycle, run_record

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")
LIMIT = "You've hit your usage limit. Upgrade to Pro or try again at 7:10 AM."


@pytest.fixture
def run(tmp_path, monkeypatch):
    repository = tmp_path / "source"
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm",
                    "base"], check=True)
    binary = tmp_path / "bin"
    binary.mkdir()
    for name, says in (("codex", f"■ {LIMIT}"), ("agy", "reading the run")):
        path = binary / name
        path.write_text(f"#!{sys.executable}\nimport sys, time\n"
                        "if {'--version', '--help'} & set(sys.argv): raise SystemExit(1)\n"
                        f"print({says!r}, flush=True)\ntime.sleep(300)\n")
        path.chmod(0o755)
    (tmp_path / "home").mkdir()
    config = tmp_path / "config.toml"
    for key in list(os.environ):
        if key.startswith(("FACTORY_", "TMUX")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", f"{binary}:{os.environ['PATH']}")
    monkeypatch.setenv("FACTORY_CONFIG", str(config))
    monkeypatch.setattr(next_best, "CONFIRM_S", 0.0)
    roots = []

    def start(text: str):
        config.write_text("[roles.validator]\nagent = 'codex'\n"
                          "[roles.orchestrator]\nagent = 'codex'\n" + text)
        root = run_record.create(tmp_path / "runs", "limits", repository, b"Do the task.\n")
        roots.append(root)
        run_record.start(root.parent, root.name)
        doc = run_record.load(root.parent, root.name)[1]
        for role in next_best.COORDINATORS:
            wait(lambda role=role: LIMIT in screen(doc, root, role))
        return root, doc

    yield start
    for root in roots:
        run_lifecycle._tmux(run_record.load(root.parent, root.name)[1], "kill-server")


def wait(true, seconds=15):
    deadline = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < deadline
        time.sleep(0.1)


def screen(doc, root, role):
    return run_lifecycle._tmux(doc, "capture-pane", "-pJ", "-t", f"={root.name}:={role}").stdout


def worker(root, role):
    return json.loads((root / f"{role}-process.json").read_text())["worker"]


def alive(identity):
    row = lane_watchdog.process_snapshot().get(identity["pid"])
    return row is not None and row["started"] == identity["started"]


def inbox(root, role):
    return (root / role / "inbox.jsonl").read_text()


def watch(root, doc, times=2):
    limits, state = {}, {"exits": 0}
    for _ in range(times):
        run_lifecycle._limit_watch(root, doc, False, limits, state)
    return limits


def test_both_coordinators_move_to_the_next_model_and_the_run_goes_on(run):
    root, doc = run("[[next_best]]\nagent = 'agy'\n")
    before = {role: worker(root, role) for role in next_best.COORDINATORS}
    watch(root, doc)
    for role in next_best.COORDINATORS:
        assert next_best.seats(root)[role]["agent"] == "agy"
        wait(lambda role=role: "reading the run" in screen(doc, root, role))
        assert not alive(before[role])
        assert alive(worker(root, role))
        assert "agy now holds" in inbox(root, role)
    # One model holds both seats, and the run keeps the record of what was used up.
    assert [row["agent"] for row in next_best.used_up(root)] == ["codex"]
    # A later start of the run comes back on what took over, not on the used-up choice.
    assert run_record._coordinator_choices(root)["validator"]["agent"] == "agy"
    assert run_lifecycle.check_validator_mode(root, "agy")


def test_a_seat_with_approved_overage_keeps_its_model(run):
    root, doc = run("[[next_best]]\nagent = 'agy'\n[overage]\napproved = ['codex']\n")
    before = {role: worker(root, role) for role in next_best.COORDINATORS}
    watch(root, doc, times=4)
    assert next_best.seats(root) == {} and all(map(alive, before.values()))
    assert inbox(root, "validator").count("is billed") == 2  # once for each seat


def test_a_seat_waits_and_says_so_when_no_other_model_is_left(run):
    root, doc = run("")
    before = worker(root, "orchestrator")
    watch(root, doc, times=4)
    assert alive(before) and next_best.seats(root) == {}
    assert inbox(root, "validator").count("the orchestrator (codex) has used up its plan") == 1
