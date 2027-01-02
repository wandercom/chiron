"""The keeper tells a person again when a coordinator seat's number of open questions changes.

Expected values come from the behavioral contract of this change (revision 3c2666adcaa9), cited
as D4 and C4-C6. The whole path is real: ``_seat_attention`` reads the seats' screens and writes
the notice, and the real keeper decides whether to record it. Doubles: the seats' panes at the
``_tmux`` seam, and the run driver's other answers.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness import keeper_driver, run_lifecycle
from harness.keeper import Observation
from tests.keeper_support import ScriptedDriver, World
from tests.test_lane_dialog_hold import SEATS
from tests.test_open_question import Panes, moving, quiet, says_only_what_shows


class SeatDriver(ScriptedDriver):
    """The scripted driver, except that a run's question is the product's own reading."""

    def observe(self, name: str) -> Observation:
        root = self.home / "runs" / name
        script = self.runs[name]
        script.question, script.usage_limit = keeper_driver._seat_attention(
            root, {"run_id": name, "tmux_socket": "fixture"})
        return super().observe(name)


class Seats:
    """A working run whose seats show a number of open questions at each check."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.world = World(root)
        self.world.driver = SeatDriver(self.world.home)
        self.panes = Panes("alpha", **dict.fromkeys(SEATS, quiet()))
        monkeypatch.setattr(run_lifecycle, "_tmux", self.panes)
        self.world.add_task("t1", "alpha")
        self.keeper = self.world.keeper(slots=1)
        self.world.start_working(self.keeper, "alpha")
        self.checks = 0
        assert self.told() == []

    def told(self) -> list[str]:
        events = self.world.events("question")
        assert all((event["workstream"], event["detail"]["from"]) == ("alpha", "run")
                   for event in events), events
        return [event["detail"]["text"] for event in events]

    def check(self, **open_questions: int) -> list[str]:
        """One keeper check a minute later, with every screen moved on. Returns all texts told."""
        self.checks += 1
        for seat in SEATS:
            count = open_questions.get(seat, 0)
            self.panes.screens[seat] = (moving(self.checks, count) if count
                                        else quiet(self.checks))
        self.world.clock.advance(60)
        self.keeper.tick()
        assert self.panes.typed() == [], "C6: nothing types into a pane"
        return self.told()


@pytest.fixture
def seats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
          fixture_coordinator_env: dict[str, str]) -> Seats:
    return Seats(tmp_path, monkeypatch)


@pytest.mark.parametrize("seat", SEATS)
def test_each_change_of_a_seats_number_is_told_once(seats: Seats, seat: str) -> None:
    """D4, C4. One question, then two, then one again, each seen at two checks.

    Falsifier: the second question is silent because the notice reads the same, the way back to
    one is silent, or an unchanged number is told at every check."""
    counts = [len(seats.check(**{seat: number})) for number in (1, 1, 2, 2, 1, 1)]
    assert counts == [1, 1, 2, 2, 3, 3]


@pytest.mark.parametrize("seat", SEATS)
def test_the_notice_says_the_seat_the_kind_and_how_many(seats: Seats, seat: str) -> None:
    """D4, C5, C6. Falsifier: two questions read as one, the wording in use for one question
    changes, the other seat is blamed, or text from the screen is passed on."""
    seats.check(**{seat: 1})
    one, two = seats.check(**{seat: 2})
    assert f"{seat.capitalize()} shows a dialog (open question)" in one
    number = re.compile(r"\b(?:2|two)\b", re.I)
    assert number.search(two) and not number.search(one), (one, two)
    other = next(name for name in SEATS if name != seat)
    for text in (one, two):
        assert seat.capitalize() in text and f"{other.capitalize()} shows" not in text
        assert "question" in text and "sample number" not in text
        says_only_what_shows(text)


def test_the_numbers_are_told_for_each_seat_not_in_total(seats: Seats) -> None:
    """C4. Three are open before and after; which seat has two has changed.

    Falsifier: the seats' questions are added up, so the new one is silent."""
    validator, orchestrator = "validator", "orchestrator"
    assert len(seats.check(**{validator: 1, orchestrator: 2})) == 1
    assert len(seats.check(**{validator: 2, orchestrator: 1})) == 2


def test_questions_that_closed_are_told_again_when_they_come_back(seats: Seats) -> None:
    """The contract of the keeper's check: with none open there is no event, and the next is told.

    Falsifier: the last number told outlives its questions."""
    assert [len(seats.check(validator=number)) for number in (2, 0, 2)] == [1, 1, 2]
