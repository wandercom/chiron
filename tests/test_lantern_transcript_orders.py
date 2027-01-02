"""Regression for U-chiron-2745-1. Each complete transcript row is due once, in order."""

import io
import json
import random
from contextlib import closing
from itertools import islice, pairwise
from pathlib import Path

import pytest

from harness.validator_mirror import Transcript, mirror, render


def finish(text: str) -> dict[str, object]:
    block = {"type": "tool_result", "content": text}
    return {"type": "user", "message": {"content": [block]}}


def line(row: dict[str, object]) -> bytes:
    return (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def append(path: Path, data: bytes) -> None:
    with path.open("ab") as stream:
        stream.write(data)


def test_closing_after_one_finish_preserves_the_failure_once(tmp_path: Path) -> None:
    """Closing must neither lose the second finish nor replay the first."""
    path = tmp_path / "session.jsonl"
    first = finish("fold tests-passed 2s")
    second = finish("glow tests-failed 5s")
    path.write_bytes(line(first) + line(second))

    transcript = Transcript(path)
    it = transcript.new_rows()
    head = next(it)
    it.close()
    tail = list(transcript.new_rows())

    assert head == first
    assert list(Transcript(path).new_rows()) == [first, second]
    assert tail == [second]
    assert list(transcript.new_rows()) == []


def test_staggered_append_shows_only_the_new_finish(tmp_path: Path) -> None:
    """A read to exhaustion must still pick up a later append exactly once."""
    path = tmp_path / "session.jsonl"
    path.write_bytes(line(finish("fold tests-passed 2s")))
    transcript = Transcript(path)
    assert [render(row) for row in transcript.new_rows()] == [["result: fold tests-passed 2s"]]
    assert list(transcript.new_rows()) == []

    append(path, line(finish("glow tests-failed 5s")))
    assert [render(row) for row in transcript.new_rows()] == [["result: glow tests-failed 5s"]]
    assert list(transcript.new_rows()) == []


def test_repeated_closes_preserve_identical_finishes(tmp_path: Path) -> None:
    """Two equal finishes are separate occurrences even with no intervening append."""
    path = tmp_path / "session.jsonl"
    repeated = finish("fold ✦ tests-passed 2s")
    rows = [repeated, repeated, finish("glow tests-failed 5s")]
    path.write_bytes(b"".join(map(line, rows)))
    transcript = Transcript(path)

    for expected in rows:
        with closing(transcript.new_rows()) as it:
            assert next(it, None) == expected
    assert list(transcript.new_rows()) == []


def display(transcript: Transcript, inbox: Path) -> list[str]:
    output = io.StringIO()
    mirror(
        transcript,
        inbox,
        stdin=io.StringIO(),
        stdout=output,
        poll_seconds=0,
        backlog_rows=4,
        passes=(),
    )
    return output.getvalue().splitlines()


def test_resumed_mirror_shows_unread_finishes_before_late_note(tmp_path: Path) -> None:
    """A new note must not hide or overtake either unread result on the console."""
    path = tmp_path / "session.jsonl"
    finishes = ["fold tests-passed 2s", "sift tests-passed 3s", "glow tests-failed 5s"]
    path.write_bytes(b"".join(line(finish(text)) for text in finishes))
    transcript = Transcript(path)
    with closing(transcript.new_rows()) as it:
        first = render(next(it))
    append(path, line({"type": "user", "message": {"content": "late note"}}))

    expected = [
        "result: fold tests-passed 2s",
        "result: sift tests-passed 3s",
        "result: glow tests-failed 5s",
        "founder: late note",
    ]
    assert display(Transcript(path), tmp_path / "fresh") == expected
    assert first == expected[:1]
    assert display(transcript, tmp_path / "resumed") == expected[1:]
    assert list(transcript.new_rows()) == []


def test_split_utf8_finish_waits_for_its_newline(tmp_path: Path) -> None:
    """Neither a split character nor a complete JSON value ends a transcript line."""
    path = tmp_path / "session.jsonl"
    first = finish("fold tests-passed 2s")
    second = finish("glow ☀ tests-failed 5s")
    data = line(second)
    split = data.index("☀".encode("utf-8")) + 1
    path.write_bytes(line(first) + data[:split])
    transcript = Transcript(path)
    assert list(transcript.new_rows()) == [first]
    assert list(transcript.new_rows()) == []

    append(path, data[split:-1])
    assert list(transcript.new_rows()) == []
    assert list(Transcript(path).new_rows()) == [first]

    append(path, b"\n")
    assert list(transcript.new_rows()) == [second]
    assert list(transcript.new_rows()) == []
    assert list(Transcript(path).new_rows()) == [first, second]


@pytest.mark.parametrize("seed", [*range(9), 159])
def test_interrupted_reads_match_complete_rows_at_each_step(tmp_path: Path, seed: int) -> None:
    """Catch premature, lost, repeated or reordered finishes across 50 append/read actions."""
    rng = random.Random(seed)
    actions = 50
    statuses = ("tests-passed", "tests-failed")
    rows = [finish(f"run-{i} ✦ {rng.choice(statuses)} {i + 1}s") for i in range(actions)]
    data = b"".join(map(line, rows))
    cuts = sorted(rng.sample(range(1, len(data)), actions - 1))
    path = tmp_path / "session.jsonl"
    path.touch()
    uninterrupted = Transcript(path)
    interrupted = Transcript(path)
    complete = consumed = 0
    expected, observed = [], []

    for start, end in pairwise([0, *cuts, len(data)]):
        chunk = data[start:end]
        append(path, chunk)
        # Each fixture has exactly one newline per stored row, even for multibyte text.
        previous = complete
        complete += chunk.count(b"\n")
        assert list(uninterrupted.new_rows()) == rows[previous:complete]

        limit = rng.choice((1, 2, None))
        due = rows[consumed:complete][:limit]
        expected.append(due)
        consumed += len(due)
        with closing(interrupted.new_rows()) as it:
            observed.append(list(islice(it, limit)))

    # Keep the individual read boundaries so a late delivery cannot mask an earlier loss.
    expected.append(rows[consumed:])
    observed.append(list(interrupted.new_rows()))
    assert list(interrupted.new_rows()) == []
    assert list(uninterrupted.new_rows()) == []
    assert list(Transcript(path).new_rows()) == rows
    assert observed == expected
