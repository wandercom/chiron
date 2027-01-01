"""At the lease deadline ordinary work reopens, while kept work needs an override."""

import json
from datetime import timedelta

import pytest

from harness.keeper import FileSource, Refused
from tests.keeper_support import APPROVAL, ORDER, SPECIFICATION, TASKS_SCHEMA, Clock


@pytest.fixture
def claims(tmp_path):
    tasks = [
        {
            "id": task,
            "workstream": stream,
            "title": f"Build {stream}",
            "repo": str(tmp_path),
            "goal": "g1",
            "after": [],
            "approval": APPROVAL,
            "specification": {"file": SPECIFICATION, "sha256": "a" * 64},
            "handover": {"dir": str(tmp_path), "order": list(ORDER)},
        }
        for task, stream in (("ordinary", "first"), ("kept", "second"))
    ]
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps({"schema": TASKS_SCHEMA, "tasks": tasks}), encoding="utf-8")
    clock = Clock()
    source = FileSource(path, clock=clock)
    source.claim("ordinary", "worker-a", branch="first", lease_seconds=60)
    source.claim("kept", "worker-b", branch="second", lease_seconds=60, keep="second-1")
    return source, clock


def test_ordinary_claim_reopens_exactly_at_expiration(claims):
    """Catch early release and a lease that still excludes another worker at equality."""
    source, clock = claims
    clock.advance(59)
    assert source.holder("ordinary") == "worker-a"
    assert "ordinary" not in {task.id for task in source.ready()}
    with pytest.raises(Refused) as denied:
        source.claim("ordinary", "worker-c", branch="retry", lease_seconds=60)
    assert denied.value.reason == "held-by"
    assert denied.value.detail["holder"] == "worker-a"

    clock.advance(1)
    assert source.holder("ordinary") is None
    assert "ordinary" in {task.id for task in source.ready()}
    source.claim("ordinary", "worker-c", branch="retry", lease_seconds=60)
    assert source.holder("ordinary") == "worker-c"
    assert source.holder("kept") == "worker-b"


def test_kept_claim_goes_silent_without_releasing_at_expiration(claims):
    """Catch late silence, automatic takeover or an override that leaves work locked."""
    source, clock = claims
    deadline = clock() + timedelta(seconds=60)
    clock.advance(59)
    assert source.silent() == []
    assert source.holder("kept") == "worker-b"
    assert "kept" not in {task.id for task in source.ready()}

    clock.advance(1)
    [row] = source.silent()
    assert (row["task"], row["holder"], row["run"]) == ("kept", "worker-b", "second-1")
    assert row["since"] == deadline.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert source.holder("kept") == "worker-b"
    assert "kept" not in {task.id for task in source.ready()}
    with pytest.raises(Refused) as denied:
        source.claim("kept", "worker-c", branch="retry", lease_seconds=60)
    assert denied.value.reason == "held-by"
    assert denied.value.detail["holder"] == "worker-b"
    assert source.holder("kept") == "worker-b"
    assert source.silent() == [row]

    with pytest.raises(Refused) as stale:
        source.break_glass("kept", run="second-0", by="operator", why="worker offline")
    assert stale.value.reason == "stop-not-verified"
    assert source.holder("kept") == "worker-b"
    assert source.silent() == [row]

    source.break_glass("kept", run="second-1", by="operator", why="worker offline")
    assert source.holder("kept") is None
    assert source.silent() == []
    assert "kept" in {task.id for task in source.ready()}
    source.claim("kept", "worker-c", branch="retry", lease_seconds=60)
    assert source.holder("kept") == "worker-c"
