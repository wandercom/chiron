"""Post-seal actual fixture-owned receipt mismatch, no forged inspect output."""

import json

import pytest

from tests.test_dash_status_observe import DASH_NOTIFY_TERMINAL
from tests.test_independent_orchestrator_notification import (
    fake_screen,
    kinds,
    notices,
    sample,
)
from tests.test_persistent_lane import eventually, native_terminal


@pytest.mark.parametrize("identity", ["worker", "wrapper"])
def test_actual_stale_worker_receipt_refuses_native_report(tmp_path, monkeypatch, identity):
    fixture = native_terminal(tmp_path, monkeypatch, "orchestrator", "claude", DASH_NOTIFY_TERMINAL)
    lane = next(fixture)
    try:
        root = lane.root
        doc = {"run_id": "r", "tmux_socket": "fixture"}
        fake_screen(monkeypatch, lambda: None)
        (lane.folder / "notify-permission_prompt").touch()
        eventually(lambda: lane.raw().get("phase") == "asking-operator")
        path = root / "orchestrator-process.json"
        saved = path.read_bytes()
        data = json.loads(saved)
        data[identity] = {"pid": 99999999, "started": "fictional"}
        path.write_text(json.dumps(data))
        try:
            with pytest.raises(ValueError):
                lane.driver.inspect(root, "orchestrator")
            sample(root, doc, {"exits": 0}, 2)
            assert not notices(root)
        finally:
            path.write_bytes(saved)
        sample(root, doc, {"exits": 0}, 2)
        assert kinds(root) == ["FACTORY_SEAT_DIALOG"]
    finally:
        fixture.close()
