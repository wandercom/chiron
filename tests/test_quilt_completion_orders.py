"""Retained validation orders exact instants before paths, even after replay."""

import hashlib
import json
import random
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from harness.run_record import SCHEMA

HEAD = "b" * 40
RUN = "completion-order"
Invoke = Callable[[Path], tuple[int, str, str]]
# Integer nanoseconds from midnight, receipt path, outcome, exit code.
Finish = tuple[int, str, str, int]

# Reuse one interpreter for the sequence budget. Isolate both CLI and gh from
# the runner's credentials and PATH without modifying the pytest process.
WORKER = """
import io, json, sys
from contextlib import redirect_stdout, redirect_stderr
from factory_runtime.cli import main

for line in sys.stdin:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(json.loads(line))
    print(json.dumps([code, out.getvalue(), err.getvalue()]), flush=True)
"""


@pytest.fixture(scope="module")
def invoke(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Invoke]:
    directory = tmp_path_factory.mktemp("head-provider")
    gh = directory / "gh"
    gh.write_text(f"""#!/bin/sh
echo '{{"headRefOid":"{HEAD}"}}'
""")
    gh.chmod(0o700)
    with subprocess.Popen(
        [sys.executable, "-B", "-c", WORKER],
        cwd=Path(__file__).resolve().parents[1], env={"PATH": str(directory)},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as worker:
        def read(root: Path) -> tuple[int, str, str]:
            assert worker.stdin and worker.stdout
            args = ["validator-context", RUN, "--runs", str(root.parent), "--candidate", HEAD]
            print(json.dumps(args), file=worker.stdin, flush=True)
            code, out, err = json.loads(worker.stdout.readline())
            return code, out, err

        yield read
        worker.communicate(timeout=5)
        assert worker.returncode == 0


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    run = tmp_path / RUN
    run.mkdir()
    task = b"Index retained results"
    (run / "TASK.md").write_bytes(task)
    (run / "harness.json").write_text(json.dumps({
        "schema_version": SCHEMA, "run_id": RUN, "resolved_commit": "a" * 40,
        "task_digest": digest(task), "repository": str(tmp_path),
        "tmux_socket": "factory-" + hashlib.sha256(str(run).encode()).hexdigest()[:20],
    }))
    (run / "lifecycle-pr.json").write_text(json.dumps({
        "head": HEAD, "url": "https://github.com/example/project/pull/12",
        "expected_checks": ["verify/unit"],
    }))
    return run


def finish(root: Path, number: int, ns: int, code: int, *, stamp: str | None = None) -> Finish:
    path = f"validation/{number:032x}/result.json"
    receipt = root / path
    receipt.parent.mkdir(parents=True)
    status = "tests-failed" if code else "tests-passed"
    fraction = f"{ns:09d}".rstrip("0") or "0"
    receipt.write_text(json.dumps({
        "run": RUN, "candidate": {"commit": HEAD}, "acceptance": "not-evaluated",
        "status": status, "exit_code": code,
        "finished_at": stamp or f"2026-01-01T00:00:00.{fraction}Z",
    }))
    receipt.with_name("output.log").write_text(f"attempt {number}\n")
    return ns, path, status, code


def nanoseconds(stamp: str) -> int:
    """All fixtures land in the first UTC second. Never round the returned fraction."""
    match = re.fullmatch(r"2026-01-01T00:00:00(?:\.([0-9]+))?(?:Z|\+00:00)", stamp)
    assert match, stamp
    digits = (match[1] or "").rstrip("0")
    assert len(digits) <= 9, stamp
    return int(digits.ljust(9, "0"))


def read_index(invoke: Invoke, root: Path, finishes: list[Finish]) -> list[Finish]:
    expected = sorted(finishes)
    evidence = {}
    for _, path, _, _ in expected:
        for file in (root / path, (root / path).with_name("output.log")):
            evidence[file] = file.read_bytes()
    code, out, err = invoke(root)
    assert (code, err) == (0, "")
    packet = json.loads(out)
    assert packet["tracked_candidate"] == HEAD
    rows = packet["validation"]
    outcomes = {path: (status, code) for _, path, status, code in expected}
    actual = []
    for row in rows:
        path = row["result"]
        status, exit_code = outcomes[path]
        actual.append((nanoseconds(row["finished_at"]), path, status, exit_code))
        assert (row["status"], row["exit_code"]) == (status, exit_code)
        assert row["receipt_digest"] == digest(evidence[root / path])
        log = Path(path).with_name("output.log")
        assert row["output"] == str(log)
        assert row["output_digest"] == digest(evidence[root / log])
    assert {file: file.read_bytes() for file in evidence} == evidence
    return actual


def test_pass_before_failure_despite_descending_paths(root: Path, invoke: Invoke):
    items = [finish(root, 0x64, 100, 0), finish(root, 0x63, 200, 1)]
    assert read_index(invoke, root, items) == items


def test_adjacent_microsecond_order_control(root: Path, invoke: Invoke):
    items = [finish(root, 0x64, 100, 0), finish(root, 0x63, 1100, 1)]
    actual = read_index(invoke, root, items)
    assert [item[1:] for item in actual] == [item[1:] for item in items]


def test_only_equal_instants_use_path_order(root: Path, invoke: Invoke):
    items = [
        finish(root, 3, 101, 1),
        finish(root, 2, 101, 0, stamp="2026-01-01T01:00:00.0000001010+01:00"),
        finish(root, 1, 102, 0),
    ]
    assert read_index(invoke, root, items) == sorted(items)


def test_unsupported_offset_precision_refuses_without_index(root: Path, invoke: Invoke):
    finish(root, 1, 0, 0, stamp="2026-01-01T01:00:00+01:00:00.0000001")
    code, out, err = invoke(root)
    assert (code, out) == (2, "")
    assert err.strip()


def note(root: Path, item: Finish) -> None:
    with (root / item[1]).with_name("output.log").open("a") as log:
        log.write("late note\n")


def test_intermediate_reread_and_earliest_note_survive_copy(root: Path, invoke: Invoke):
    items = [finish(root, 3, 100, 0), finish(root, 2, 200, 1)]
    intermediate = items.copy()
    first = read_index(invoke, root, items)
    second = read_index(invoke, root, items)
    items.append(finish(root, 1, 300, 0))
    before = read_index(invoke, root, items)
    note(root, items[0])
    after = read_index(invoke, root, items)
    copy = shutil.copytree(root, root.parent / "fresh" / RUN)
    replay = read_index(invoke, copy, items)
    assert first == second == intermediate
    assert before == after == replay == items


@pytest.mark.parametrize("seed", range(10))
def test_completion_history(root: Path, invoke: Invoke, seed: int):
    """A late arrival, log append or reread cannot change earlier outcomes."""
    rng = random.Random(seed)
    items: list[Finish] = []
    discrepancies = []
    for step in range(50):
        action = rng.choice(["finish", "finish", "note", "read"])
        if not items or action == "finish":
            items.append(finish(root, 100 - step, rng.randrange(1, 25) * 100, rng.randrange(2)))
        elif action == "note":
            note(root, rng.choice(items))
        actual = read_index(invoke, root, items)
        if actual != sorted(items):
            discrepancies.append((step, actual, sorted(items)))
    assert not discrepancies, discrepancies[0]
