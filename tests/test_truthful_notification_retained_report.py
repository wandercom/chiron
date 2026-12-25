"""A retained native report is not proof of later screen state (synthetic only)."""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from harness import lane_watchdog, persistent_lane, run_lifecycle

SAME = (
    "Requesting permission for:\n   sleep 300\nRun this command?\n"
    "> 1. Yes, run command\n  4. No, cancel\n  ctrl+g edit/expand command\n"
)
DISTINCT = "You've hit your usage limit · resets 3pm\n"
CONFIRMED = "FACTORY_SEAT_DIALOG"
POSSIBLE = "FACTORY_SEAT_DIALOG_POSSIBLE"


@pytest.fixture
def retained_case(tmp_path, monkeypatch):
    root = tmp_path / "run"
    root.mkdir()
    worker = {"pid": 900101, "started": "worker-fixture"}
    wrapper = {"pid": 900102, "started": "wrapper-fixture"}
    process_table = {
        worker["pid"]: {**worker, "ppid": wrapper["pid"], "state": "S"},
        wrapper["pid"]: {**wrapper, "ppid": 1, "state": "S"},
    }
    monkeypatch.setattr(lane_watchdog, "process_snapshot", lambda: process_table)
    receipt = {
        "schema": "factory-worker-process/1", "slot": "orchestrator", "status": "running",
        "worker": worker, "wrapper": wrapper,
    }
    (root / "orchestrator-process.json").write_text(json.dumps(receipt))
    record = {
        "schema": persistent_lane.SCHEMA, "root": str(root.resolve()), "slot": "orchestrator",
        "worker": worker, "wrapper": wrapper, "transport": "native-terminal",
        "session_started": True, "session_id": "owned-fixture-session",
        "phase": "asking-operator", "asking": "permission_prompt",
        "last_native_event": {"event": "Notification", "at": 123.0},
    }
    native = root / "orchestrator-persistent.json"
    native.write_text(json.dumps(record))
    case = SimpleNamespace(
        root=root, doc={"tmux_socket": "fixture"}, state={"exits": 0},
        screen=SAME, readable=True, notices=[], captures=0, native=native,
    )

    def tmux(_doc, *argv):
        if argv[0] == "display-message":
            return subprocess.CompletedProcess(
                [], 0, "$1\t@2\t%3\t900102\t80\trun\torchestrator\n", ""
            )
        if argv[0] == "capture-pane":
            case.captures += 1
            return subprocess.CompletedProcess(
                [], 0 if case.readable else 1, case.screen if case.readable else "", ""
            )
        raise AssertionError("Unexpected operation on an inert fixture")

    monkeypatch.setattr(run_lifecycle, "_tmux", tmux)
    monkeypatch.setattr(run_lifecycle, "_tell", lambda _root, _doc, text: case.notices.append(text))
    assert lane_watchdog.LaneWatch._dialog(SAME, 80)["kinds"] == ["permission_prompt"]
    assert lane_watchdog.LaneWatch._dialog(DISTINCT, 80)["kinds"] == ["usage_limit"]
    return case


def poll(case, count=1):
    for _ in range(count):
        run_lifecycle._orchestrator_watch(case.root, case.doc, case.state)


def names(case):
    return [text.split(" ", 1)[0] for text in case.notices]


def test_same_reported_kind_is_not_a_second_possible_notice(retained_case):
    poll(retained_case, 4)
    assert names(retained_case) == [CONFIRMED]


def test_distinct_later_screen_stays_possible_with_no_new_native_event(retained_case):
    case = retained_case
    poll(case, 2)
    assert names(case) == [CONFIRMED]
    original = case.native.read_bytes()
    case.screen = DISTINCT
    poll(case)
    assert names(case) == [CONFIRMED]  # debounce is still two stable observations
    poll(case, 3)
    assert names(case) == [CONFIRMED, POSSIBLE]
    assert "usage_limit" in case.notices[1] and "unverified" in case.notices[1]
    assert case.native.read_bytes() == original


def test_unreadable_screen_does_not_supply_a_consecutive_sample(retained_case):
    case = retained_case
    poll(case)
    case.screen = DISTINCT
    poll(case)
    case.readable = False
    poll(case)
    case.readable = True
    poll(case)
    assert names(case) == [CONFIRMED]
    poll(case, 2)
    assert names(case) == [CONFIRMED, POSSIBLE]


def test_refused_native_publication_does_not_suppress_screen_evidence(retained_case):
    case = retained_case

    def publish(text, report):
        # Publication recheck failed for this native report, but the
        # current run can still receive a properly uncertain screen observation.
        if report is not None:
            return False
        case.notices.append(text)
        return True

    case.state["publish"] = publish
    poll(case, 4)
    assert names(case) == [POSSIBLE]
    assert "permission_prompt" in case.notices[0] and "unverified" in case.notices[0]
