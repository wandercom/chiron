"""Independent distinct screen episode after a native-confirmed intermediate prompt."""

import importlib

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
POSSIBLE = "FACTORY_SEAT_DIALOG_POSSIBLE"
CONFIRMED = "FACTORY_SEAT_DIALOG"


def test_identical_usage_after_distinct_confirmed_prompt_is_new_screen_episode(
    tmp_path, monkeypatch
):
    fixture = native_terminal(
        tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL
    )
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        state = {"exits": 0}
        (root / "orchestrator-session-id").write_text(lane.raw()["session_id"] + "\n")
        shown = [USAGE]
        fake_screen(monkeypatch, lambda: shown[0])
        sample(root, doc, state)
        assert not notices(root)
        sample(root, doc, state, 3)
        assert kinds(root) == [POSSIBLE]
        assert_possible(notices(root)[0])
        assert "usage_limit" in notices(root)[0]

        # Real native provider emits the distinct intermediate question.
        shown[0] = PROMPT
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        sample(root, doc, state, 3)
        assert kinds(root) == [POSSIBLE, CONFIRMED]
        assert_confirmed(notices(root)[1], "permission_prompt")

        # Returning to the first raw screen now begins a new episode.
        shown[0] = USAGE
        sample(root, doc, state)
        assert kinds(root) == [POSSIBLE, CONFIRMED]
        sample(root, doc, state, 3)
        assert kinds(root) == [POSSIBLE, CONFIRMED, POSSIBLE]
        assert_possible(notices(root)[2])
        assert "usage_limit" in notices(root)[2]

        # No new raw dialog episode: intermittent native inspection must not
        # repeat the same second screen observation.
        module = importlib.import_module("harness.persistent_lane")

        def unavailable(*_):
            raise OSError("synthetic temporary native read fault")

        for _ in range(3):
            with monkeypatch.context() as patch:
                patch.setattr(module, "inspect", unavailable)
                sample(root, doc, state, 3)
            sample(root, doc, state, 3)
        assert kinds(root) == [POSSIBLE, CONFIRMED, POSSIBLE]
    finally:
        fixture.close()
