"""U-chiron-2376-1 regression. Only integer assessments can cover a handoff."""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import pytest

from harness.orchestrator_channel import (
    OrchestratorChannelError,
    append_activity,
    assessed_through,
    progress_review_due_now,
    record_assessment,
    require_through,
)
from tests.test_orchestrator_channel import progress_assessment, progress_root


def emit(root: Path, kind: str, expected: int) -> None:
    source = "dispatcher" if kind == "cadence" else "validator"
    cursor = append_activity(root, kind=kind, source=source, detail="sample", snapshot="")
    assert cursor == expected


def replace_cursor(root: Path, cursor: object) -> None:
    """Keep the report authentic to its contents so a bad digest cannot explain refusal."""
    journal = root / "orchestrator" / "reports.jsonl"
    report = json.loads(journal.read_text(encoding="utf-8"))
    body = report["assessment"]
    body["through_cursor"] = cursor
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    report["assessment_digest"] = "sha256:" + hashlib.sha256(canonical).hexdigest()
    journal.write_text(json.dumps(report) + "\n", encoding="utf-8")


@pytest.mark.parametrize("handoff", ["pre_dispatch", "pre_verdict"])
@pytest.mark.parametrize("cursor", [True, False, "1", "unknown", 1.0, 1.5, None, 0, -1])
def test_malformed_cursor_cannot_clear_handoff(
    tmp_path: Path, handoff: str, cursor: object
) -> None:
    """Coercing true to one would hide the only outstanding boundary."""
    root = progress_root(tmp_path, every=2)
    emit(root, handoff, 1)
    record_assessment(root, progress_assessment(1))
    replace_cursor(root, cursor)
    emit(root, "pane_delta", 2)

    covered = assessed_through(root)
    assert covered < 1
    if isinstance(cursor, bool):
        assert covered == 0
    with pytest.raises(OrchestratorChannelError):
        require_through(root, 1)
    assert progress_review_due_now(root, 2) is True


@pytest.mark.parametrize("handoff", ["pre_dispatch", "pre_verdict"])
def test_future_cursor_cannot_clear_handoff(tmp_path: Path, handoff: str) -> None:
    """A stored integer beyond the journal must not count as review coverage."""
    root = progress_root(tmp_path, every=2)
    emit(root, handoff, 1)
    record_assessment(root, progress_assessment(1))
    emit(root, "pane_delta", 2)
    replace_cursor(root, 3)

    with pytest.raises(OrchestratorChannelError):
        require_through(root, 1)
    assert progress_review_due_now(root, 2) is True


@pytest.mark.parametrize("handoff", ["pre_dispatch", "pre_verdict"])
def test_integer_one_clears_only_the_first_handoff(tmp_path: Path, handoff: str) -> None:
    """Rejecting integer one along with true would leave a spurious notice."""
    root = progress_root(tmp_path, every=2)
    emit(root, handoff, 1)
    record_assessment(root, progress_assessment(1))
    emit(root, "pane_delta", 2)
    assert assessed_through(root) == 1
    assert require_through(root, 1) == 1
    assert progress_review_due_now(root, 2) is False
    emit(root, handoff, 3)
    assert progress_review_due_now(root, 3) is True


@pytest.mark.parametrize("every", [2, 3])
def test_cadence_alone_triggers_review_at_threshold(tmp_path: Path, every: int) -> None:
    """No handoff can mask a missed or premature cadence review."""
    root = progress_root(tmp_path, every=every)
    for cursor in range(1, every + 1):
        emit(root, "cadence", cursor)
        assert progress_review_due_now(root, cursor) is (cursor == every)


@pytest.mark.parametrize("cursor", [True, 1.0, "1", "unknown", 3])
def test_malformed_review_cannot_reset_cadence(tmp_path: Path, cursor: object) -> None:
    """#386. Crediting even one tick would postpone the notice past tick two."""
    root = progress_root(tmp_path, every=2)
    emit(root, "cadence", 1)
    record_assessment(root, progress_assessment(1))
    replace_cursor(root, cursor)

    assert progress_review_due_now(root, 1) is False
    emit(root, "cadence", 2)
    assert progress_review_due_now(root, 2) is True
    with pytest.raises(OrchestratorChannelError):
        require_through(root, 1)

    # Restoring just the cursor gives credit for the first tick again.
    replace_cursor(root, 1)
    assert require_through(root, 1) == 1
    assert progress_review_due_now(root, 2) is False


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("mode", ["staged", "batch"])
def test_review_order(tmp_path: Path, seed: int, mode: str) -> None:
    """A review resets cadence debt, but cannot cover a later handoff in either order."""
    rng = random.Random(seed)
    root = progress_root(tmp_path, every=2)
    through = 0
    pending: list[str] = []
    for handoff in rng.sample(["pre_dispatch", "pre_verdict"], 2):
        events = [handoff, "cadence", "cadence", "pane_delta"]
        rng.shuffle(events)
        for kind in events:
            through += 1
            emit(root, kind, through)
            pending.append(kind)
            if mode == "staged":
                due = handoff in pending or pending.count("cadence") >= 2
                assert progress_review_due_now(root, through) is due, pending

        assert progress_review_due_now(root, through) is True
        record_assessment(root, progress_assessment(through))
        assert assessed_through(root) == through
        assert require_through(root, through) == through
        through += 1
        emit(root, "cadence", through)
        pending = ["cadence"]
        assert progress_review_due_now(root, through) is False
