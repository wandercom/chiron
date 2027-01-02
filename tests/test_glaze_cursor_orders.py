"""U-chiron-1806-1. A valid highwater must never hide a mandatory review."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from harness.orchestrator_channel import (
    OrchestratorChannelError,
    activity_highwater,
    append_activity,
    progress_review_due_now,
)


def configure(root: Path) -> None:
    config = {
        "orchestrator_mode": "resident-monitoring",
        "status": "open",
        "progress_review": {"every_cadence_ticks": 2},
    }
    (root / "harness.json").write_text(json.dumps(config), encoding="utf-8")


def emit(root: Path, kind: str) -> None:
    source = "dispatcher" if kind == "cadence" else "validator"
    append_activity(root, kind=kind, source=source, detail="sample event", snapshot="")


def check_review(root: Path, count: int, due: bool) -> None:
    through = activity_highwater(root)
    assert type(through) is int and through == count
    assert progress_review_due_now(root, through) is due


@pytest.mark.parametrize("kind", ["pre_dispatch", "pre_verdict"])
@pytest.mark.parametrize("cursor", [1.0, True, 1.5, "1", None, 2.0])
@pytest.mark.parametrize("reader", ["highwater", "review"])
def test_non_integer_handoff_is_rejected(
    tmp_path: Path, kind: str, cursor: object, reader: str
) -> None:
    configure(tmp_path)
    through = 2 if cursor == 2.0 else 1
    if through == 2:
        emit(tmp_path, "cadence")
    emit(tmp_path, kind)
    check_review(tmp_path, through, True)

    # Keep the writer's empty snapshot and digest. Only the cursor changes.
    journal = tmp_path / "orchestrator" / "activity.jsonl"
    lines = journal.read_text(encoding="utf-8").splitlines()
    row = json.loads(lines[-1])
    row["cursor"] = cursor
    lines[-1] = json.dumps(row)
    journal.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # An error from highwater cannot stand in for a refusal by the review reader.
    with pytest.raises(OrchestratorChannelError):
        if reader == "highwater":
            activity_highwater(tmp_path)
        else:
            progress_review_due_now(tmp_path, through)


def test_unreviewed_cadence_stays_due_after_threshold(tmp_path: Path) -> None:
    configure(tmp_path)
    for count, due in enumerate((False, True, True), start=1):
        emit(tmp_path, "cadence")
        check_review(tmp_path, count, due)


@pytest.mark.parametrize("seed", range(10))
def test_review_follows_cursor_order(tmp_path: Path, seed: int) -> None:
    """Ten fresh five-action histories prevent an early review masking later errors."""
    rng = random.Random(seed)
    for trial in range(10):
        root = tmp_path / str(trial)
        root.mkdir()
        configure(root)
        handoff = rng.choice(("pre_dispatch", "pre_verdict"))
        actions = ["cadence", "cadence", "pane_delta", "observe", "simultaneous"]
        rng.shuffle(actions)
        history: list[str] = []
        for action in actions:
            if action == "simultaneous":
                # Both events arrive before observation. Exercise both serializations.
                batch = rng.sample([handoff, "cadence"], 2)
            elif action == "observe":
                batch = []
            else:
                batch = [action]
            for kind in batch:
                emit(root, kind)
                history.append(kind)

            # No assessments consume the obligation. Re-reading a prefix is harmless.
            due = handoff in history or history.count("cadence") >= 2
            check_review(root, len(history), due)
            check_review(root, len(history), due)
            if action == "simultaneous":
                prefix = history[:-1]
                expected = handoff in prefix or prefix.count("cadence") >= 2
                assert progress_review_due_now(root, len(prefix)) is expected
