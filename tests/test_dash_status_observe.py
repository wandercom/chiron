"""Host observation of Dash status through the resident-seat native event path.

Oracle: Dash status contract host-observation rules, the Validator answer on
Notification reports, and contract amendment 2. The fixture extends the fake
native program from ``tests/test_persistent_lane.py`` so Notification reports
travel the same hook path as the other lifecycle reports.
Authority: normative.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness import dash_status
from tests.dash_status_support import read_rows, seat_log
from tests.test_persistent_lane import CLAUDE_TERMINAL, eventually, native_terminal
from tests.test_persistent_lane import claude_terminal as _claude_terminal

claude_terminal = _claude_terminal

# Same hook path as CLAUDE_TERMINAL. A test drops notify-<type> to emit that
# Notification report; idle_prompt is waiting-for-input, not a question.
DASH_NOTIFY_TERMINAL = CLAUDE_TERMINAL.replace(
    "hook('SessionStart')\n",
    "hook('SessionStart')\n"
    "def emit_pending_notifications():\n"
    "    for path in sorted(folder.glob('notify-*')):\n"
    "        kind = path.name.split('notify-', 1)[1]\n"
    "        path.unlink()\n"
    "        hook('Notification', notification_type=kind)\n",
).replace(
    "    if (folder / 'emit-stop').exists():\n",
    "    emit_pending_notifications()\n"
    "    if (folder / 'emit-stop').exists():\n",
)

QUESTION_TYPES = (
    "permission_prompt",
    "elicitation_dialog",
    "elicitation_url_dialog",
    "agent_needs_input",
)


def _observed_states(root: Path, seat: str) -> list[str]:
    return [
        row["state"]
        for row in read_rows(seat_log(root, seat))
        if row.get("source") == "observed"
    ]


def _lane_output_log(root: Path) -> Path:
    matches = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and "native-session-start" in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert matches, "seat produced no native-session-start line in its lane output log"
    return matches[0]


def _json_lines(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


@pytest.mark.parametrize("claude_terminal", ["coder"], indirect=True)
def test_session_start_and_end_are_observed_once(claude_terminal) -> None:
    # Claim: a resident seat's native start and end become observed started/ended
    # rows, without duplicates.
    # Falsifier: start is missing, end is recorded as completed, or a repeat writes
    # a second identical observation.
    lane = claude_terminal
    eventually(lambda: "started" in _observed_states(lane.root, "coder"))
    started = [
        row
        for row in read_rows(seat_log(lane.root, "coder"))
        if row["source"] == "observed"
    ]
    assert started[0]["state"] == "started"
    assert started[0]["delivered"] is False
    assert started[0]["reason"] == "not-attempted"
    assert started[0]["task_id"] == dash_status.task_id("r", "coder")
    assert dash_status.observe(lane.root, "coder", "started") is None
    ending = lane.plan("EXIT")
    lane.send(ending)
    eventually(lambda: lane.child.poll() is not None)
    eventually(lambda: "ended" in _observed_states(lane.root, "coder"))
    states = _observed_states(lane.root, "coder")
    assert states[0] == "started"
    assert states[-1] == "ended"
    assert states.count("started") == 1
    assert states.count("ended") == 1
    assert "completed" not in states


@pytest.mark.parametrize("notification_type", QUESTION_TYPES)
def test_operator_question_notification_is_observed_as_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notification_type: str
) -> None:
    # Claim: a Notification whose type is an operator question is observed as
    # blocked, and the seat phase is asking-operator.
    # Falsifier: a permission or input question leaves no blocked observation, or
    # is stored as completed.
    started = native_terminal(tmp_path, monkeypatch, "coder", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(started)
    try:
        eventually(lambda: "started" in _observed_states(lane.root, "coder"))
        (lane.folder / f"notify-{notification_type}").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        eventually(lambda: "blocked" in _observed_states(lane.root, "coder"))
        blocked = [
            row
            for row in read_rows(seat_log(lane.root, "coder"))
            if row.get("source") == "observed" and row.get("state") == "blocked"
        ]
        assert len(blocked) == 1
        assert blocked[0]["delivered"] is False
        assert blocked[0]["reason"] == "not-attempted"
        assert "completed" not in _observed_states(lane.root, "coder")
    finally:
        started.close()


def test_idle_prompt_notification_is_not_observed_as_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: a Notification whose type is idle_prompt is waiting for input and is
    # not observed as blocked.
    # Falsifier: an idle seat is recorded as blocked, so the board asks for a decision nobody made.
    started = native_terminal(tmp_path, monkeypatch, "coder", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(started)
    try:
        eventually(lambda: "started" in _observed_states(lane.root, "coder"))
        (lane.folder / "notify-idle_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "waiting-for-input")
        assert "blocked" not in _observed_states(lane.root, "coder")
        assert dash_status.status(lane.root)["coder"]["last_observed"]["state"] != "blocked"
    finally:
        started.close()


def test_failing_observation_write_does_not_stop_the_seat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: if the observation record cannot be written, the seat keeps running,
    # still takes a message, and the lane log gets dash-status-write-failed.
    # Falsifier: a dash-status write error stops the native session, or the failure
    # is swallowed with no typed log line.
    root = tmp_path / "native"
    root.mkdir()
    (root / "dash-status").write_text("not-a-directory\n", encoding="utf-8")
    started = native_terminal(tmp_path, monkeypatch, "coder", "claude", CLAUDE_TERMINAL)
    lane = next(started)
    try:
        eventually(lambda: lane.raw().get("phase") == "stop-reported")
        message = lane.plan("NO_STOP still working after a status write fault")
        lane.send(message)
        eventually(lambda: lane.send(message)["state"] == "observed")
        assert lane.child.poll() is None
        log = _lane_output_log(lane.root)
        failures = [
            row
            for row in _json_lines(log)
            if row.get("type") == "dash-status-write-failed" and row.get("seat") == "coder"
        ]
        assert failures, log.read_text(encoding="utf-8")
        assert (lane.root / "dash-status").is_file()
    finally:
        started.close()


def test_observe_resume_does_not_mint_a_second_task_or_duplicate_row(tmp_path: Path) -> None:
    # Claim: repeated observation and a resume keep one task ID and do not
    # duplicate the same observed state.
    # Falsifier: a relaunch writes a second started row or a different task ID
    # for the same seat.
    root = tmp_path / "run"
    root.mkdir()
    (root / "harness.json").write_text(json.dumps({"run_id": "r"}) + "\n", encoding="utf-8")
    first = dash_status.observe(root, "tester", "started")
    assert first is not None
    assert dash_status.observe(root, "tester", "started") is None
    rows = read_rows(seat_log(root, "tester"))
    assert len(rows) == 1
    assert {row["task_id"] for row in rows} == {dash_status.task_id("r", "tester")}
    mapping = dash_status.status(root)["tester"]
    assert mapping["last_agent"] is None
    assert mapping["degraded"] is False
