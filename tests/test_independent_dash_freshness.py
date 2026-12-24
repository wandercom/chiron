"""Independent host-observed due vs delivered Validator reports, no live Dash."""

import json
import subprocess
import sys

import pytest

from harness import dash_status
from tests.dash_status_support import read_rows, seat_log, write_run_root


def start(tmp_path):
    root = write_run_root(tmp_path / "run", "fixture-freshness")
    v = dash_status.record(root, "validator", "started", delivered=True)
    assert status(root)["last_agent"] == v
    assert not status(root)["degraded"]
    return root, v


def status(root):
    return dash_status.status(root)["validator"]


@pytest.mark.parametrize("seat", ["coder", "tester", "orchestrator", "validator"])
def test_actual_observed_blocked_requires_fresh_validator_report(tmp_path, seat):
    root, v = start(tmp_path)
    # Host has observed a real seat transition, never a reported update.
    row = dash_status.observe(root, seat, "blocked")
    assert row["source"] == "observed" and row["delivered"] is False
    assert status(root)["last_agent"] == v
    assert status(root)["degraded"], "missing Validator report after observed lane blocker"
    assert dash_status.status(root)[seat]["last_observed"] == row
    fresh = dash_status.record(
        root, "validator", "blocked", "Fixture blocker assessed", delivered=True
    )
    assert not status(root)["degraded"]
    assert status(root)["last_agent"] == fresh
    assert dash_status.observe(root, seat, "blocked") is None
    assert not status(root)["degraded"], "same host observation is not a new due report"
    failure = dash_status.record(
        root, "validator", "progress", "Fixture report failed", delivered=False, reason="failed"
    )
    assert status(root)["degraded"]
    assert status(root)["last_agent"] == failure


@pytest.mark.parametrize("seat", ["coder", "tester", "orchestrator", "validator"])
def test_actual_observed_end_requires_fresh_report_without_inventing_completion(tmp_path, seat):
    root, v = start(tmp_path)
    dash_status.observe(root, seat, "started")
    assert not status(root)["degraded"]
    ended = dash_status.observe(root, seat, "ended")
    assert (
        ended["state"] == "ended" and ended["source"] == "observed" and ended["delivered"] is False
    )
    assert status(root)["degraded"]
    assert status(root)["last_agent"] == v
    assert all(r["state"] != "completed" for r in read_rows(seat_log(root, seat)))
    if seat != "validator":
        fresh = dash_status.record(
            root, "validator", "progress", "Fixture lane end assessed", delivered=True
        )
        assert not status(root)["degraded"]
        assert status(root)["last_agent"] == fresh
        assert dash_status.observe(root, seat, "ended") is None
        assert not status(root)["degraded"]


def test_completed_before_validator_host_end_is_not_missing(tmp_path):
    root, v = start(tmp_path)
    done = dash_status.record(
        root, "validator", "completed", "Fixture acceptance complete", delivered=True
    )
    end = dash_status.observe(root, "validator", "ended")
    assert end["source"] == "observed"
    assert status(root)["last_agent"] == done
    assert not status(root)["degraded"]


def test_idle_starts_and_generic_activity_do_not_invent_agent_update(tmp_path):
    root, v = start(tmp_path)
    for seat in ("coder", "tester", "orchestrator"):
        dash_status.observe(root, seat, "started")
        assert not status(root)["degraded"]
        dash_status.observe(root, seat, "progress")
        assert status(root)["last_agent"] == v
        assert dash_status.status(root)[seat]["last_agent"] is None
    for _ in range(3):
        assert status(root)["last_agent"] == v
        assert not status(root)["degraded"]
    assert read_rows(seat_log(root, "validator")) == [v]


def test_late_second_distinct_due_is_not_satisfied_by_earlier_delivery(tmp_path):
    root, v = start(tmp_path)
    dash_status.observe(root, "coder", "blocked")
    fresh = dash_status.record(
        root, "validator", "progress", "Fixture coder blocked assessment", delivered=True
    )
    assert not status(root)["degraded"]
    dash_status.observe(root, "tester", "blocked")
    assert status(root)["degraded"]
    assert status(root)["last_agent"] == fresh


def test_own_validator_explicit_host_progress_is_due_not_delivered_progress(tmp_path):
    root, v = start(tmp_path)
    obs = dash_status.observe(root, "validator", "progress")
    m = status(root)
    assert m["last_agent"] == v
    assert m["last_observed"] == obs
    assert m["degraded"] and m["reporting_due"]
    assert m["last_due"]["state"] == "progress"
    assert m["last_due"]["source"] != "agent"
    fresh = dash_status.record(
        root, "validator", "progress", "Fixture actual assessment", delivered=True
    )
    assert status(root)["last_agent"] == fresh
    assert not status(root)["degraded"] and not status(root)["reporting_due"]


def test_cross_seat_due_evidence_not_falsely_labeled_validator_observation(tmp_path):
    root, v = start(tmp_path)
    obs = dash_status.observe(root, "coder", "blocked")
    m = status(root)
    assert m["degraded"] and m["reporting_due"]
    assert m["last_agent"] == v
    assert m["last_observed"] is None, "a coder observation must not become a Validator observation"
    assert m["last_due"]["source"] == "due"
    assert m["last_due"]["state"] == "blocked"
    assert m["last_due"].get("delivered", False) is False
    assert m["last_due"]["origin_seat"] == "coder"
    assert m["last_due"]["schema"] == "factory-dash-reporting-due/1"
    assert m["reporting_coverage"] == "observed-only"
    assert dash_status.status(root)["coder"]["last_observed"] == obs
    fresh = dash_status.record(
        root, "validator", "progress", "Fixture actual review", delivered=True
    )
    assert status(root)["last_agent"] == fresh
    assert not status(root)["reporting_due"]


def test_unsequenced_historical_cross_seat_observation_cannot_assume_freshness(tmp_path):
    root, v = start(tmp_path)
    # Older host-observed record written without the new cross-seat ordering marker.
    row = {
        **v,
        "seat": "coder",
        "task_id": dash_status.task_id("fixture-freshness", "coder"),
        "state": "blocked",
        "summary": "",
        "source": "observed",
        "delivered": False,
        "reason": "not-attempted",
    }
    path = seat_log(root, "coder")
    path.write_text(json.dumps(row) + "\n")
    path.chmod(0o600)
    m = status(root)
    assert m["last_agent"] == v
    assert m["degraded"] and m["reporting_coverage"] == "unsequenced-observations"
    assert m["last_observed"] is None


def test_matching_late_start_does_not_clear_earlier_pending_blocker(tmp_path):
    root, v = start(tmp_path)
    dash_status.observe(root, "coder", "blocked")
    original = status(root)["last_due"]
    assert status(root)["reporting_due"]
    dash_status.observe(root, "validator", "started")
    m = status(root)
    assert m["reporting_due"] and m["degraded"]
    assert m["last_due"] == original
    assert m["last_agent"] == v


def test_duplicate_delivered_started_cannot_clear_coder_blocker(tmp_path):
    root, _ = start(tmp_path)
    dash_status.observe(root, "coder", "blocked")
    before = status(root)["last_due"]
    dash_status.record(root, "validator", "started", delivered=True)
    after = status(root)
    assert after["degraded"] and after["reporting_due"]
    assert after["last_due"] == before


@pytest.mark.parametrize("malformed", [[], {}])
def test_malformed_observed_state_preserves_unreadable_coverage(tmp_path, malformed):
    root, _ = start(tmp_path)
    row = dash_status.observe(root, "coder", "blocked")
    row["state"] = malformed
    seat_log(root, "coder").write_text(json.dumps(row) + "\n")
    assert_unreadable(root)


def test_observed_validator_start_after_progress_keeps_coder_blocker(tmp_path):
    root, _ = start(tmp_path)
    progress = dash_status.record(root, "validator", "progress", "Fixture progress", delivered=True)
    dash_status.observe(root, "coder", "blocked")
    before = status(root)["last_due"]
    dash_status.observe(root, "validator", "started")
    after = status(root)
    assert after["last_agent"] == progress
    assert after["reporting_due"] and after["degraded"]
    assert after["last_due"] == before


def test_contended_validator_ledger_retains_actual_origin_exit(tmp_path):
    import fcntl

    root, v = start(tmp_path)
    with seat_log(root, "validator").open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            dash_status.observe(root, "coder", "ended")
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
    origin = dash_status.status(root)["coder"]["last_observed"]
    assert origin and origin["state"] == "ended"
    result = status(root)
    assert result["last_agent"] == v
    assert result["degraded"]


def test_origin_append_failure_cannot_reuse_orphan_occurrence(tmp_path, monkeypatch):
    root, _ = start(tmp_path)
    append = dash_status._append

    def fail_origin(stream, row):
        if row["source"] == "observed" and row["seat"] == "coder":
            raise OSError("fixture origin append failure")
        return append(stream, row)

    with monkeypatch.context() as m:
        m.setattr(dash_status, "_append", fail_origin)
        try:
            dash_status.observe(root, "coder", "blocked")
        except OSError:
            pass
    markers = [r for r in read_rows(seat_log(root, "validator")) if r["source"] == "due"]
    assert len(markers) == 1
    old_occurrence = markers[0]["occurrence"]
    ended = dash_status.observe(root, "coder", "ended")
    assert ended and ended["state"] == "ended"
    markers = [r for r in read_rows(seat_log(root, "validator")) if r["source"] == "due"]
    assert len(markers) == 2
    assert markers[1]["occurrence"] != old_occurrence
    assert status(root)["degraded"]


@pytest.mark.parametrize("malformed", [[], {}])
def test_malformed_due_marker_state_is_reported_unreadable(tmp_path, malformed):
    root, _ = start(tmp_path)
    dash_status.observe(root, "coder", "blocked")
    path = seat_log(root, "validator")
    rows = read_rows(path)
    marker = next(row for row in rows if row["source"] == "due")
    marker["state"] = malformed
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert_unreadable(root)


def assert_unreadable(root):
    with pytest.raises(ValueError):
        status(root)
    result = subprocess.run(
        [sys.executable, dash_status.__file__, "show", "--root", str(root)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 64
    assert "Traceback" not in result.stderr
    assert "invalid" in result.stderr.lower() or "unreadable" in result.stderr.lower()
    assert not result.stdout.strip()


def test_orphan_marker_never_covers_distinct_same_state_origin_under_contention(
    tmp_path, monkeypatch
):
    import fcntl

    root, _ = start(tmp_path)
    append = dash_status._append

    def fail_origin(stream, row):
        if row["source"] == "observed" and row["seat"] == "coder":
            raise OSError("fixture origin append failure")
        return append(stream, row)

    with monkeypatch.context() as m:
        m.setattr(dash_status, "_append", fail_origin)
        try:
            dash_status.observe(root, "coder", "blocked")
        except OSError:
            pass
    assert read_rows(seat_log(root, "coder")) == []
    markers = [r for r in read_rows(seat_log(root, "validator")) if r["source"] == "due"]
    assert len(markers) == 1 and markers[0]["state"] == "blocked"
    dash_status.record(root, "validator", "progress", "Fixture reviewed", delivered=True)
    with seat_log(root, "validator").open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            dash_status.observe(root, "coder", "blocked")
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
    origin = dash_status.status(root)["coder"]["last_observed"]
    assert origin and origin["state"] == "blocked"
    dash_status.record(root, "validator", "progress", "Fixture reviewed", delivered=True)
    result = status(root)
    assert result["degraded"]
    assert result["reporting_coverage"] == "unsequenced-observations"


def test_malformed_validator_ledger_does_not_drop_unrelated_lane_start(tmp_path):
    root, v = start(tmp_path)
    path = seat_log(root, "validator")
    original = path.read_bytes()
    path.write_bytes(original + b"{invalid fixture json\n")
    try:
        dash_status.observe(root, "tester", "started")
    except ValueError:
        pass
    rows = read_rows(seat_log(root, "tester"))
    assert len(rows) == 1
    origin = rows[0]
    assert origin["state"] == "started" and origin["source"] == "observed"
    assert not origin["delivered"]
    with pytest.raises(ValueError):
        status(root)
    result = subprocess.run(
        [sys.executable, dash_status.__file__, "show", "--root", str(root)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 64
    assert "Traceback" not in result.stderr
    assert "Expecting property name enclosed in double quotes" in result.stderr
    assert not result.stdout.strip()
    path.write_bytes(original)
    restored = dash_status.status(root)
    assert restored["validator"]["last_agent"] == v
    assert restored["tester"]["last_observed"] == origin
    assert restored["validator"]["reporting_coverage"] in {
        "observed-only",
        "unsequenced-observations",
    }


@pytest.mark.parametrize("seat", ["coder", "tester", "orchestrator"])
def test_contended_ordinary_lane_start_does_not_poison_confirmed_completion(tmp_path, seat):
    import fcntl

    root, _ = start(tmp_path)
    with seat_log(root, "validator").open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            dash_status.observe(root, seat, "started")
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
    origin = dash_status.status(root)[seat]["last_observed"]
    assert origin["state"] == "started" and origin["source"] == "observed"
    completed = dash_status.record(
        root, "validator", "completed", "Fixture accepted", delivered=True
    )
    result = status(root)
    assert result["last_agent"] == completed
    assert not result["degraded"] and not result["reporting_due"]
    assert dash_status.status(root)[seat]["last_observed"] == origin


def test_matched_obligation_after_ordinary_contention_can_complete(tmp_path):
    import fcntl

    root, _ = start(tmp_path)
    with seat_log(root, "validator").open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            dash_status.observe(root, "coder", "started")
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
    dash_status.observe(root, "coder", "blocked")
    assert status(root)["degraded"] and status(root)["reporting_due"]
    completed = dash_status.record(
        root, "validator", "completed", "Fixture accepted", delivered=True
    )
    result = status(root)
    assert result["last_agent"] == completed
    assert not result["degraded"] and not result["reporting_due"]


@pytest.mark.parametrize("state", ["blocked", "ended"])
def test_unmatched_obligation_not_cleared_by_completed_after_contention(tmp_path, state):
    import fcntl

    root, _ = start(tmp_path)
    with seat_log(root, "validator").open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            dash_status.observe(root, "coder", state)
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
    origin = dash_status.status(root)["coder"]["last_observed"]
    assert origin["state"] == state
    completed = dash_status.record(
        root, "validator", "completed", "Fixture accepted", delivered=True
    )
    result = status(root)
    assert result["last_agent"] == completed
    assert result["degraded"]
    assert result["reporting_coverage"] == "unsequenced-observations"


def test_confirmed_completion_does_not_hide_malformed_ledger(tmp_path):
    root, _ = start(tmp_path)
    dash_status.observe(root, "coder", "blocked")
    dash_status.record(root, "validator", "completed", "Fixture accepted", delivered=True)
    assert not status(root)["degraded"]
    path = seat_log(root, "validator")
    rows = read_rows(path)
    marker = next(row for row in rows if row["source"] == "due")
    marker["state"] = {}
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert_unreadable(root)
