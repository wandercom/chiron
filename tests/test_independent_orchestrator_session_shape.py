"""Strict native session identity shape; synthetic retained records only."""

import copy
import importlib
import json

from tests.test_dash_status_observe import DASH_NOTIFY_TERMINAL
from tests.test_independent_orchestrator_notification import (
    assert_confirmed,
    fake_screen,
    kinds,
    notices,
    sample,
)
from tests.test_persistent_lane import eventually, native_terminal


def test_malformed_retained_session_id_never_confirms_even_if_projection_matches(
    tmp_path, monkeypatch
):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        fake_screen(monkeypatch, lambda: None)
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        projection = lane.driver.inspect(root, "orchestrator")
        assert isinstance(projection["session_id"], str) and projection["session_id"].strip()
        path = lane.folder / "orchestrator-persistent.json"
        saved = path.read_bytes()
        data = json.loads(saved)
        module = importlib.import_module("harness.persistent_lane")
        try:
            for malformed in ({}, {"id": "fixture"}, 7, True, " ", "\t", "\n"):
                mutated = copy.deepcopy(data)
                mutated["session_id"] = malformed
                path.write_text(json.dumps(mutated))
                forged = dict(projection, session_id=malformed)
                with monkeypatch.context() as patch:
                    patch.setattr(lane.driver, "inspect", lambda *_, value=forged: value)
                    patch.setattr(module, "inspect", lambda *_, value=forged: value)
                    sample(root, doc, {"exits": 0}, 2)
                assert not notices(root), (
                    f"invalid synthetic session type {type(malformed).__name__}"
                )
        finally:
            path.write_bytes(saved)
        sample(root, doc, {"exits": 0}, 2)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
        assert_confirmed(notices(root)[0], "permission_prompt")
    finally:
        fixture.close()
