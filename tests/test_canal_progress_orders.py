"""Padding and interrupted writes must not change which turns the keeper sees."""

import errno
import random

import pytest

from harness.keeper_driver import FactoryDriver

BOUNDARY = 4_194_304
STOP = b'{"event":"Stop"}'
NOTICE = b'{"event":"Notification","detail":{"event":"Stop"}}'
JOURNAL = "validator-native-events.jsonl"


def check_history(home, steps):
    """Map opaque progress to distinct short-row controls for the scripted counts."""
    driver = FactoryDriver(home)
    control = home / "runs" / "control" / JOURNAL
    journal = home / "runs" / "sample" / JOURNAL
    control.parent.mkdir(parents=True)
    journal.parent.mkdir(parents=True)
    counts = {}
    for count in range(max(turns for _, turns in steps) + 1):
        control.write_bytes((STOP + b"\n") * count)
        fingerprint = driver.observe("control").progress
        assert fingerprint not in counts, f"progress lost turn {count}"
        counts[fingerprint] = count

    observed = []
    for chunk, _ in steps:
        with journal.open("ab") as stream:
            stream.write(chunk)
        original = journal.read_bytes()
        for _ in range(2):
            seen = driver.observe("sample")
            assert journal.read_bytes() == original, "observation changed journal bytes"
            observed.append((counts.get(seen.progress), seen.explained))
    assert observed == [(n, n > 0) for _, n in steps for _ in range(2)]


@pytest.mark.parametrize("size", [BOUNDARY - 1, BOUNDARY, BOUNDARY + 1])
def test_padded_stop_and_next_turn(tmp_path, size):
    """A delimiter just outside a read must not hide either turn."""
    check_history(tmp_path, [
        (STOP.ljust(size) + b"\n", 1),
        (STOP + b"\n", 2),
    ])


def test_paused_notification_resumes_before_next_stop(tmp_path):
    """A nested Stop is noise even when the notification spans multiple reads."""
    check_history(tmp_path, [
        (b" " * BOUNDARY + NOTICE[:-2], 0),
        (NOTICE[-2:] + b" " * BOUNDARY + b"\n", 0),
        (STOP + b"\n", 1),
    ])


def test_interrupted_stop_needs_line_feed(tmp_path):
    """Retain earlier progress and defer even valid JSON until its LF arrives."""
    check_history(tmp_path, [
        (STOP + b"\n" + STOP[:-1], 1),
        (STOP[-1:] + b" " * BOUNDARY, 1),
        (b"\n", 2),
    ])


@pytest.mark.parametrize("seed", range(10))
def test_mixed_append_orders(tmp_path, seed):
    """Count by construction across shuffled rows and split writes."""
    rng = random.Random(seed)
    rows = [STOP, NOTICE, STOP, NOTICE]
    rng.shuffle(rows)
    steps = []
    turns = 0
    for index, row in enumerate(rows):
        if index == 1:
            row_bytes = row.rjust(BOUNDARY + rng.randrange(1, 1025))
        else:
            row_bytes = row.ljust(rng.randrange(64, 256))
        cut = rng.randrange(1, len(row_bytes) + 1)
        steps.append((row_bytes[:cut], turns))
        turns += int(row == STOP)
        steps.append((row_bytes[cut:] + b"\n", turns))
    steps.append((STOP + b"\n", turns + 1))
    check_history(tmp_path, steps)


def test_journal_link_cannot_supply_turns(tmp_path):
    """A linked journal must not import progress from outside the run."""
    driver = FactoryDriver(tmp_path)
    journal = tmp_path / "runs" / "sample" / JOURNAL
    journal.parent.mkdir(parents=True)
    target = tmp_path / "outside.jsonl"
    data = STOP + b"\n" + STOP.ljust(BOUNDARY) + b"\n"
    target.write_bytes(data)
    journal.symlink_to(target)
    with pytest.raises(OSError) as refusal:
        driver.observe("sample")
    assert refusal.value.errno == errno.ELOOP
    assert journal.is_symlink() and target.read_bytes() == data
