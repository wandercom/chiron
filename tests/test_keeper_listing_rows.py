"""Regression for U-chiron-1296-1. Display escapes must never enter the keeper copy.

Exercise the public list command against real files. The scripted driver registers
a scratch home and an empty process list keeps CLI reads independent of host runs.
"""

import contextlib
import io
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness import keeper_cli
from harness.keeper import FileSource, Keeper
from tests.keeper_support import ScriptedDriver


@pytest.mark.parametrize(("question", "shown"), [
    pytest.param("A\rB", r"A\rB", id="carriage-return"),
    pytest.param("A\nB", r"A\nB", id="line-feed"),
])
def test_one_parked_question_stays_on_one_row(tmp_path, question, shown):
    """A raw break adds a third line. Normalizing the stored question loses identity."""
    home, rows = parked_home(tmp_path, [(question, shown)])
    before, plain, after = listings(tmp_path, [(home, True), (home, False), (home, True)])
    check_json(before, rows)
    check_json(after, rows)
    check_plain(plain, rows)


@pytest.mark.parametrize("seed", range(10))
def test_repeated_and_reopened_listings(tmp_path, seed):
    """Catch merged same-leaf paths, swapped questions and writes on later reads."""
    rng = random.Random(seed)
    questions = [
        ("left\rright", r"left\rright"),
        ("up\ndown", r"up\ndown"),
        ("x\r\ny\rz", r"x\r\ny\rz"),
        (r"literal\r", r"literal\r"),
    ]
    rng.shuffle(questions)
    home, rows = parked_home(tmp_path, questions)
    actions = []
    for step in range(50):
        if step == 3 or (step > 3 and rng.randrange(5) == 0):
            home = tmp_path / f"copy-{step}"
        structured = step in (0, 2, 3) or (step > 4 and rng.choice([True, False]))
        actions.append((home, structured))

    outputs = listings(tmp_path, actions)
    # Check every structured read even when the first readable row is broken.
    for mode, check in [(True, check_json), (False, check_plain)]:
        for (_, structured), output in zip(actions, outputs, strict=True):
            if structured == mode:
                check(output, rows)


def parked_home(root, questions):
    home = root / "keeper"
    home.mkdir(mode=0o700)
    tasks = root / "tasks.json"
    runs = {}
    rows = []
    for index, (question, shown) in enumerate(questions):
        name = f"stream-{index}"
        project = root / f"area-{index}" / "project"
        project.mkdir(parents=True)
        task = f"task-{index}"
        runs[name] = {
            "workstream": name, "task": task, "run": name, "state": "parked",
            "run_root": str(project), "repo": str(project), "question": question,
            "branch": f"keeper/{name}", "since": "2026-01-01T00:00:00Z", "restarts": 0,
        }
        rows.append((name, task, str(project), question, shown))
    (home / "keeper.json").write_text(json.dumps({"runs": runs, "paused": False, "slots": 3}))
    keeper = Keeper(home, FileSource(tasks), ScriptedDriver(home), worker="fixture",
                    allow_temporary_home=True)
    keeper.use(tasks=str(tasks), synedrion=None)
    return home, rows


def check_json(output, rows):
    listing = json.loads(output)
    assert listing["slots"] == 3 and listing["paused"] is False
    assert listing["foreign"] == listing["occupied"] == 0
    assert sorted((run["workstream"], run["task"], run["run_root"], run["question"],
                   run["state"]) for run in listing["runs"]) == [
        (name, task, path, question, "parked") for name, task, path, question, _ in rows
    ]


def check_plain(output, rows):
    header, *lines = output.splitlines()
    assert {"foreign=0", "occupied=0", "slots=3", "paused=False"} <= set(header.split())
    assert len(lines) == len(rows), repr(output)
    assert "\r" not in output
    for name, task, path, _, shown in rows:
        [line] = [line for line in lines if f"workstream={name}" in line.split()]
        assert {f"task={task}", "state=parked", f"question={shown}"} <= set(line.split())
        assert f" run_root={path} " in f" {line} "


def snapshot(home):
    # Existing reads refresh timestamps. The records themselves must stay byte-identical.
    return {p.relative_to(home): p.read_bytes() if p.is_file() else None
            for p in home.rglob("*")}


def read_history(actions):
    previous = None
    for directory, structured in actions:
        home = Path(directory)
        if previous is not None and home != previous:
            shutil.copytree(previous, home)
        previous = home
        args = ["list", "--home", directory] + (["--json"] if structured else [])
        before = snapshot(home)
        # Text-mode subprocess capture would otherwise translate a raw carriage return.
        with contextlib.redirect_stdout(io.StringIO()) as output:
            status = keeper_cli.main(args)
        print(json.dumps([status, output.getvalue(), before == snapshot(home)]))


def listings(root, actions):
    ps = root / "ps"
    ps.write_text("#!/bin/sh\nexit 0\n")
    ps.chmod(0o700)
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve())], cwd=root,
        env={"PATH": str(root), "HOME": str(root),
             "PYTHONPATH": os.pathsep.join(map(str, (repo, repo / "src")))},
        input=json.dumps([(str(home), flag) for home, flag in actions]),
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    outputs = []
    for step, line in enumerate(result.stdout.splitlines()):
        status, output, unchanged = json.loads(line)
        assert status == 0, (step, output)
        assert unchanged, f"list changed the keeper home at step {step}"
        outputs.append(output)
    return outputs


if __name__ == "__main__":
    # One isolated interpreter per history keeps the 500 reads within budget.
    read_history(json.load(sys.stdin))
