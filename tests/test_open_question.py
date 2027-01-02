"""A question an agent on Codex has open is noticed, told once, and never answered.

Expected values come from the behavioral contract of this change (revision 123db89a42c1), cited
as D1-D4 and C1-C8. Every screen is constructed from the layout that contract states; the words
around Codex's own fixed ones are made up. The product runs for real behind doubles of its tmux
seam, which only supply what a pane shows and record what was asked of it.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from harness import keeper_driver, persistent_lane, run_lifecycle
from harness.seat_attention import dialog_rows
from sampler.screens import Screens
from tests.test_lane_dialog_hold import (
    CURSOR_APPROVAL,
    PAST,
    SEATS,
    TARGET,
    TYPING,
    AgentPane,
    Lane,
    Tmux,
    _seat_messages,
    _told,
    cursor_dialog,
    payload,
)
from tests.test_persistent_lane import claude_terminal, eventually  # noqa: F401 (a fixture)

KIND = "open_question"
HEADING = "• Queued follow-up inputs"
ANSWER = "    ⇧← to answer"
EMPTY_INPUT = ("› Ask Codex to do anything",)
TYPED = ("› Please look at the", "  second sample as well and", "  then tell me")
LINTER = "  ↳ Please also run the linter"
SUMMARY = "  ↳ Then write the summary"
LONG = ("  ↳ Please also run the linter over", "    every sample, and say for each one",
        "    what it found and what you changed", "    before you go on to the summary")
WORKING = "◦ Working (4m 39s • esc to interrupt)"
OUTPUT = ("• Ran the sample checks", "  └ 12 passed")
FOOTER = ("  fixture-model · sample-folder", "  ? for shortcuts")
# Words on the screens that are not Codex's own: no notice may repeat them (C6).
SCREEN_TEXT = ("sample checks", "12 passed", "linter", "second sample", "fixture-model",
               "sample-folder", "4m 39s")


def box(width: int = 80, typed: tuple[str, ...] = EMPTY_INPUT,
        footer: tuple[str, ...] = FOOTER) -> tuple[str, ...]:
    """The agent's live input box: what the bottom of the screen always is."""
    return ("─" * width, *typed, "─" * width, *footer)


def block(count: int = 1, after: str | None = None, queued: tuple[str, ...] = (),
          answer: str = ANSWER) -> tuple[str, ...]:
    """The rows that say a question is open; ``after`` is what follows the count."""
    asked = f"  ? {count} question{'' if count == 1 else 's'}"
    return (HEADING, *queued, asked + ("" if after is None else f" · {after}"), answer)


def codex(rows: tuple[str, ...] = (), *, output: tuple[str, ...] = OUTPUT,
          working: str | None = WORKING, width: int = 80, typed: tuple[str, ...] = EMPTY_INPUT,
          footer: tuple[str, ...] = FOOTER) -> str:
    """Codex's screen with ``rows`` directly above its input box."""
    status = () if working is None else (working,)
    return payload(*output, *status, "", *rows, *box(width, typed, footer))


def asking(count: int = 1, after: str | None = None, queued: tuple[str, ...] = (),
           answer: str = ANSWER, **screen: Any) -> str:
    return codex(block(count, after, queued, answer), **screen)


def moving(n: int, count: int = 1) -> str:
    """The same question at a later look: clock, output, its time and the rows below all moved."""
    return asking(count, f"{n}m {n + 3:02d}s" if n else "3s",
                  working=f"◦ Working ({n}m {n + 7}s • esc to interrupt)",
                  output=(*OUTPUT, f"• Read sample number {n}"),
                  footer=FOOTER if n % 2 else FOOTER[:1])


def quiet(n: int = 0) -> str:
    """The agent at work with no question open."""
    return codex(working=f"◦ Working ({n}m {n + 7}s • esc to interrupt)")


def reading(tmp_path: Path, text: str, width: int | None = 80) -> dict[str, Any] | None:
    return Lane(tmp_path, Tmux(text)).watch._dialog(text, width)


# -- reading a screen ------------------------------------------------------------------------

OPEN = {
    "80-columns": (80, asking()),
    "wide": (200, asking(width=200)),
    "narrow": (40, asking(width=40)),
    "seconds-after-the-count": (80, asking(after="3s")),
    "minutes-after-the-count": (80, asking(after="1m 04s")),
    "another-key": (80, asking(answer="    ⌥↑ to answer")),
    "two-questions": (80, asking(2)),
    "idle-agent": (80, asking(working=None)),
    "typed-one-row": (80, asking(typed=TYPED[:1])),
    "typed-three-rows": (80, asking(typed=TYPED)),
    "one-status-row-fewer": (80, asking(footer=FOOTER[:1])),
    "one-queued-message": (80, asking(queued=(LINTER,))),
    "two-queued-messages": (80, asking(queued=(LINTER, SUMMARY))),
    "wrapped-message": (80, asking(queued=LONG)),
    # From the heading to the last row: all 15 rows that are read.
    "fifteen-rows": (40, asking(2, "1m 04s", (*LONG, SUMMARY), width=40, typed=TYPED)),
}


@pytest.mark.parametrize("name", OPEN)
def test_an_open_question_is_recognised(tmp_path: Path, name: str) -> None:
    """D1. Falsifier: a layout the contract lists is missed, or read as another kind."""
    width, text = OPEN[name]
    assert list(dialog_rows(text)) == [KIND]
    found = reading(tmp_path, text, width)
    assert found is not None and found["kinds"] == [KIND]


NOT_OPEN = {
    # C2: Factory itself queues messages to Codex lanes.
    "one-queued-message": codex((HEADING, LINTER)),
    "two-queued-messages": codex((HEADING, LINTER, SUMMARY)),
    "wrapped-queued-message": codex((HEADING, *LONG)),
    "queued-message-with-the-words": codex((HEADING, "  ↳ ? 1 question")),
    # C1: the words anywhere but in the block directly above the live input box.
    "no-question": codex(),
    "prose": codex(output=("• Codex lists Queued follow-up inputs, then ? 1 question,",
                           "  and the hint ⇧← to answer under it.")),
    "diff": codex(output=("• Edited sample.txt (+3 -0)", *(f"    {n} +{row}" for n, row in
                                                         enumerate(block(), 1)))),
    "search-result": codex(output=("• Ran a search", *(f"    sample.txt:{n}:{row}" for n, row in
                                                     enumerate(block(), 1)))),
    "quoted-block": codex(output=("• Ran cat sample.txt", *block())),
    "quoted-screen-above-a-live-box": codex(
        output=("• Ran cat sample.txt", *block(), *box())),
    "scrolled-up": codex(output=(*OUTPUT, "", *block(), "", "• The answer was used",
                                 "• Read the next sample")),
    "scrolled-up-above-queued-messages": codex(
        (HEADING, LINTER), output=(*OUTPUT, "", *block(), "", "• The answer was used")),
    "typed-in-the-input": codex(typed=("› " + HEADING, "  ? 1 question", ANSWER)),
    "screen-left-behind-by-later-output": asking() + payload(
        *(f"finished step {word}" for word in ("one", "two", "three", "four", "five"))),
}


@pytest.mark.parametrize("name", NOT_OPEN)
def test_a_screen_without_an_open_question_shows_none(tmp_path: Path, name: str) -> None:
    """C1, C2. Falsifier: the words are matched wherever they stand, or the heading alone is
    enough, so ordinary text raises an alarm."""
    assert dialog_rows(NOT_OPEN[name]) == {}
    assert reading(tmp_path, NOT_OPEN[name]) is None


SAME = {
    "clock": asking(working="◦ Working (9m 02s • esc to interrupt)"),
    "clock-gone": asking(working=None),
    "output": asking(output=(*OUTPUT, "• Read another sample", "  └ 3 rows")),
    "seconds-shown": asking(after="3s"),
    "minutes-shown": asking(after="1m 04s"),
    "rows-below-the-input": asking(footer=("  fixture-model · 71% left",)),
    "typed-text": asking(typed=TYPED),
    "message-queued-beside-it": asking(queued=LONG),
}


@pytest.mark.parametrize("name", SAME)
def test_one_standing_question_stays_the_same_question(tmp_path: Path, name: str) -> None:
    """C3. Falsifier: a moving part of the screen enters the question's identity."""
    before, after = reading(tmp_path / "a", asking()), reading(tmp_path / "b", SAME[name])
    assert before is not None and after is not None
    assert after["digest"] == before["digest"]
    assert dialog_rows(SAME[name])[KIND] == dialog_rows(asking())[KIND]


def test_a_changed_count_is_another_question(tmp_path: Path) -> None:
    """Falsifier: the identity is the kind alone, so a further question is never told."""
    one, two = reading(tmp_path / "a", asking(1)), reading(tmp_path / "b", asking(2))
    assert one is not None and two is not None
    assert one["digest"] != two["digest"]
    assert dialog_rows(asking(1))[KIND] != dialog_rows(asking(2))[KIND]


# A prompt stands in the place of the input box; a limit's row stands in the output.
PROMPT_BELOW = payload(*OUTPUT, "", *block(), "") + cursor_dialog("sha256sum sample.txt")
LIMIT_ABOVE = asking(output=(*OUTPUT, "■ You've hit your usage limit · resets 3pm"), working=None)


@pytest.mark.parametrize(("screen", "kind"), [
    (PROMPT_BELOW, "permission_prompt"), (LIMIT_ABOVE, "usage_limit"),
], ids=["permission-prompt", "usage-limit"])
def test_another_dialog_keeps_its_effect_beside_a_question(
    tmp_path: Path, screen: str, kind: str,
) -> None:
    """C8. Falsifier: the question's rows hide the other dialog from the watchdog, or the
    question is named in its place or next to it."""
    found = reading(tmp_path, screen)
    assert found is not None and found["kinds"] == [kind]


# -- what a notice may say --------------------------------------------------------------------

CLAIMS_A_STOP = re.compile(
    r"(?:is|has|was) (?:stopped|blocked|halted|paused)|(?:does|do|doing) nothing|"
    r"(?:until|unless) (?:it is|it's|someone|somebody|a person|you)\b.{0,20}\banswer", re.I)


def says_only_what_shows(text: str) -> None:
    """C6. The agent may be working, and screen text can be private."""
    assert not CLAIMS_A_STOP.search(text), text
    for part in SCREEN_TEXT:
        assert part not in text, (part, text)


# -- the coordinators' panes ------------------------------------------------------------------

class Panes:
    """A run's tmux at the ``_tmux`` seam: each coordinator's window shows its screen. Asked for
    a format it fills in the names it knows, as tmux does; a screen of None cannot be read."""

    def __init__(self, session: str, **screens: str | None) -> None:
        self.session, self.screens = session, screens
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, _doc: object, *args: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        target = args[args.index("-t") + 1] if "-t" in args else ""
        window = next((n for n, name in enumerate(self.screens, 1)
                       if target.endswith((f":{name}", f":={name}", f"@{n}", f"%{n}"))), None)
        if args[0] in TYPING:
            return subprocess.CompletedProcess(args, 0, "", "")  # recorded; the test refuses it
        if args[0] in {"list-windows", "list-panes"}:
            form = args[args.index("-F") + 1]
            out = "".join(self._fill(form, n) + "\n" for n in range(1, len(self.screens) + 1))
            return subprocess.CompletedProcess(args, 0, out, "")
        assert window is not None, f"the fixture has no such window: {args}"
        if args[0] == "display-message":
            return subprocess.CompletedProcess(args, 0, self._fill(args[-1], window) + "\n", "")
        assert args[0] == "capture-pane", f"the fixture does not answer: {args}"
        text = list(self.screens.values())[window - 1]
        return subprocess.CompletedProcess(args, 0 if text is not None else 1, text or "", "")

    def _fill(self, form: str, window: int) -> str:
        known = {"session_id": "$1", "window_id": f"@{window}", "pane_id": f"%{window}",
                 "pane_pid": "12345", "pane_width": "80", "pane_height": "24", "pane_dead": "0",
                 "session_name": self.session, "window_name": list(self.screens)[window - 1]}
        return re.sub(r"#\{(\w+)\}", lambda found: known[found[1]], form)

    def typed(self) -> list[tuple[str, ...]]:
        return [call for call in self.calls if call[0] in TYPING]


@pytest.fixture
def run(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "run"
    root.mkdir()
    return root, {"run_id": "run", "tmux_socket": "fixture"}


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("asks", [True, False], ids=["question", "queued-message-only"])
def test_the_keeper_names_the_seat_that_has_a_question_open(
    run: tuple[Path, dict[str, str]], monkeypatch: pytest.MonkeyPatch, seat: str, asks: bool,
) -> None:
    """D2, C2, C7. Falsifier: the seat's question is silent, put on the other seat or taken for
    a usage limit; or an ordinary queued message is named as a question."""
    root, doc = run
    panes = Panes(root.name, **dict.fromkeys(SEATS, quiet()))
    panes.screens[seat] = asking() if asks else codex((HEADING, LINTER))
    monkeypatch.setattr(run_lifecycle, "_tmux", panes)
    told, limited = keeper_driver._seat_attention(root, doc)
    assert any(call[0] == "capture-pane" for call in panes.calls), "the seats were never read"
    assert limited is False and panes.typed() == []
    if not asks:
        assert told is None
        return
    assert told is not None and f"{seat.capitalize()} shows a dialog (open question)" in told
    other = next(name for name in SEATS if name != seat)
    assert f"{other.capitalize()} shows" not in told
    says_only_what_shows(told)


def test_the_keeper_counts_a_seat_as_limited_beside_a_question(
    run: tuple[Path, dict[str, str]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C8. Falsifier: the question is found first and the usage limit is no longer seen."""
    root, doc = run
    monkeypatch.setattr(run_lifecycle, "_tmux",
                        Panes(root.name, orchestrator=quiet(), validator=LIMIT_ABOVE))
    assert keeper_driver._seat_attention(root, doc)[1] is True


class Watch:
    """The Orchestrator's watch, one check per screen. ``told`` holds the inbox's texts."""

    def __init__(self, run: tuple[Path, dict[str, str]], monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.doc = run
        self.state: dict[str, Any] = {"exits": 0}
        self.panes = Panes(self.root.name, orchestrator=quiet())
        monkeypatch.setattr(run_lifecycle, "_tmux", self.panes)

    def see(self, *screens: str | None) -> list[str]:
        for screen in screens:
            self.panes.screens["orchestrator"] = screen
            run_lifecycle._orchestrator_watch(self.root, self.doc, self.state)
        path = self.root / "validator/inbox.jsonl"
        rows = path.read_text().splitlines() if path.exists() else []
        return [json.loads(row)["text"] for row in rows]


@pytest.fixture
def watch(run: tuple[Path, dict[str, str]], monkeypatch: pytest.MonkeyPatch) -> Watch:
    return Watch(run, monkeypatch)


def test_the_orchestrators_question_is_told_to_the_validator_once(watch: Watch) -> None:
    """D2, C3, C6, C7. Falsifier: told at the first sighting, never told because the screen
    moved between checks, told again as it goes on moving, or told without where to look."""
    assert watch.see(moving(0)) == []
    [told] = watch.see(moving(1))
    assert told.startswith("FACTORY_SEAT_DIALOG_POSSIBLE ") and KIND in told
    assert re.search(r"\borchestrator\b.{0,20}\bwindow\b|\bwindow\b.{0,20}\borchestrator\b|"
                     r":orchestrator\b", told, re.I | re.S), told  # the window to look in
    says_only_what_shows(told)
    assert watch.see(*(moving(n) for n in range(2, 7))) == [told]
    assert watch.panes.typed() == []


@pytest.mark.parametrize("between", [[quiet()], []], ids=["closed-and-reopened", "count-changed"])
def test_the_orchestrators_next_question_is_told_as_well(
    watch: Watch, between: list[str],
) -> None:
    """C4. Falsifier: the seat was told once, so its second question is silent."""
    assert len(watch.see(moving(0), moving(1))) == 1
    count = 1 if between else 2
    assert len(watch.see(*between, moving(2, count), moving(3, count))) == 2


def test_a_failed_read_between_two_checks_keeps_the_question_untold(watch: Watch) -> None:
    """Falsifier: two sightings around a read that failed are taken for two in a row."""
    assert watch.see(moving(0), None, moving(1)) == []
    assert len(watch.see(moving(2))) == 1


def test_the_orchestrators_ordinary_queue_is_not_told(watch: Watch) -> None:
    """C2. Falsifier: a queued message reaches the Validator as a question."""
    assert watch.see(*[codex((HEADING, LINTER))] * 3) == []


# -- an author's lane -------------------------------------------------------------------------

def lane_at(tmp_path: Path, screen: str, **options: Any) -> Lane:
    return Lane(tmp_path, AgentPane(screen), agent="codex-interactive", **options)


def see(lane: Lane, start: int, *screens: str) -> None:
    """One check per screen, 30 s apart. Kept inside the stall window, where every row in a
    coordinator's inbox is a dialog notice."""
    for n, screen in enumerate(screens):
        lane.tmux.screen = screen
        assert lane.at(start + 30 * n) == "watching"


def test_a_lanes_question_is_told_once_to_both_coordinators(tmp_path: Path) -> None:
    """D3, C3, C6, C7. Falsifier: told at one sighting, to one coordinator only, again as the
    screen moves, or in words that say the agent stands still."""
    lane = lane_at(tmp_path, quiet())
    see(lane, 60, moving(0))
    assert _told(lane) == {seat: [] for seat in SEATS}
    see(lane, 90, *(moving(n) for n in range(1, 7)))
    for seat, rows in _told(lane).items():
        assert len(rows) == 1, (seat, rows)
        assert KIND in rows[0] and "tester" in rows[0]
        assert re.search(r"question\b.*\bopen|open\b.*\bquestion", rows[0].replace(KIND, ""),
                         re.I | re.S), rows[0]
        assert re.search(r"\bmay\b.*\bstill\b.*\bwork", rows[0], re.I | re.S), rows[0]
        says_only_what_shows(rows[0])
    assert lane.stops == [] and lane.tmux.typed() == []


@pytest.mark.parametrize("between", [[quiet()], []], ids=["closed-and-reopened", "count-changed"])
def test_a_lanes_next_question_is_told_as_well(tmp_path: Path, between: list[str]) -> None:
    """C4. Falsifier: the lane's second question is silent."""
    lane, count = lane_at(tmp_path, quiet()), 1 if between else 2
    see(lane, 60, moving(0), moving(1), *between, moving(2, count), moving(3, count))
    assert {seat: len(rows) for seat, rows in _told(lane).items()} == dict.fromkeys(SEATS, 2)


@pytest.mark.parametrize("name", ["one-queued-message", "quoted-screen-above-a-live-box"])
def test_a_lane_without_a_question_is_not_told(tmp_path: Path, name: str) -> None:
    """C1, C2. Falsifier: a message Factory queued, or a printed screen, is told as a question."""
    lane = lane_at(tmp_path, NOT_OPEN[name])
    see(lane, 60, *[NOT_OPEN[name]] * 3)
    assert _told(lane) == {seat: [] for seat in SEATS}


@pytest.mark.parametrize("failing", SEATS)
def test_a_coordinator_whose_write_failed_hears_of_the_question_at_the_next_check(
    tmp_path: Path, failing: str,
) -> None:
    """Falsifier: the question counts as told although one write failed, or the retry tells the
    other coordinator twice."""
    lane = lane_at(tmp_path, quiet())
    blocked = lane.root / failing / "inbox.jsonl"
    blocked.mkdir(parents=True)
    see(lane, 60, moving(0), moving(1))
    shutil.rmtree(blocked)
    other = next(seat for seat in SEATS if seat != failing)
    assert len(_seat_messages(lane, other)) == 1 and _seat_messages(lane, failing) == []
    see(lane, 120, moving(2), moving(3))
    assert {seat: len(rows) for seat, rows in _told(lane).items()} == dict.fromkeys(SEATS, 1)


@pytest.mark.parametrize("screen", [codex(), asking()], ids=["no-question", "question"])
def test_a_hung_lane_is_stopped_whether_or_not_a_question_shows(
    tmp_path: Path, screen: str,
) -> None:
    """C5. A frozen screen and a process that only redraws, past the stall window.

    Falsifier: the question holds the lane as a permission prompt does, so it is never stopped."""
    lane = lane_at(tmp_path, screen, table={4242: {"pid": 4242, "ppid": 1, "state": "S",
                                                   "started": "Fri Jan  1 09:59:57 2027"}})
    lane.tmux.pane_pid = "4242"
    for n, seconds in enumerate((PAST, PAST + 60, PAST + 120, PAST + 360)):
        lane.table[4242]["cpu"] = f"00:00:{n:02d}"
        lane.at(seconds)
    assert lane.stops == [TARGET] and lane.tmux.typed() == []


def test_a_capped_lane_is_stopped_with_a_question_open(tmp_path: Path) -> None:
    """C5. Falsifier: the cap waits for the question."""
    lane = lane_at(tmp_path, asking(), caps={"wall_cap_s": 600})
    assert lane.at(300) == "watching"
    assert lane.at(601) == "capped"
    assert lane.stops == [TARGET]


@pytest.mark.parametrize(("screen", "holds"), [
    (asking(), False), (CURSOR_APPROVAL, True), (PROMPT_BELOW, True),
], ids=["question", "permission-prompt", "permission-prompt-below-a-question"])
def test_only_a_held_dialog_holds_typed_messages(
    tmp_path: Path, screen: str, holds: bool,
) -> None:
    """C5, C8. The watchdog's real record, read by the real reader. Falsifier: the question is
    handed to message delivery as a dialog that takes the keys."""
    lane = lane_at(tmp_path, screen)
    see(lane, 60, screen, screen)
    path = lane.lanes / "tester-watch.json"  # stamped with real time; the reader gets the fixture's
    path.write_text(json.dumps({**json.loads(path.read_text()), "last_check": lane.now}))
    fresh, held = persistent_lane.watched_dialog(lane.lanes, "tester", lambda: lane.now)
    assert fresh is True
    assert (held is not None) is holds


def test_a_message_reaches_a_lane_with_a_question_open(
    tmp_path: Path, claude_terminal: Any,  # noqa: F811
) -> None:
    """C5. The record the watchdog writes for a question, under the real message transport.
    test_persistent_lane.py shows that the same transport waits at a permission prompt.

    Falsifier: the message stays queued for as long as the question is open."""
    seen = lane_at(tmp_path, asking())
    see(seen, 60, asking(), asking())
    record = json.loads((seen.lanes / "tester-watch.json").read_text())
    record["last_check"] = time.time()  # as fresh as delivery's own clock
    (claude_terminal.folder / "coder-watch.json").write_text(json.dumps(record))
    message = claude_terminal.plan("typed while a question is open")
    claude_terminal.send(message)
    eventually(lambda: claude_terminal.send(message)["state"] == "observed")


# -- the weekly sampler -----------------------------------------------------------------------

def minutes(start: int, stop: int) -> Iterator[int]:
    return iter(range(start, stop, 5))


def test_a_question_of_the_validators_ends_the_sample_after_30_minutes(tmp_path: Path) -> None:
    """D4, C3. Falsifier: the moving clock starts the 30 minutes again at every look."""
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in minutes(0, 31):
        screens.seen("validator", moving(minute), minute * 60)
        assert screens.still(minute * 60) is (minute == 30)
    assert "the validator waited at a question of its own" in screens.waiting()


def test_a_question_of_the_orchestrators_is_named(tmp_path: Path) -> None:
    """D4. Falsifier: only the validator's screen is read for it."""
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in minutes(0, 11):
        screens.seen("orchestrator", moving(minute), minute * 60)
        screens.seen("validator", quiet(minute), minute * 60)
    assert "the orchestrator waited at a question of its own" in screens.waiting()


@pytest.mark.parametrize("change", ["closed-and-reopened", "count-changed"])
def test_the_validators_next_question_gets_its_own_30_minutes(
    tmp_path: Path, change: str,
) -> None:
    """C4. A second question from minute 20. Falsifier: its time counts from the first one."""
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in minutes(0, 51):
        text = moving(minute)
        if change == "closed-and-reopened" and minute == 15:
            text = quiet(minute)
        elif change == "count-changed" and minute >= 20:
            text = moving(minute, count=2)
        screens.seen("validator", text, minute * 60)
        assert screens.still(minute * 60) is (minute == 50), minute


def test_a_working_validator_with_queued_messages_is_left_alone(tmp_path: Path) -> None:
    """C1, C2. Falsifier: a healthy run is ended for a queued message under a printed question."""
    screens = Screens(tmp_path, tmp_path / "screens")
    for minute in minutes(0, 61):
        screens.seen("validator", codex(
            (HEADING, LINTER), output=(*block(), f"• Read sample number {minute}"),
            working=f"◦ Working ({minute}m 07s • esc to interrupt)"), minute * 60)
        assert not screens.still(minute * 60)
    assert screens.waiting() == ""
