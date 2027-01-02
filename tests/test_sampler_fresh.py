"""A sample ends early only on what its latest look read on the current panes.

Expected values come from the behavioral contract of this change (revision 3c2666adcaa9), cited
as D1-D5 and C1-C6. Every end is 30 minutes after the moment the contract starts the timer, so a
changed minute is that arithmetic and nothing else. The real ``Screens`` reads a stand-in
``tmux`` program found on PATH (tests/fake_tmux.py); times are passed in, five minutes apart.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from harness.seat_attention import dialog_rows
from sampler.screens import Screens
from tests.fake_tmux import SOCKET, FakeTmux
from tests.test_lane_dialog_hold import cursor_dialog
from tests.test_open_question import (
    KIND,
    LIMIT_ABOVE,
    OUTPUT,
    PROMPT_BELOW,
    block,
    codex,
    moving,
    quiet,
)
from tests.test_sampler_weekly import TRUST

QUESTION = "a question of its own"
LIMIT = "the validator waited at its plan's usage limit"
# The limit's screen without the question's rows: it took the question's place.
LIMIT_ONLY = codex(output=(*OUTPUT, "■ You've hit your usage limit · resets 3pm"), working=None)


class Sample:
    """A sample looked at every five minutes, through the stand-in tmux."""

    def __init__(self, root: Path, tmux: FakeTmux) -> None:
        root.mkdir()
        (root / "harness.json").write_text(json.dumps({"tmux_socket": SOCKET}))
        self.tmux = tmux
        self.screens = Screens(root, root / "screens")

    def look(self, minute: int, **windows: str) -> bool:
        """Show these screens, take one look, and say whether the sample then stands still."""
        for window, text in windows.items():
            self.tmux.show(window, text)
        self.tmux.write()
        asked = len(self.tmux.calls("list-panes", "list-windows"))
        self.screens.look(minute * 60)
        assert len(self.tmux.calls("list-panes", "list-windows")) > asked, "no look was taken"
        return self.screens.still(minute * 60)


@pytest.fixture
def sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Sample]:
    tmux = FakeTmux(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmux.folder}:/usr/bin:/bin")
    yield Sample(tmp_path / "run", tmux)
    assert tmux.calls("unexpected") == [], "the stand-in was asked what it can not answer"
    assert tmux.calls("typed") == [], "C6: nothing types into a pane"


def working(minute: int) -> str:
    return f"Working ({minute}m)\n"


def ends(sample: Sample, last: int, show: Callable[[int], dict[str, str]],
         change: Callable[[int], None] = lambda minute: None) -> list[int]:
    """The minutes, up to ``last``, at which the sample stood still. ``change`` comes first."""
    found = []
    for minute in range(0, last + 1, 5):
        screens = show(minute)
        change(minute)
        if sample.look(minute, **screens):
            found.append(minute)
    return found


# -- a replaced pane ---------------------------------------------------------------------------

def widen(tmux: FakeTmux, window: str) -> None:
    tmux.windows[window].width = 120


CHANGES: dict[str, Callable[[FakeTmux, str], None]] = {
    "unchanged": lambda tmux, window: None,
    "wider": widen,
    "another-pane": FakeTmux.replace_pane,
    "process-restarted-in-place": FakeTmux.restart_process,
}


@pytest.mark.parametrize(("change", "end"), [
    ("unchanged", 30), ("wider", 30), ("another-pane", 50), ("process-restarted-in-place", 50),
])
def test_a_question_is_timed_on_the_pane_that_shows_it_now(
    sample: Sample, change: str, end: int,
) -> None:
    """D1, D5, C3. At minute 20 the pane changes and the same question still shows, while the
    clock, the output and the footer move at every look.

    Falsifier: the new pane inherits the old pane's 20 minutes; or a resize or a moving screen
    starts them again and a stuck sample runs for hours."""
    def at_20(minute: int) -> None:
        if minute == 20:
            CHANGES[change](sample.tmux, "validator")

    assert ends(sample, end, lambda minute: {"validator": moving(minute)}, at_20) == [end]
    assert f"the validator waited at {QUESTION}" in sample.screens.waiting()


OTHER_ENDS: dict[str, tuple[str, Callable[[int], dict[str, str]]]] = {
    "validators-prompt": ("validator", lambda n: {"validator": TRUST, "coder": working(n)}),
    "validators-limit": ("validator", lambda n: {"validator": LIMIT_ONLY, "coder": working(n)}),
    "orchestrators-question-before-an-author": (
        "orchestrator", lambda n: {"orchestrator": moving(n), "validator": quiet(n)}),
    "nothing-moves": (
        "validator", lambda n: {"validator": "Welcome\n", "orchestrator": working(n)}),
}


@pytest.mark.parametrize(("change", "end"), [("unchanged", 30), ("another-pane", 50)])
@pytest.mark.parametrize("name", OTHER_ENDS)
def test_every_other_early_end_is_timed_on_the_current_pane_too(
    sample: Sample, name: str, change: str, end: int,
) -> None:
    """C1, C3. Falsifier: only questions notice the new pane, so a prompt, a limit or a still
    screen of the closed pane ends the sample; or one of today's ends is lost."""
    window, show = OTHER_ENDS[name]

    def at_20(minute: int) -> None:
        if minute == 20:
            CHANGES[change](sample.tmux, window)

    assert ends(sample, end, show, at_20) == [end]


# -- a window that is missing or can not be read -------------------------------------------------

class Outage:
    """One way for a window not to be read, which a test turns on and off."""

    def __init__(self, sample: Sample, kind: str, window: str) -> None:
        self.tmux, self.kind, self.window = sample.tmux, kind, window

    def start(self) -> None:
        if self.kind == "missing":
            self.pane = self.tmux.drop(self.window)
        elif self.kind == "unreadable":
            self.tmux.windows[self.window].unreadable = True
        else:
            self.tmux.listing_fails = True

    def stop(self) -> None:
        if self.kind == "missing":
            self.tmux.windows[self.window] = self.pane  # the same pane and process as before
        elif self.kind == "unreadable":
            self.tmux.windows[self.window].unreadable = False
        else:
            self.tmux.listing_fails = False


OUTAGES = ["missing", "unreadable", "listing-fails"]
VALIDATORS: dict[str, Callable[[int], dict[str, str]]] = {
    "question": lambda n: {"validator": moving(n), "coder": working(n)},
    "standing-still": lambda n: {"validator": "Welcome\n", "coder": "Done\n"},
}


@pytest.mark.parametrize("kind", OUTAGES)
@pytest.mark.parametrize("before", VALIDATORS)
def test_a_validator_that_is_not_read_never_ends_the_sample(
    sample: Sample, before: str, kind: str,
) -> None:
    """D2, C1. The Validator is read until minute 10 and not after it.

    Falsifier: what it showed last goes on counting, so the sample ends at minute 30 at a
    question that nobody can see, or because the windows left did not move."""
    show, outage = VALIDATORS[before], Outage(sample, kind, "validator")
    assert ends(sample, 10, show) == []
    assert (QUESTION in sample.screens.waiting()) is (before == "question")
    outage.start()
    for minute in range(15, 61, 5):
        others = {"coder": show(minute)["coder"]}
        assert not sample.look(minute, **others), minute
        assert sample.screens.waiting() == "", minute


@pytest.mark.parametrize("kind", OUTAGES)
@pytest.mark.parametrize("before", VALIDATORS)
def test_a_window_read_again_starts_its_30_minutes_at_that_read(
    sample: Sample, before: str, kind: str,
) -> None:
    """D2, and the contract's rule for reading again. Unread at minute 20 only; the same pane
    with the same words is back at minute 25, so the end is 25 + 30.

    Falsifier: the time before the gap, or the gap itself, is counted."""
    show, outage = VALIDATORS[before], Outage(sample, kind, "validator")
    assert ends(sample, 15, show) == []
    outage.start()
    assert not sample.look(20)
    outage.stop()
    found = [minute for minute in range(25, 56, 5) if sample.look(minute, **show(minute))]
    assert found == [55]


@pytest.mark.parametrize("kind", ["missing", "unreadable"])
def test_the_verdict_names_only_a_question_seen_at_the_latest_look(
    sample: Sample, kind: str,
) -> None:
    """D2, C1. Both coordinators show a question; at minute 30 only the Validator is read.

    Falsifier: the sample ends at the Validator's question and the words blame the
    Orchestrator's as well."""
    both = ends(sample, 25, lambda n: {"validator": moving(n), "orchestrator": moving(n)})
    assert both == []
    assert f"the orchestrator waited at {QUESTION}" in sample.screens.waiting()
    Outage(sample, kind, "orchestrator").start()
    assert sample.look(30)
    assert f"the validator waited at {QUESTION}" in sample.screens.waiting()
    assert "orchestrator" not in sample.screens.waiting()


# -- standing still beside a window that is not read ---------------------------------------------

@pytest.mark.parametrize(("kind", "ended"), [
    ("unreadable", False), ("listing-fails", False), ("missing", True),
])
def test_a_waiting_validator_ends_the_sample_only_when_its_coder_has_closed(
    sample: Sample, kind: str, ended: bool,
) -> None:
    """C1, C3. The Validator has stood still since minute 0 while the Coder moved at every look
    until minute 35. An author that finished closes its window; one failed read is not that.

    Falsifier: one failed read of the Coder's pane is taken for a closed window and ends a
    healthy sample; or a closed Coder is waited for."""
    assert ends(sample, 35, lambda n: {"validator": "Waiting\n", "coder": working(n)}) == []
    Outage(sample, kind, "coder").start()
    assert sample.look(40) is ended


def test_a_coder_that_stays_unread_is_never_taken_to_stand_still(sample: Sample) -> None:
    """C1. Falsifier: the unread Coder counts as unmoved since its last read, so the sample ends
    once the outage has lasted 30 minutes."""
    assert ends(sample, 10, lambda n: {"validator": "Waiting\n", "coder": working(n)}) == []
    Outage(sample, "unreadable", "coder").start()
    assert [n for n in range(15, 61, 5) if sample.look(n, validator="Waiting\n")] == []


@pytest.mark.parametrize(("unread", "validator"), [
    ("coder", moving), ("orchestrator", lambda n: "Waiting\n"),
], ids=["question-beside-an-unread-coder", "nothing-moves-beside-an-unread-orchestrator"])
def test_an_unread_window_does_not_hide_an_end_that_rests_on_others(
    sample: Sample, unread: str, validator: Callable[[int], str],
) -> None:
    """C3, and the contract's two limits on the rule above. Falsifier: any unread window stops
    every early end, so a stuck sample runs for hours."""
    def at_10(minute: int) -> None:
        if minute == 10:
            Outage(sample, "unreadable", unread).start()

    assert ends(sample, 30, lambda n: {"validator": validator(n), unread: working(n)},
                at_10) == [30]


# -- a usage limit and another prompt over a question ---------------------------------------------

LIMITS = pytest.mark.parametrize("limit", [LIMIT_ABOVE, LIMIT_ONLY], ids=["joined", "replaced"])


@LIMITS
def test_a_limit_over_a_question_ends_the_sample_after_its_own_30_minutes(
    sample: Sample, limit: str,
) -> None:
    """D3, C2. A question from minute 0, a limit from minute 20, a Coder that moves.

    Falsifier: the question's timer runs on under the limit and ends the sample at minute 30,
    or the words blame a question."""
    for minute in range(0, 51, 5):
        still = sample.look(minute, validator=moving(minute) if minute < 20 else limit,
                            coder=working(minute))
        assert still is (minute == 50), minute
        words = sample.screens.waiting()
        assert (LIMIT in words, QUESTION in words) == (minute >= 20, minute < 20), (minute, words)


@LIMITS
def test_a_question_left_after_a_limit_gets_its_own_30_minutes(
    sample: Sample, limit: str,
) -> None:
    """C2. The limit shows at minute 20 and is gone at minute 25: the end is 25 + 30.

    Falsifier: the question's first 20 minutes, or the limit's five, are counted."""
    assert ends(sample, 55, lambda n: {
        "validator": limit if n == 20 else moving(n), "coder": working(n)}) == [55]
    words = sample.screens.waiting()
    assert f"the validator waited at {QUESTION}" in words and LIMIT not in words


# A permission prompt's words in the output, above a question that stands over a live input box.
PROMPT_ABOVE = codex(block(), working=None,
                     output=(*OUTPUT, *cursor_dialog("sha256sum sample.txt").splitlines()))


@pytest.mark.parametrize(("screen", "asks", "end"), [
    (PROMPT_ABOVE, True, 30), (PROMPT_BELOW, False, 50),
], ids=["both-recognised", "prompt-in-the-input-boxs-place"])
def test_another_prompt_restarts_a_questions_timer_only_when_it_hides_the_question(
    sample: Sample, screen: str, asks: bool, end: int,
) -> None:
    """The contract as amended in revision d66d02a53517; today's behaviour, before and after.
    The prompt shows at minute 15 only. Beside it the question keeps its timer; hidden by it, the
    question is seen again at minute 20, so the end is 20 + 30.

    Falsifier: a prompt resets a question that still shows, or a hidden question is timed."""
    shown = dialog_rows(screen)
    assert ("permission_prompt" in shown, KIND in shown) == (True, asks), "the fixture's screen"
    assert ends(sample, end, lambda n: {
        "validator": screen if n == 15 else moving(n), "coder": working(n)}) == [end]
