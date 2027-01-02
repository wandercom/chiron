"""Hosted line placing. Oracle: task R1-R4. R1-R3 use tmux capture-pane; R4 checks bytes."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parents[1] / "harness"
if str(HARNESS) not in sys.path:
    sys.path.insert(0, str(HARNESS))
import protocol_host  # noqa: E402

FACTORY, SAY = "FACTORY_STATUS: WORKING pane-ok", "Factory note"
FINISHED, NEXT = "finished message ENDMARK", "next words"
NEED = "FACTORY_NEED: db access"
TITLE, CHARSET, UP3 = "\x1b]0;hosted-title\x07", "\x1b(B", "\x1b[3A"
PLAIN, STYLED = "plain agent text", "\x1b[31mstyled agent text\x1b[0m"
TMUX = shutil.which("tmux")
needs_tmux = pytest.mark.skipif(TMUX is None, reason="tmux is missing")
# R4 exact starting-code bytes when the agent never moved the cursor.
APART_BYTES = b"finished message ENDMARK\n\nnext words"
SAY_BYTES = b"plain agent text\n\nFactory note\n"
TITLE_APART = b"finished message ENDMARK\n\n\x1b]0;hosted-title\x07next words"
CHARSET_APART = b"finished message ENDMARK\n\n\x1b(Bnext words"
STYLE_APART = b"finished message ENDMARK\n\n\x1b[31mstyled agent text\x1b[0mnext words"
STYLE_APART_SPLIT = b"finished message ENDMARK\n\x1b[31m\nstyled agent text\x1b[0mnext words"
STYLE_SAY = b"\x1b[31mstyled agent text\x1b[0m\n\nFactory note\n"


def play(steps: list[tuple[str, str | None]]) -> bytes:
    host = object.__new__(protocol_host.Host)
    host.pane, written = bytearray(), bytearray()

    def drain() -> None:
        written.extend(host.pane)
        host.pane.clear()

    host.drain = drain  # type: ignore[method-assign]
    for op, text in steps:
        host.apart = True if op == "apart" else host.apart
        if op != "apart":
            getattr(host, op)(text)
        host.drain()
    return bytes(written)


def show_lines(lines: list[str]) -> list[tuple[str, str | None]]:
    return [("show", line if i == len(lines) - 1 else line + "\n")
            for i, line in enumerate(lines)]


def filled_lines() -> list[str]:
    return [*(f"pad{i}" for i in range(5)), FACTORY, "below-a", "below-b"]


@contextmanager
def tmux_window(*, height: int) -> Iterator[tuple[str, dict[str, str]]]:
    if TMUX is None:
        pytest.skip("tmux is missing")
    home = Path(tempfile.mkdtemp(prefix="hlp"))
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
           "TMUX_TMPDIR": str(home), "TERM": "screen", "LANG": "C"}
    sock = "hlp-" + hashlib.sha256(str(home).encode()).hexdigest()[:12]
    started = subprocess.run(
        [TMUX, "-L", sock, "-f", "/dev/null", "new-session", "-d",
         "-x", "40", "-y", str(height), "-s", "pane", "cat"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if started.returncode != 0:
        shutil.rmtree(home, ignore_errors=True)
        raise AssertionError(f"tmux new-session failed: {started.stderr}")
    try:
        yield sock, env
    finally:
        subprocess.run([TMUX, "-L", sock, "kill-server"], env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(home, ignore_errors=True)


def paint(sock: str, env: dict[str, str], data: bytes, marker: str) -> str:
    tty = subprocess.check_output(
        [TMUX, "-L", sock, "display", "-p", "-t", "pane", "#{pane_tty}"],
        env=env, text=True).strip()
    fd = os.open(tty, os.O_WRONLY)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    deadline, last = time.monotonic() + 2.0, ""
    while time.monotonic() < deadline:
        last = subprocess.check_output(
            [TMUX, "-L", sock, "capture-pane", "-p", "-S", "-", "-t", "pane"],
            env=env, text=True)
        if marker in last:
            return last
        time.sleep(0.01)
    raise AssertionError(f"tmux window never showed {marker!r}; last capture-pane:\n{last}")


def rows(capture: str) -> list[str]:
    lines = [line.rstrip() for line in capture.splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def assert_below(capture: str, new_line: str, kept: str) -> None:
    seen = rows(capture)
    assert kept in seen and new_line in seen, capture
    new_at, kept_at = seen.index(new_line), seen.index(kept)
    assert new_at == len(seen) - 1 and new_at > kept_at, capture
    assert new_at > 0 and seen[new_at - 1] == "", capture


def pane_after(steps: list[tuple[str, str | None]], marker: str, filled: bool) -> str:
    with tmux_window(height=8 if filled else 16) as (sock, env):
        return paint(sock, env, play(steps), marker)


# Falsifier: after a cursor move, say writes at the moved cursor, so three rows
# up puts Factory's line under the FACTORY_ line and a farther move covers it.
@needs_tmux
@pytest.mark.parametrize("filled", [False, True], ids=["unfilled", "filled"])
@pytest.mark.parametrize("move", [UP3, "\x1b[8A", "\x1b[2;1H"], ids=["up3", "up8", "home"])
def test_say_stands_below_everything_after_a_cursor_move(filled: bool, move: str) -> None:
    capture = pane_after([*show_lines(filled_lines()), ("show", move), ("say", SAY)], SAY, filled)
    assert_below(capture, SAY, FACTORY)
    seen = rows(capture)
    assert "below-a" in seen and "below-b" in seen, capture


# Falsifier: apart inserts a blank row then writes at the cursor, so
# `\x1b[2Anext words` overwrites the finished message. After a line end,
# `\x1b[1A` keeps column 0, so two spaces and the first words can cover a
# FACTORY_ line and still leave those words on the screen.
@needs_tmux
@pytest.mark.parametrize("filled", [False, True], ids=["unfilled", "filled"])
@pytest.mark.parametrize("kind", ["same-piece", "earlier-piece", "spaces-colour"],
                         ids=["same-piece", "earlier-piece", "spaces-colour"])
def test_apart_first_words_stand_below_everything_after_a_cursor_move(
        filled: bool, kind: str) -> None:
    if kind == "spaces-colour":
        prefix = [*(f"pad{i}" for i in range(6)), "first"] if filled else ["first"]
        steps = [("show", line + "\n") for line in prefix]
        steps += [("show", NEED + "\n"), ("apart", None),
                  ("show", "\x1b[1A  \x1b[1m" + NEXT)]
        capture = pane_after(steps, NEXT, filled)
        seen = rows(capture)
        assert NEED in seen, capture
        words = [i for i, line in enumerate(seen) if line.strip() == NEXT]
        assert words, capture
        new_at = words[-1]
        assert new_at == len(seen) - 1 and new_at > seen.index(NEED), capture
        assert new_at > 0 and seen[new_at - 1] == "", capture
        return
    steps = show_lines([*filled_lines()[:-1], FINISHED]) + [("apart", None)]
    if kind == "earlier-piece":
        steps += [("show", "\x1b[2A"), ("show", NEXT)]
    else:
        steps.append(("show", "\x1b[2A" + NEXT))
    capture = pane_after(steps, NEXT, filled)
    assert_below(capture, NEXT, FINISHED)
    seen = rows(capture)
    assert "below-a" in seen and FACTORY in seen, capture


# Falsifier: line ends are inserted into a split sequence, so a title split as
# ESC, `]0;ti`, `tle BEL` comes out with line ends inside it. A cursor sequence
# split with the next words in the last piece leaves those words on an earlier row.
SPLITS = [
    ((TITLE[:1], TITLE[1:] + NEXT), TITLE, False),
    ((TITLE[:8], TITLE[8:] + NEXT), TITLE, False),
    ((TITLE[:-1], TITLE[-1:] + NEXT), TITLE, False),
    (("\x1b", "]0;hosted-ti", "tle\x07" + NEXT), TITLE, False),
    *(( (UP3[:i], UP3[i:] + NEXT), UP3, True) for i in range(1, len(UP3))),
]


@needs_tmux
@pytest.mark.parametrize("filled", [False, True], ids=["unfilled", "filled"])
@pytest.mark.parametrize("pieces,whole,placed", SPLITS,
                         ids=["title-esc", "title-mid", "title-bel", "title-three",
                              "csi-esc", "csi-bracket", "csi-digit"])
def test_split_sequence_comes_out_in_one_piece(
        filled: bool, pieces: tuple[str, ...], whole: str, placed: bool) -> None:
    steps = show_lines([*filled_lines()[:-1], FINISHED]) + [("apart", None)]
    steps += [("show", piece) for piece in pieces]
    data = play(steps)
    assert whole.encode() in data, f"sequence broken across {pieces!r}: {data!r}"
    capture = pane_after(steps, NEXT, filled)
    if placed:
        assert_below(capture, NEXT, FINISHED)
    else:
        assert FINISHED in rows(capture) and NEXT in capture, capture


# Falsifier: say waits for the unfinished sequence, or drops its line, so the
# pane never shows Factory's line.
@needs_tmux
@pytest.mark.parametrize("filled", [False, True], ids=["unfilled", "filled"])
def test_say_still_shows_when_a_sequence_is_unfinished(filled: bool) -> None:
    steps = [*show_lines(filled_lines()), ("show", "\x1b]0;hosted-ti"), ("say", SAY)]
    assert SAY in rows(pane_after(steps, SAY, filled))


# Falsifier: show inserts rows, treats a style as a cursor move, or rewrites
# the agent's text when no cursor move arrived.
@pytest.mark.parametrize("text", [PLAIN, STYLED], ids=["plain", "styled"])
def test_show_without_a_cursor_move_writes_the_agent_text_unchanged(text: str) -> None:
    assert play([("show", text)]) == text.encode()


def test_style_split_between_pieces_writes_the_same_bytes_as_the_whole_style() -> None:
    whole = play([("show", STYLED)])
    split = play([("show", "\x1b[3"), ("show", "1mstyled agent text\x1b[0m")])
    assert split == whole == STYLED.encode()


def test_apart_without_a_cursor_move_writes_the_starting_bytes() -> None:
    assert play([("show", FINISHED + "\n"), ("apart", None), ("show", NEXT)]) == APART_BYTES


def test_say_without_a_cursor_move_writes_the_starting_bytes() -> None:
    assert play([("show", PLAIN + "\n"), ("say", SAY)]) == SAY_BYTES


# Falsifier: a style before a new message or before Factory's line is taken for
# a cursor move, so the bytes differ from the starting code.
@pytest.mark.parametrize("steps,expected", [
    ([("show", FINISHED + "\n"), ("apart", None), ("show", STYLED + NEXT)], STYLE_APART),
    ([("show", FINISHED + "\n"), ("apart", None), ("show", "\x1b[3"),
      ("show", "1mstyled agent text\x1b[0m" + NEXT)], STYLE_APART_SPLIT),
    ([("show", STYLED + "\n"), ("say", SAY)], STYLE_SAY),
    ([("show", "\x1b[3"), ("show", "1mstyled agent text\x1b[0m\n"), ("say", SAY)], STYLE_SAY),
], ids=["apart-whole", "apart-split", "say-whole", "say-split"])
def test_style_before_apart_or_say_writes_the_starting_bytes(
        steps: list[tuple[str, str | None]], expected: bytes) -> None:
    assert play(steps) == expected


# Falsifier: any sequence that is not a style is taken for a cursor move, so a
# title or ESC ( B before a new message's first words is rewritten or stuffed.
@pytest.mark.parametrize("lead,expected", [(TITLE, TITLE_APART), (CHARSET, CHARSET_APART)],
                         ids=["title", "charset"])
def test_title_and_charset_before_new_words_are_not_cursor_moves(
        lead: str, expected: bytes) -> None:
    data = play([("show", FINISHED + "\n"), ("apart", None), ("show", lead + NEXT)])
    assert lead.encode() in data and data == expected
