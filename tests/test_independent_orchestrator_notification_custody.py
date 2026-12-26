"""Source-free current native projection and screen identity negative controls."""

from __future__ import annotations

import copy
import importlib
import subprocess

from harness import run_lifecycle
from tests.test_dash_status_observe import DASH_NOTIFY_TERMINAL
from tests.test_independent_orchestrator_notification import (
    PROMPT,
    assert_confirmed,
    fake_screen,
    kinds,
    notices,
    sample,
)
from tests.test_persistent_lane import eventually, native_terminal


def test_report_requires_current_bound_native_notification_not_phase_only(tmp_path, monkeypatch):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        fake_screen(monkeypatch, lambda: None)
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        projection = lane.driver.inspect(root, "orchestrator")
        assert projection["phase"] == "asking-operator"
        assert projection["session_started"] is True
        assert projection["last_native_event"]["event"] == "Notification"
        true_projection = copy.deepcopy(projection)
        bad_cases = [
            {"transport": "unsupported-fixture"},
            {"session_id": ""},
            {"observed_session_id": "not-current-bound-session"},
            {"session_started": False},
            {"asking": "idle_prompt"},
            {"last_native_event": {"event": "Stop", "at": projection["last_native_event"]["at"]}},
            {"last_native_event": {"event": "Notification", "at": -1}},
            {"last_native_event": None},
            {"worker": {"pid": 99999999, "started": "fictional"}},
            {"wrapper": {"pid": 99999999, "started": "fictional"}},
        ]
        # Calling the real validated projection above establishes a genuine
        # synthetic session. The public inspection seam supplies malformed
        # copies only here; no receipt or actual process is modified.
        module = importlib.import_module("harness.persistent_lane")
        with monkeypatch.context() as patch:
            selected = [None]

            def inspect(*args, **kwargs):
                if selected[0] is None:
                    raise ValueError("synthetic receipt unavailable")
                return selected[0]

            patch.setattr(lane.driver, "inspect", inspect)
            patch.setattr(module, "inspect", inspect)
            sample(root, doc, {"exits": 0}, 2)
            assert not notices(root)
            for fields in bad_cases:
                selected[0] = dict(true_projection, **fields)
                sample(root, doc, {"exits": 0}, 2)
                assert not notices(root), f"unqualified fields {sorted(fields)}"
        # Same actual session remains readable; positive control.
        sample(root, doc, {"exits": 0}, 2)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        assert_confirmed(notices(root)[0], "permission_prompt")
    finally:
        fixture.close()


def test_pane_replacement_cannot_complete_previous_samples(tmp_path, monkeypatch):
    root = tmp_path / "run"
    root.mkdir()
    doc = {"run_id": "run", "tmux_socket": "fixture"}
    state = {"exits": 0}
    meta = ["$1\t@2\t%3\t12345\t80\trun\torchestrator\n"]

    def tmux(_doc, *args):
        if args[0] == "display-message":
            return subprocess.CompletedProcess([], 0, meta[0], "")
        if args[0] == "capture-pane":
            return subprocess.CompletedProcess([], 0, PROMPT, "")
        raise AssertionError(f"unexpected tmux operation {args}")

    monkeypatch.setattr(run_lifecycle, "_tmux", tmux)
    sample(root, doc, state)
    assert not notices(root)
    meta[0] = "$1\t@2\t%4\t12346\t80\trun\torchestrator\n"
    sample(root, doc, state)
    assert not notices(root)
    sample(root, doc, state)
    assert kinds(root) == ["FACTORY_SEAT_DIALOG_POSSIBLE"]
