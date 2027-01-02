"""The Orchestrator files its report on a run the Factory itself created.

Every run here comes from ``run_record.py create`` and every report goes through the real
commands. Expected results come from the contract's D1, D2 and C1 to C6. Each refusal starts
from a run that works, changes one thing, and ends by undoing it and filing the same report,
so that only the change can have caused the refusal.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.test_orchestrator_channel import assessment

FACTORY = Path(__file__).resolve().parents[1]
CLOSED: dict[str, object] = {
    "observed_harness_status": "closed",
    "judging_pass_state": "complete",
    "current_action": "Read what the finished run left behind.",
    "run_state_basis": "lifecycle-terminal.json is in the run folder, so the run is closed.",
    "outstanding_work": ["Hand the retained evidence to whoever asked for the run."],
    "summary": "The run is closed and its evidence is retained.",
}
BLOCK: dict[str, object] = {
    "direction_correct": False,
    "desirable_outcome": False,
    "advances_goal": False,
    "aligned": False,
    "adherence_findings": ["One author wrote both the code and its tests."],
    "recommended_strategy": "Give the tests back to the separate author.",
    "decision": "block",
    "summary": "Stop until the two authors are separate again.",
}


class Run:
    """One created run, and the commands an Orchestrator uses on it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        (folder / "home").mkdir()
        (folder / "factory.toml").write_text("")
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(folder / "home"),
            "FACTORY_CONFIG": str(folder / "factory.toml"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Sample Author",
            "GIT_AUTHOR_EMAIL": "author@example.test",
            "GIT_COMMITTER_NAME": "Sample Author",
            "GIT_COMMITTER_EMAIL": "author@example.test",
        }
        repository = folder / "sample"
        repository.mkdir()
        (repository / "README.md").write_text("A made-up project.\n")
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "Start"]):
            subprocess.run(["git", *args], cwd=repository, env=self.env, check=True,
                           capture_output=True)
        (folder / "task.md").write_text("Say hello in the README.\n")
        made = self.command("run_record.py", "create", "--runs", str(folder / "runs"),
                            "--run", "sample-run", "--repo", str(repository),
                            "--task-file", str(folder / "task.md"))
        assert made.returncode == 0, made.stderr
        self.root = folder / "runs" / "sample-run"
        self.record = self.root / "harness.json"
        self.stop = self.root / "lifecycle-terminal.json"
        self.reports = self.root / "orchestrator" / "reports.jsonl"
        self.blocking = self.root / "lanes" / "validator.blocking"

    def command(self, script: str, *args: str, cwd: Path = FACTORY
                ) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(FACTORY / "harness" / script), *args],
                              cwd=cwd, env=self.env, text=True, capture_output=True, timeout=60)

    def append(self, root: str | None = None, cwd: Path = FACTORY) -> int:
        done = self.command("orchestrator_channel.py", "append", "--root", root or str(self.root),
                            "--kind", "cadence", "--source", "dispatcher",
                            "--detail", "a regular look at the run", cwd=cwd)
        assert done.returncode == 0, done.stderr
        return int(done.stdout)

    def report(self, body: dict[str, object], root: str | None = None, cwd: Path = FACTORY
               ) -> subprocess.CompletedProcess[str]:
        given = self.folder / "assessment.json"
        given.write_text(json.dumps(body), encoding="utf-8")
        return self.command("orchestrator_channel.py", "report", "--root", root or str(self.root),
                            "--input", str(given), cwd=cwd)

    def accepts(self, body: dict[str, object]) -> None:
        done = self.report(body)
        assert done.returncode == 0, done.stderr
        assert recorded(self.reports)[-1]["assessment"] == body

    def refuses(self, body: dict[str, object]) -> None:
        """C6: exit 70, one line that is no traceback, and neither a report nor a block."""
        before = (content(self.reports), content(self.blocking))
        done = self.report(body)
        assert done.returncode == 70, (done.stdout, done.stderr)
        assert len(done.stderr.strip().splitlines()) == 1, done.stderr
        assert "Traceback" not in done.stderr
        assert (content(self.reports), content(self.blocking)) == before

    def retain(self, **fields: object) -> None:
        """Change fields of the created record, as an older or a damaged one would have them."""
        self.record.write_text(json.dumps({**json.loads(self.record.read_text()), **fields}))


def content(path: Path) -> bytes:
    return path.read_bytes() if path.exists() else b""


def recorded(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


# --- D1, D2 and C2: the report is filed, and the record is left alone ----------------------


def test_a_report_is_filed_on_a_run_the_factory_created(run: Run) -> None:
    created = run.record.read_bytes()
    assert "status" not in json.loads(created)
    files = set(run.root.rglob("*.json"))

    body = assessment(run.append())
    done = run.report(body)

    assert done.returncode == 0, done.stderr
    assert [json.loads(line) for line in done.stdout.splitlines()] == recorded(run.reports)
    assert [row["assessment"] for row in recorded(run.reports)] == [body]
    assert run.record.read_bytes() == created
    for path in set(run.root.rglob("*.json")) - files:
        assert "status" not in json.loads(path.read_text()), f"{path} is a second record"


def test_a_block_on_a_created_run_reaches_the_validator(run: Run) -> None:
    run.accepts(assessment(run.append(), **BLOCK))
    assert str(BLOCK["summary"]) in run.blocking.read_text(encoding="utf-8")


def test_a_report_is_filed_from_inside_the_run_folder(run: Run) -> None:
    body = assessment(run.append(root=".", cwd=run.root))
    done = run.report(body, root=".", cwd=run.root)
    assert done.returncode == 0, done.stderr
    assert [row["assessment"] for row in recorded(run.reports)] == [body]


# --- C1: the stop entry decides whether the run is open ------------------------------------


def unreadable(path: Path) -> None:
    path.write_text("{}")
    path.chmod(0)


STOPS: dict[str, Callable[[Path], object]] = {
    "teardown pending": lambda path: path.write_text('{"teardown": "pending"}'),
    "malformed": lambda path: path.write_text("{"),
    "unreadable": unreadable,
    "broken link": lambda path: path.symlink_to("gone.json"),
    "directory": lambda path: path.mkdir(),
}


@pytest.mark.parametrize("stop", STOPS.values(), ids=STOPS.keys())
def test_a_stopped_run_is_closed_until_its_stop_entry_is_moved_aside(
    run: Run, stop: Callable[[Path], object]
) -> None:
    cursor = run.append()
    stop(run.stop)
    run.refuses(assessment(cursor))
    run.accepts(assessment(cursor, **CLOSED))

    run.stop.rename(run.root / "moved-aside.json")
    run.accepts(assessment(run.append()))


def test_a_live_run_is_not_reported_closed(run: Run) -> None:
    cursor = run.append()
    run.refuses(assessment(cursor, **CLOSED))
    run.accepts(assessment(cursor))


# --- C3: a folder without a usable run record is no run, live or stopped -------------------


def linked(run: Run) -> None:
    good = run.record.rename(run.folder / "good.json")
    run.record.symlink_to(good)


def without(field: str) -> Callable[[Run], object]:
    def damage(run: Run) -> None:
        record = json.loads(run.record.read_text())
        del record[field]
        run.record.write_text(json.dumps(record))
    return damage


DAMAGE: dict[str, Callable[[Run], object]] = {
    "no file": lambda run: run.record.unlink(),
    "link to a good record": linked,
    "not JSON": lambda run: run.record.write_text("{"),
    "not text": lambda run: run.record.write_bytes(b"\xff\xfe\x00"),
    "not an object": lambda run: run.record.write_text("[]"),
    "empty object": lambda run: run.record.write_text("{}"),
    "no schema_version": without("schema_version"),
    "wrong schema_version": lambda run: run.retain(schema_version="made-up/1"),
    "schema_version of another type": lambda run: run.retain(schema_version=["made-up/1"]),
    "no run_id": without("run_id"),
    "another run's run_id": lambda run: run.retain(run_id="another-run"),
}


def refuses_open_and_closed(run: Run, cursor: int) -> None:
    """Neither answer is accepted, and a stop entry doesn't make up for the record."""
    run.refuses(assessment(cursor))
    run.stop.write_text("{}")
    run.refuses(assessment(cursor, **CLOSED))
    run.stop.unlink()


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE.keys())
def test_a_folder_without_a_usable_run_record_is_refused(
    run: Run, damage: Callable[[Run], object]
) -> None:
    cursor, good = run.append(), run.record.read_bytes()
    damage(run)
    refuses_open_and_closed(run, cursor)

    run.record.unlink(missing_ok=True)
    run.record.write_bytes(good)
    run.accepts(assessment(cursor))


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a file of any mode")
def test_a_run_record_that_cannot_be_read_is_refused(run: Run) -> None:
    cursor, mode = run.append(), run.record.stat().st_mode
    run.record.chmod(0)
    refuses_open_and_closed(run, cursor)
    run.record.chmod(mode)
    run.accepts(assessment(cursor))


# --- C4: a status that an older record carries still counts --------------------------------


@pytest.mark.parametrize("status", ["closed", "no"])
def test_an_older_record_that_is_not_open_never_becomes_open(run: Run, status: str) -> None:
    cursor, created = run.append(), run.record.read_bytes()
    run.retain(status=status)
    run.refuses(assessment(cursor))
    run.record.write_bytes(created)
    run.accepts(assessment(cursor))


def test_an_older_record_marked_closed_is_reported_closed(run: Run) -> None:
    cursor = run.append()
    run.retain(status="closed")
    run.accepts(assessment(cursor, **CLOSED))


def test_an_older_record_marked_open_is_open_while_the_run_lives(run: Run) -> None:
    cursor = run.append()
    run.retain(status="open")
    run.accepts(assessment(cursor))


@pytest.mark.parametrize("status", ["open", "closed", "no"])
def test_an_older_record_is_closed_once_the_run_stops(run: Run, status: str) -> None:
    cursor = run.append()
    run.retain(status=status)
    run.stop.write_text("{}")
    run.refuses(assessment(cursor))
    run.accepts(assessment(cursor, **CLOSED))


@pytest.mark.parametrize("status", ["banana", None, ["open"]])
def test_a_status_that_means_nothing_is_refused(run: Run, status: object) -> None:
    cursor, created = run.append(), run.record.read_bytes()
    run.retain(status=status)
    refuses_open_and_closed(run, cursor)
    run.record.write_bytes(created)
    run.accepts(assessment(cursor))


# --- C5 and C6: the cursor must name an activity, and a refused block blocks nothing --------


@pytest.mark.parametrize(
    ("activity", "through"),
    [(True, 0), (True, 2), (False, 0), (False, 1)],
    ids=["zero", "beyond the journal", "zero without activity", "one without activity"],
)
def test_a_report_through_an_activity_that_does_not_exist_is_refused(
    run: Run, activity: bool, through: int
) -> None:
    if activity:
        assert run.append() == 1
    run.refuses(assessment(through))
    run.accepts(assessment(run.append()))


def no_record(run: Run) -> None:
    run.record.write_text("{}")


def stopped(run: Run) -> None:
    run.stop.write_text("{}")


@pytest.mark.parametrize(
    ("change", "beyond"),
    [(stopped, 0), (no_record, 0), (None, 1)],
    ids=["stopped run", "no run record", "beyond the journal"],
)
def test_a_refused_block_never_reaches_the_validator(
    run: Run, change: Callable[[Run], None] | None, beyond: int
) -> None:
    cursor, created = run.append(), run.record.read_bytes()
    if change:
        change(run)
    run.refuses(assessment(cursor + beyond, **BLOCK))
    assert str(BLOCK["summary"]).encode() not in content(run.blocking)

    run.stop.unlink(missing_ok=True)
    run.record.write_bytes(created)
    run.accepts(assessment(cursor, **BLOCK))
