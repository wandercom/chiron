"""Dash status task IDs, creation/update objects, and the common instruction.

Oracle: Dash status contract in the Tester brief (run factory-dash-defaults).
Authority: normative.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness import dash_status
from tests.dash_status_support import (
    CREATION_KEYS,
    NON_REPORTING_SEATS,
    REPORTING_SEATS,
    SEATS,
    TASK_ID_RE,
    DashTaskStandin,
    isolated_env,
    synthetic_home,
)

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "harness" / "dash_status.py"

# Near-colliding run names the contract says must stay distinct: case,
# punctuation, and names that share a prefix past the 64-character ID limit.
NEAR_COLLISIONS = (
    ("RunA", "runa"),
    ("run.a", "run_a"),
    ("run_a", "run-a"),
    ("run.a", "run-a"),
    ("a" * 64 + "X", "a" * 64 + "Y"),
    ("Factory.Dash", "factory.dash"),
)


def test_module_constants_match_the_contract() -> None:
    # Claim: the public constants are the contract's names and values.
    # Falsifier: a seat, state, reason, schema or summary limit is missing or renamed.
    assert dash_status.SCHEMA == "factory-dash-status/1"
    assert dash_status.SEATS == SEATS
    assert dash_status.REPORTING_SEATS == REPORTING_SEATS
    assert dash_status.STATES == ("started", "progress", "blocked", "completed", "ended")
    assert dash_status.REASONS == ("not-configured", "failed", "not-attempted")
    assert dash_status.SUMMARY_LIMIT == 280


def test_task_id_matches_dash_format_for_every_seat() -> None:
    # Claim: every (run, seat) ID is a Dash agent task_id.
    # Falsifier: an ID uses uppercase, punctuation Dash rejects, or exceeds 64 characters.
    for seat in SEATS:
        value = dash_status.task_id("factory-dash-defaults", seat)
        assert TASK_ID_RE.fullmatch(value), value


@pytest.mark.parametrize("left,right", NEAR_COLLISIONS)
def test_near_colliding_runs_keep_distinct_ids(left: str, right: str) -> None:
    # Claim: runs that differ only in case, punctuation, or past 64 characters stay distinct.
    # Falsifier: two such runs mint the same ID for the same seat.
    for seat in SEATS:
        assert dash_status.task_id(left, seat) != dash_status.task_id(right, seat)


def test_each_seat_gets_a_distinct_id_on_the_same_run() -> None:
    # Claim: seats on one run never share a task ID.
    # Falsifier: two seats receive the same ID, so one board card would mix their work.
    ids = [dash_status.task_id("factory-dash-defaults", seat) for seat in SEATS]
    assert len(set(ids)) == len(SEATS)


def test_task_id_is_pure_and_stable_across_processes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: the same run and seat give the same ID in every process.
    # Falsifier: a clock, random source or disk read makes a resume mint a new ID.
    home = synthetic_home(tmp_path, monkeypatch)
    first = dash_status.task_id("factory-dash-defaults", "tester")
    env = isolated_env(home)
    env["PYTHONPATH"] = str(REPO)
    command = [
        sys.executable,
        str(SCRIPT),
        "task-id",
        "--run",
        "factory-dash-defaults",
        "--seat",
        "tester",
    ]
    printed = [
        subprocess.run(command, check=True, capture_output=True, text=True, env=env).stdout
        for _ in range(2)
    ]
    assert printed[0] == printed[1] == first + "\n"
    assert dash_status.task_id("factory-dash-defaults", "tester") == first


@pytest.mark.parametrize(
    "run,seat",
    [
        ("", "tester"),
        ("has space", "tester"),
        ("slash/run", "tester"),
        ("unicodé", "tester"),
        ("ok-run", "Validator"),
        ("ok-run", "author"),
        ("ok-run", ""),
    ],
)
def test_task_id_refuses_invalid_run_or_seat(run: str, seat: str) -> None:
    # Claim: empty/illegal runs and unknown seats raise ValueError.
    # Falsifier: an illegal name is accepted and later collides or leaves Dash's alphabet.
    with pytest.raises(ValueError):
        dash_status.task_id(run, seat)


def test_creation_is_the_exact_add_task_object_and_an_exact_retry() -> None:
    # Claim: creation() is the one add_task object for the Validator and is stable.
    # Falsifier: a resume changes sentence or task_id, so Dash refuses the retry
    # or opens a second task.
    payload = dash_status.creation("factory-dash-defaults", "validator")
    assert set(payload) == set(CREATION_KEYS)
    assert payload["contract_version"] == 1
    assert payload["kind"] == "agent"
    assert payload["task_id"] == dash_status.task_id("factory-dash-defaults", "validator")
    assert isinstance(payload["sentence"], str)
    assert payload["sentence"].strip()
    assert 1 <= len(payload["sentence"]) <= 500
    assert dash_status.creation("factory-dash-defaults", "validator") == payload


@pytest.mark.parametrize("seat", NON_REPORTING_SEATS)
def test_creation_and_update_refuse_non_validator_seats(seat: str) -> None:
    # Claim: creation() and update() raise ValueError for a seat outside REPORTING_SEATS.
    # Falsifier: an Orchestrator, Coder or Tester can mint an outward Dash object.
    run = "factory-dash-defaults"
    with pytest.raises(ValueError):
        dash_status.creation(run, seat)
    with pytest.raises(ValueError):
        dash_status.update(run, seat, "started", "seat started")


def test_repeated_creation_and_updates_leave_one_dash_task_for_the_validator() -> None:
    # Claim: resume/relaunch recreates the same Validator task; the run still has one card.
    # Falsifier: a second creation opens another task, or an update names a different ID.
    board = DashTaskStandin()
    run = "factory-dash-defaults"
    created = dash_status.creation(run, "validator")
    first = board.add_task(created)
    relaunch = board.add_task(dash_status.creation(run, "validator"))
    assert relaunch["task_id"] == first["task_id"] == created["task_id"]
    board.update_task(dash_status.update(run, "validator", "started", "seat started"))
    board.update_task(dash_status.update(run, "validator", "progress", "still working"))
    board.update_task(dash_status.update(run, "validator", "blocked", "need a decision"))
    board.update_task(dash_status.update(run, "validator", "completed", "seat finished"))
    assert set(board.tasks) == {dash_status.task_id(run, "validator")}


def test_update_objects_follow_the_agent_state_contract() -> None:
    # Claim: update() emits the Dash fields named for each agent-reported state.
    # Falsifier: started stays queued, blocked omits blocker, or ended is sent outward.
    run, seat = "factory-dash-defaults", "validator"
    task = dash_status.task_id(run, seat)
    started = dash_status.update(run, seat, "started")
    assert started["contract_version"] == 1 and started["task_id"] == task
    assert started["status"] == "in_progress"
    progressed = dash_status.update(run, seat, "progress", "working on tests")
    assert progressed["progress"] == dash_status.scrub("working on tests")
    blocked = dash_status.update(run, seat, "blocked", "need a decision")
    assert blocked["status"] == "blocked"
    assert blocked["blocker"] == dash_status.scrub("need a decision")
    completed = dash_status.update(run, seat, "completed", "tests committed")
    assert completed["status"] == "completed"
    assert completed["progress"] == dash_status.scrub("tests committed")
    started_with_summary = dash_status.update(run, seat, "started", "seat started")
    assert started_with_summary["progress"] == dash_status.scrub("seat started")
    with pytest.raises(ValueError):
        dash_status.update(run, seat, "ended")
    for state in ("progress", "blocked"):
        for summary in ("", "   ", "\n\t", "\x00"):
            with pytest.raises(ValueError):
                dash_status.update(run, seat, state, summary)
    linked = dash_status.update(run, seat, "progress", "https://example.invalid/secret")
    assert "[redacted]" in linked["progress"]
    assert "https://example.invalid/secret" not in linked["progress"]
    tokened = dash_status.update(run, seat, "blocked", "token=fake-secret-value")
    assert "[redacted]" in tokened["blocker"]
    assert "fake-secret-value" not in tokened["blocker"]


def _creation_json_texts(run: str) -> tuple[str, str]:
    payload = dash_status.creation(run, "validator")
    return json.dumps(payload), json.dumps(payload, separators=(",", ":"))


def test_instruction_shapes_follow_the_reporting_roles() -> None:
    # Claim: Validator instruction contains the creation JSON; Orchestrator contains
    # the Validator task ID and not that JSON; authors share one text with no task ID.
    # Falsifier: every seat still gets the old common instruction, or an author
    # prompt names a Dash task.
    run = "factory-dash-defaults"
    ids = {seat: dash_status.task_id(run, seat) for seat in SEATS}
    texts = {seat: dash_status.instruction(run, seat) for seat in SEATS}
    spaced, compact = _creation_json_texts(run)
    assert spaced in texts["validator"] or compact in texts["validator"]
    assert ids["validator"] in texts["orchestrator"]
    assert spaced not in texts["orchestrator"]
    assert compact not in texts["orchestrator"]
    for seat in ("orchestrator", "coder", "tester"):
        assert ids[seat] not in texts["orchestrator"]
    assert texts["coder"] == texts["tester"]
    for seat in SEATS:
        assert ids[seat] not in texts["coder"]
        assert ids[seat] not in texts["tester"]
        assert dash_status.instruction(run, seat) == texts[seat]


def test_cli_prints_creation_update_and_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: the script entry points print the same objects the functions return.
    # Falsifier: the CLI invents a second ID or a different update payload.
    home = synthetic_home(tmp_path, monkeypatch)
    env = isolated_env(home)
    env["PYTHONPATH"] = str(REPO)
    run, seat = "factory-dash-defaults", "validator"

    def cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )

    created = cli("creation", "--run", run, "--seat", seat)
    assert created.returncode == 0, created.stderr
    assert json.loads(created.stdout) == dash_status.creation(run, seat)
    updated = cli(
        "update",
        "--run",
        run,
        "--seat",
        seat,
        "--state",
        "progress",
        "--summary",
        "working",
    )
    assert updated.returncode == 0, updated.stderr
    assert json.loads(updated.stdout) == dash_status.update(run, seat, "progress", "working")
    instructed = cli("instruction", "--run", run, "--seat", seat)
    assert instructed.returncode == 0, instructed.stderr
    assert instructed.stdout == dash_status.instruction(run, seat) or instructed.stdout == (
        dash_status.instruction(run, seat) + "\n"
    )
    refused = cli("task-id", "--run", "bad run", "--seat", seat)
    assert refused.returncode == 64
    assert refused.stderr
    for other in NON_REPORTING_SEATS:
        blocked_creation = cli("creation", "--run", run, "--seat", other)
        assert blocked_creation.returncode == 64
        assert blocked_creation.stderr
        blocked_update = cli(
            "update", "--run", run, "--seat", other, "--state", "started"
        )
        assert blocked_update.returncode == 64
        assert blocked_update.stderr
