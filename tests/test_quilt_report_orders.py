"""U-chiron-1223-1 regression. HARNESS.md 1809–1813 promises stable asks across reads."""

import json
import random
from datetime import UTC, datetime

import pytest

from harness.run_report import message

WHEN = datetime(2031, 4, 3, 9, tzinfo=UTC)
JOURNAL = "validator-native-events.jsonl"


def notification(session, mark):
    row = dict(
        session_id=session,
        ts=WHEN.isoformat(),
        event="Notification",
        notification_type="permission_prompt",
        message=f"Allow {mark}?",
    )
    return (json.dumps(row, ensure_ascii=False) + "\n").encode()


def read(runs):
    def snapshot():
        return {row["run"]: row["seats"] for row in message([str(runs)], lambda: WHEN)["runs"]}

    seats = snapshot()
    assert snapshot() == seats
    return seats


def questions(seats, reason, expected):
    (seat,) = seats
    assert (seat["seat"], seat["why"]) == ("validator", reason)
    sessions = seat["sessions"]
    assert len(sessions) == len(expected)
    ids = {}
    for session in sessions:
        (ask,) = session["asks"]
        assert ask["type"] == "permission_prompt"
        assert ask["id"]
        ids[session["session"]] = ask["id"]
    assert set(ids) == set(expected)
    assert len(set(ids.values())) == len(expected)
    return ids


@pytest.mark.parametrize("seed", range(10))
def test_handoffs_keep_questions_until_and_after_newline(tmp_path, seed):
    """A partial write must neither erase an earlier ask nor publish the next one early."""
    rng = random.Random(seed)
    staged, batch = tmp_path / "staged", tmp_path / "batch"
    items = ["apple", "pear", "lime"]
    rng.shuffle(items)
    for item in items:
        for root in (staged, batch):
            (root / item).mkdir(parents=True)
        (staged / item / JOURNAL).write_bytes(notification("first", "✓"))

    initial = read(staged)
    assert set(initial) == set(items)
    retained = {item: questions(initial[item], None, ["first"]) for item in items}
    for session, mark in [("second", "✂"), ("third", "🍐")]:
        row = notification(session, mark)
        start = row.index(mark.encode())
        rng.shuffle(items)
        for item in items:
            journal = staged / item / JOURNAL
            offset = 0
            # Include valid JSON awaiting only its newline.
            for end in [*range(start, start + len(mark.encode()) + 1), len(row) - 1, len(row)]:
                with journal.open("ab") as stream:
                    stream.write(row[offset:end])
                offset = end
                seats = read(staged)[item]
                old = retained[item]
                if end < len(row):
                    assert questions(seats, "unfinished", old) == old
                else:
                    new = questions(seats, None, [*old, session])
                    assert old.items() <= new.items()
                    retained[item] = new

    for item in reversed(items):
        (batch / item / JOURNAL).write_bytes(
            notification("first", "✓")
            + notification("second", "✂")
            + notification("third", "🍐")
        )
    assert read(batch) == read(staged)


@pytest.mark.parametrize(
    "bad", [b"{broken}\n", notification("bad", "✂").replace("✂".encode(), b"\xe2")]
)
def test_complete_damage_is_invalid_even_with_a_partial_tail(tmp_path, bad):
    """A bad complete row must not be excused as unfinished or hide valid neighbors."""
    run = tmp_path / "apple"
    run.mkdir()
    complete = notification("first", "✓") + bad + notification("second", "✂")
    for tail in (b"", notification("third", "🍐")[:-8]):
        (run / JOURNAL).write_bytes(complete + tail)
        questions(read(tmp_path)["apple"], "invalid", ["first", "second"])
