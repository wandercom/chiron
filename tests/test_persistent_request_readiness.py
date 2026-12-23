"""Author-side hosted startup race controls without a process, socket, or native input."""
import importlib
from pathlib import Path

import pytest


@pytest.mark.parametrize("observed_identity", ["", None, "known-session"])
@pytest.mark.parametrize("agent", ["agy", "muse"])
@pytest.mark.parametrize("thread", ["", None])
def test_empty_hosted_thread_during_public_identity_binding_is_locally_busy(
    tmp_path, monkeypatch, observed_identity, agent, thread,
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "harness"))
    lane = importlib.import_module("persistent_lane")
    current = {
        "session_id": observed_identity,
        "transport": lane.TERMINAL,
        "agent": agent,
    }
    monkeypatch.setattr(lane, "inspect", lambda *_: current)

    def forbidden(*_a, **_kw):
        pytest.fail("unbound request attempted network or input")

    monkeypatch.setattr(lane.socket, "socket", forbidden)
    assert lane.request(tmp_path, "coder", "message", thread)["state"] == "busy"
    with pytest.raises(ValueError, match="conversation mismatch"):
        lane.request(tmp_path, "coder", "message", "different-session")
