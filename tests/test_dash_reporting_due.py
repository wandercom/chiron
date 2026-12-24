"""Host reporting obligations stay distinct from Validator delivery evidence."""
import json
from datetime import UTC, datetime

import pytest

from harness import dash_status
from tests.dash_status_support import read_rows, seat_log, write_run_root


@pytest.mark.parametrize(("seat", "state"), [
    ("validator", "progress"), ("validator", "blocked"), ("validator", "ended"),
    ("coder", "blocked"), ("tester", "ended"),
])
def test_known_due_never_invents_delivery(tmp_path, seat, state):
    root = write_run_root(tmp_path / "run")
    start = dash_status.record(root, "validator", "started", delivered=True)
    observed = dash_status.observe(root, seat, state)
    assert observed["delivered"] is False
    snapshot = dash_status.status(root)["validator"]
    assert snapshot["last_agent"] == start
    assert snapshot["reporting_due"] and snapshot["degraded"]
    if seat != "validator":
        assert snapshot["last_due"]["origin_seat"] == seat
        assert snapshot["last_due"]["source"] == "due"
    assert dash_status.observe(root, seat, state) is None
    delivered = dash_status.record(root, "validator", "progress", "fixture update", delivered=True)
    snapshot = dash_status.status(root)["validator"]
    assert snapshot["last_agent"] == delivered
    assert not snapshot["reporting_due"] and not snapshot["degraded"]
    assert dash_status.observe(root, seat, state) is None
    assert not dash_status.status(root)["validator"]["degraded"]


def test_no_fabricated_progress_or_completion(tmp_path):
    root = write_run_root(tmp_path / "run")
    dash_status.record(root, "validator", "started", delivered=True)
    dash_status.observe(root, "validator", "started")
    assert not dash_status.status(root)["validator"]["degraded"]
    dash_status.observe(root, "coder", "started")
    dash_status.observe(root, "coder", "progress")
    assert not dash_status.status(root)["validator"]["degraded"]
    dash_status.record(root, "validator", "completed", delivered=True)
    dash_status.observe(root, "validator", "ended")
    assert not dash_status.status(root)["validator"]["degraded"]
    assert dash_status.status(root)["validator"]["last_agent"]["state"] == "completed"


def test_matching_start_preserves_prior_unresolved_blocker(tmp_path):
    root = write_run_root(tmp_path / "run")
    dash_status.record(root, "validator", "started", delivered=True)
    dash_status.observe(root, "coder", "blocked")
    previous = dash_status.status(root)["validator"]["last_due"]
    dash_status.observe(root, "validator", "started")
    now = dash_status.status(root)["validator"]
    assert now["reporting_due"] and now["degraded"]
    assert now["last_due"] == previous
    assert now["last_observed"]["state"] == "started"


def test_common_ledger_order_not_wall_clock(tmp_path, monkeypatch):
    root = write_run_root(tmp_path / "run")
    class Clock(datetime):
        value = datetime(2026, 1, 1, tzinfo=UTC)
        @classmethod
        def now(cls, tz=None):
            return cls.value
    monkeypatch.setattr(dash_status, "datetime", Clock)
    dash_status.record(root, "validator", "started", delivered=True)
    Clock.value = datetime(2025, 1, 1, tzinfo=UTC)
    dash_status.observe(root, "tester", "blocked")
    assert dash_status.status(root)["validator"]["degraded"]
    Clock.value = datetime(2024, 1, 1, tzinfo=UTC)
    dash_status.record(root, "validator", "blocked", "fixture", delivered=True)
    assert not dash_status.status(root)["validator"]["degraded"]


def test_legacy_unsequenced_host_row_is_unknown(tmp_path):
    root = write_run_root(tmp_path / "run")
    dash_status.record(root, "validator", "started", delivered=True)
    dash_status.observe(root, "tester", "started")
    path = seat_log(root, "tester")
    row = read_rows(path)[0]
    row["state"] = "blocked"
    with path.open("a") as stream:
        stream.write(json.dumps(row) + "\n")
    status = dash_status.status(root)["validator"]
    assert status["reporting_coverage"] == "unsequenced-observations"
    assert status["degraded"]
    assert status["last_agent"]["state"] == "started"
