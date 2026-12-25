"""A retained native question does not mask a different screen-only observation."""

from tests.test_dash_status_observe import DASH_NOTIFY_TERMINAL
from tests.test_independent_orchestrator_notification import (
    PROMPT,
    assert_confirmed,
    assert_possible,
    fake_screen,
    kinds,
    notices,
    sample,
)
from tests.test_persistent_lane import eventually, native_terminal

USAGE = "working...\n You've hit your usage limit · resets 3pm (America/New_York)\n"


def test_lingering_native_question_does_not_mask_distinct_usage_screen(tmp_path, monkeypatch):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        state = {"exits": 0}
        shown = [PROMPT]
        fake_screen(monkeypatch, lambda: shown[0])
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        original_report = lane.raw()["last_native_event"]
        sample(root, doc, state, 3)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        assert_confirmed(notices(root)[0], "permission_prompt")
        shown[0] = USAGE
        sample(root, doc, state)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        sample(root, doc, state, 3)
        assert lane.raw()["last_native_event"] == original_report
        assert kinds(root) == ["FACTORY_SEAT_DIALOG", "FACTORY_SEAT_DIALOG_POSSIBLE"]
        assert_possible(notices(root)[1])
        assert "usage_limit" in notices(root)[1]
        assert "America/New_York" not in notices(root)[1]
        sample(root, doc, state, 3)
        assert len(notices(root)) == 2
    finally:
        fixture.close()


def test_same_kind_screen_does_not_duplicate_current_native_confirmation(tmp_path, monkeypatch):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        state = {"exits": 0}
        shown = [None]
        fake_screen(monkeypatch, lambda: shown[0])
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        sample(root, doc, state)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        shown[0] = PROMPT
        sample(root, doc, state, 4)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        assert_confirmed(notices(root)[0], "permission_prompt")
    finally:
        fixture.close()
