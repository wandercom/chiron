"""Local Dash status records, degraded reporting, and isolation between seats.

Oracle: Dash status contract ``record``, ``observe``, ``status`` and CLI rules.
Authority: normative.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from harness import dash_status
from tests.dash_status_support import (
    NON_REPORTING_SEATS,
    RECORD_KEYS,
    SEATS,
    file_bytes,
    isolated_env,
    mode_bits,
    read_rows,
    seat_log,
    synthetic_home,
    write_run_root,
)

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "harness" / "dash_status.py"
FAKE_URL = "https://example.invalid/dash-fixture/progress"


def _cli(args: list[str], home: Path) -> subprocess.CompletedProcess[str]:
    env = isolated_env(home)
    env["PYTHONPATH"] = str(REPO)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_record_appends_one_scrubbed_row_in_the_seat_file(tmp_path: Path) -> None:
    # Claim: record writes exactly the contract keys to that seat's file, with a scrubbed summary.
    # Falsifier: a secret survives in the row, a key is missing, or the row lands
    # in another seat's file.
    root = write_run_root(tmp_path / "run")
    row = dash_status.record(
        root,
        "validator",
        "progress",
        f"working {FAKE_URL}",
        delivered=True,
    )
    assert set(row) == set(RECORD_KEYS)
    assert row["schema"] == dash_status.SCHEMA
    assert row["task_id"] == dash_status.task_id("dash-run", "validator")
    assert row["seat"] == "validator"
    assert row["state"] == "progress"
    assert row["source"] == "agent"
    assert row["delivered"] is True
    assert row["reason"] is None
    assert FAKE_URL not in row["summary"]
    assert "[redacted]" in row["summary"]
    datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
    stored = read_rows(seat_log(root, "validator"))
    assert stored == [row]
    assert mode_bits(root / "dash-status") == 0o700
    assert mode_bits(seat_log(root, "validator")) == 0o600
    for seat in SEATS:
        if seat != "validator":
            assert not seat_log(root, seat).exists()


def test_recording_one_seat_leaves_the_others_byte_identical(tmp_path: Path) -> None:
    # Claim: each seat has its own record file; writing one does not change the others.
    # Falsifier: a Validator status rewrites another seat's file or a shared log.
    root = write_run_root(tmp_path / "run")
    dash_status.observe(root, "coder", "started")
    dash_status.observe(root, "tester", "started")
    dash_status.record(
        root, "validator", "started", delivered=False, reason="not-configured"
    )
    before = {seat: file_bytes(seat_log(root, seat)) for seat in SEATS}
    dash_status.record(root, "validator", "progress", "still working", delivered=True)
    after = {seat: file_bytes(seat_log(root, seat)) for seat in SEATS}
    assert after["validator"] != before["validator"]
    for seat in SEATS:
        if seat != "validator":
            assert after[seat] == before[seat]


@pytest.mark.parametrize("reason", ["not-configured", "failed"])
def test_not_delivered_record_succeeds_and_status_shows_degraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    # Claim: a not-delivered record is a successful local write and status/show
    # report degraded with its reason.
    # Falsifier: a missing connector fails the command, or degraded reporting is hidden.
    home = synthetic_home(tmp_path, monkeypatch)
    root = write_run_root(tmp_path / "run")
    result = _cli(
        [
            "record",
            "--root",
            str(root),
            "--seat",
            "validator",
            "--state",
            "started",
            "--not-delivered",
            reason,
        ],
        home,
    )
    assert result.returncode == 0, result.stderr
    printed = json.loads(result.stdout)
    assert printed["delivered"] is False
    assert printed["reason"] == reason
    shown = dash_status.status(root)
    assert shown["validator"]["degraded"] is True
    assert shown["validator"]["last_agent"]["reason"] == reason
    cli_show = _cli(["show", "--root", str(root)], home)
    assert cli_show.returncode == 0, cli_show.stderr
    assert json.loads(cli_show.stdout)["validator"]["degraded"] is True


def test_delivered_agent_row_clears_degraded(tmp_path: Path) -> None:
    # Claim: degraded is false only when the most recent agent row was delivered.
    # Falsifier: a successful Dash report is still shown as degraded, or a later failure is hidden.
    root = write_run_root(tmp_path / "run")
    dash_status.record(root, "validator", "started", delivered=False, reason="failed")
    assert dash_status.status(root)["validator"]["degraded"] is True
    dash_status.record(root, "validator", "progress", "retry succeeded", delivered=True)
    mapping = dash_status.status(root)["validator"]
    assert mapping["degraded"] is False
    assert mapping["last_agent"]["delivered"] is True
    assert mapping["rows"] == 2
    empty = dash_status.status(root)["tester"]
    assert empty == {
        "task_id": dash_status.task_id("dash-run", "tester"),
        "rows": 0,
        "last_agent": None,
        "last_observed": None,
        "degraded": False,
    }


@pytest.mark.parametrize(
    "kwargs",
    [
        {"seat": "author", "state": "started", "delivered": True},
        {"seat": "validator", "state": "unknown", "delivered": True},
        {"seat": "validator", "state": "started", "delivered": True, "reason": "failed"},
        {"seat": "validator", "state": "started", "delivered": False, "reason": None},
        {"seat": "validator", "state": "started", "delivered": False, "reason": "nope"},
        {"seat": "validator", "state": "ended", "delivered": False, "reason": "failed"},
        {
            "seat": "validator",
            "state": "started",
            "delivered": False,
            "reason": "not-attempted",
        },
        {
            "seat": "tester",
            "state": "completed",
            "delivered": False,
            "reason": "not-attempted",
            "source": "observed",
        },
        {
            "seat": "tester",
            "state": "started",
            "delivered": True,
            "source": "observed",
        },
        {
            "seat": "tester",
            "state": "started",
            "delivered": False,
            "reason": "failed",
            "source": "observed",
        },
    ],
)
def test_invalid_record_combinations_write_nothing(tmp_path: Path, kwargs: dict) -> None:
    # Claim: a broken record rule raises ValueError and writes nothing.
    # Falsifier: an observed row is marked delivered or completed, or an illegal
    # agent row is stored.
    root = write_run_root(tmp_path / "run")
    with pytest.raises(ValueError):
        dash_status.record(root, summary="", **kwargs)
    seat = kwargs["seat"] if kwargs["seat"] in SEATS else "validator"
    assert not (root / "dash-status").exists() or read_rows(seat_log(root, seat)) == []


def test_cli_invalid_record_exits_64_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: invalid CLI arguments exit 64, speak on stderr, and write nothing.
    # Falsifier: a refused record still appends a row or exits 0.
    home = synthetic_home(tmp_path, monkeypatch)
    root = write_run_root(tmp_path / "run")
    result = _cli(
        [
            "record",
            "--root",
            str(root),
            "--seat",
            "validator",
            "--state",
            "ended",
            "--delivered",
        ],
        home,
    )
    assert result.returncode == 64
    assert result.stderr
    assert not seat_log(root, "validator").exists()


def test_observe_is_idempotent_and_never_marks_delivered_or_completed(tmp_path: Path) -> None:
    # Claim: observe writes a not-attempted observed row once per state change.
    # Falsifier: a repeated start adds a second row, or an observation is stored
    # as delivered/completed.
    root = write_run_root(tmp_path / "run")
    first = dash_status.observe(root, "validator", "started")
    assert first is not None
    assert first["source"] == "observed"
    assert first["delivered"] is False
    assert first["reason"] == "not-attempted"
    assert first["state"] == "started"
    assert dash_status.observe(root, "validator", "started") is None
    blocked = dash_status.observe(root, "validator", "blocked")
    assert blocked is not None and blocked["state"] == "blocked"
    ended = dash_status.observe(root, "validator", "ended")
    assert ended is not None and ended["state"] == "ended"
    rows = read_rows(seat_log(root, "validator"))
    assert [row["state"] for row in rows] == ["started", "blocked", "ended"]
    assert all(row["delivered"] is False and row["state"] != "completed" for row in rows)
    mapping = dash_status.status(root)["validator"]
    assert mapping["last_observed"]["state"] == "ended"
    assert mapping["degraded"] is True


def test_symlink_record_targets_are_refused(tmp_path: Path) -> None:
    # Claim: a symlink at dash-status or the seat file is refused.
    # Falsifier: status rows are written through a link into another directory.
    root = write_run_root(tmp_path / "run")
    target = tmp_path / "elsewhere"
    target.mkdir()
    (root / "dash-status").symlink_to(target)
    with pytest.raises((ValueError, OSError)):
        dash_status.record(root, "validator", "started", delivered=True)
    assert list(target.iterdir()) == []


def test_malformed_status_line_is_an_error(tmp_path: Path) -> None:
    # Claim: status refuses a malformed line instead of skipping it.
    # Falsifier: a corrupt row is ignored and the seat looks healthy.
    root = write_run_root(tmp_path / "run")
    dash_status.record(root, "validator", "started", delivered=True)
    with seat_log(root, "validator").open("a", encoding="utf-8") as handle:
        handle.write("{not-json\n")
    with pytest.raises(ValueError):
        dash_status.status(root)


def test_local_write_failure_is_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: a local write failure raises OSError and the CLI exits non-zero other than 64.
    # Falsifier: a failed append is reported as success.
    home = synthetic_home(tmp_path, monkeypatch)
    root = write_run_root(tmp_path / "run")
    dash_status.record(root, "validator", "started", delivered=True)
    ledger = seat_log(root, "validator")
    retained = ledger.rename(ledger.with_suffix(".retained"))
    original = retained.read_bytes()
    ledger.mkdir()  # Opening a directory for append fails regardless of the effective UID.
    with pytest.raises(IsADirectoryError):
        dash_status.record(
            root, "validator", "progress", "still working", delivered=True
        )
    result = _cli(
        [
            "record",
            "--root",
            str(root),
            "--seat",
            "validator",
            "--state",
            "progress",
            "--summary",
            "still working",
            "--delivered",
        ],
        home,
    )
    assert result.returncode == 74
    assert result.stderr.strip() == "reporting unavailable: local ledger unavailable"
    assert not result.stdout
    assert retained.read_bytes() == original


def test_status_is_read_only(tmp_path: Path) -> None:
    # Claim: status does not create or rewrite record files.
    # Falsifier: a show/status call creates dash-status or changes a seat file.
    root = write_run_root(tmp_path / "run")
    before = {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    dash_status.status(root)
    after = {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    assert after == before
    assert not (root / "dash-status").exists()


@pytest.mark.parametrize("seat", NON_REPORTING_SEATS)
def test_agent_records_are_refused_for_non_validator_seats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str
) -> None:
    # Claim: agent rows exist only for the Validator; other seats raise and write nothing.
    # Falsifier: a Coder or Tester agent report is stored in that seat's ledger.
    home = synthetic_home(tmp_path, monkeypatch)
    root = write_run_root(tmp_path / "run")
    with pytest.raises(ValueError):
        dash_status.record(root, seat, "started", "started", delivered=True)
    assert not seat_log(root, seat).exists()
    refused = _cli(
        [
            "record",
            "--root",
            str(root),
            "--seat",
            seat,
            "--state",
            "started",
            "--delivered",
        ],
        home,
    )
    assert refused.returncode == 64
    assert refused.stderr
    assert not seat_log(root, seat).exists()
    by_id = _cli(
        [
            "record",
            "--root",
            str(root),
            "--task-id",
            dash_status.task_id("dash-run", seat),
            "--state",
            "started",
            "--delivered",
        ],
        home,
    )
    assert by_id.returncode == 64
    assert by_id.stderr
    assert not seat_log(root, seat).exists()


def test_record_accepts_the_validator_task_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: record --task-id writes the Validator ledger; any other ID exits 64.
    # Falsifier: a foreign task ID is accepted, or --task-id writes another seat.
    home = synthetic_home(tmp_path, monkeypatch)
    root = write_run_root(tmp_path / "run")
    task = dash_status.task_id("dash-run", "validator")
    recorded = _cli(
        [
            "record",
            "--root",
            str(root),
            "--task-id",
            task,
            "--state",
            "started",
            "--delivered",
        ],
        home,
    )
    assert recorded.returncode == 0, recorded.stderr
    row = json.loads(recorded.stdout)
    assert row["seat"] == "validator"
    assert row["task_id"] == task
    assert read_rows(seat_log(root, "validator")) == [row]
    refused = _cli(
        [
            "record",
            "--root",
            str(root),
            "--task-id",
            "not-this-run-seat",
            "--state",
            "started",
            "--delivered",
        ],
        home,
    )
    assert refused.returncode == 64
    assert refused.stderr
    assert len(read_rows(seat_log(root, "validator"))) == 1


def test_non_validator_status_has_no_agent_row_and_is_not_degraded(
    tmp_path: Path,
) -> None:
    # Claim: non-Validator seats keep last_agent null and degraded false; an agent
    # row in such a ledger is malformed.
    # Falsifier: an observed Coder seat looks degraded, or a planted agent row is shown.
    root = write_run_root(tmp_path / "run")
    dash_status.observe(root, "coder", "started")
    shown = dash_status.status(root)
    for seat in NON_REPORTING_SEATS:
        mapping = shown[seat]
        assert mapping["last_agent"] is None
        assert mapping["degraded"] is False
    planted = {
        "schema": dash_status.SCHEMA,
        "task_id": dash_status.task_id("dash-run", "coder"),
        "seat": "coder",
        "state": "started",
        "summary": "coder started",
        "source": "agent",
        "delivered": True,
        "reason": None,
        "ts": "2026-12-21T00:00:00+00:00",
    }
    path = seat_log(root, "coder")
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(planted) + "\n")
    with pytest.raises(ValueError):
        dash_status.status(root)


def test_contended_reporting_is_bounded_and_retry_appends_once(tmp_path, monkeypatch):
    import fcntl

    root = write_run_root(tmp_path / "held")
    dash_status.record(root, "validator", "started", delivered=True)
    ledger = seat_log(root, "validator")
    expected = ledger.read_bytes()
    monkeypatch.setattr(dash_status, "LEDGER_LOCK_TIMEOUT", 0.04)
    notices = []
    with ledger.open("rb") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(dash_status.LedgerBusy, match="reporting unavailable"):
            dash_status.status(root)
        with pytest.raises(dash_status.LedgerBusy, match="reporting unavailable"):
            dash_status.record(root, "validator", "progress", delivered=True)
        dash_status.host_event(root, "validator", notices.append, "started")
        assert len(notices) == 1 and b"local ledger unavailable" in notices[0]
        assert ledger.read_bytes() == expected
    dash_status.record(root, "validator", "progress", delivered=True)
    assert ledger.read_bytes().startswith(expected)
    assert dash_status.status(root)["validator"]["rows"] == 2


def test_new_retained_runs_with_same_basename_have_separate_reporting_ids(tmp_path, monkeypatch):
    from harness import run_record

    monkeypatch.setenv("FACTORY_REQUIRE_DASH", "0")
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([
        "git", "-C", str(repo), "-c", "user.name=Fixture", "-c",
        "user.email=fixture@example.invalid", "commit", "-q", "--allow-empty", "-m", "fixture",
    ], check=True)
    left, right = [
        run_record.create(tmp_path / name, "same", repo, b"synthetic reporting")
        for name in ("left", "right")
    ]
    ids = []
    for root in (left, right):
        instance = json.loads((root / "harness.json").read_text())["dash_reporting_instance"]
        creation = dash_status.creation("same", "validator", instance=instance)
        update = dash_status.update("same", "validator", "started", instance=instance)
        row = dash_status.record(root, "validator", "started", delivered=True)
        assert creation["task_id"] == update["task_id"] == row["task_id"]
        assert dash_status.status(root)["validator"]["task_id"] == row["task_id"]
        ids.append(row["task_id"])
    assert len(set([*ids, dash_status.task_id("same", "validator")])) == 3
