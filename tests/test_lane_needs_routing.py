"""A lane's request for something outside its project reaches both coordinators once, and the
Validator's recorded answer reaches the lane, whatever a lane writes or a screen repeats.

Fidelity: the real ``LaneWatch.check()`` poll over a synthetic run (the ``ScreenLane`` of
tests/test_lane_question_forwarding.py), the real launcher and message scripts over the
recording tmux, and the real needs journal. Nothing is patched.
"""

from __future__ import annotations

import fcntl
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_core.project_boundary import SCRATCH_DIR
from harness import lane_needs
from tests.test_harness_scripts import read_chain
from tests.test_lane_controls import Lanes
from tests.test_lane_message import lane_fixture, message
from tests.test_lane_question_forwarding import (
    SEATS,
    WORK,
    ScreenLane,
    _inbox,
    _screen_lane,
    _screen_turn_end,
)

NEED = "the staging database password, to run the migration test"


def _needs(root: Path) -> list[str]:
    return [row["text"] for row in lane_needs.pending(root)]


def _told(root: Path, text: str) -> list[int]:
    return [sum(text in row for row in _inbox(root, seat)) for seat in SEATS]


@pytest.mark.parametrize("agent", ["claude", "codex-interactive"])
def test_a_typed_need_is_told_once_and_tool_output_is_not_the_lane_asking(
        tmp_path: Path, agent: str) -> None:
    watched = ScreenLane(tmp_path, record={"phase": "started", "stop_reports": 0},
                         agent=agent, lane="tester")
    assert watched.at(60) == "watching"
    watched.tool_output("FACTORY_NEED: a fixture printed this\n")
    watched.stop_report(f"Carrying on.\nFACTORY_NEED: {NEED}\n")
    watched.report(phase="stop-reported", stop_reports=1)
    watched.at(120)
    assert _needs(watched.root) == [NEED]
    assert _told(watched.root, NEED) == [1, 1]
    assert watched.stops == []  # the run carries on


def test_a_need_only_on_the_screen_is_told_once_across_turns_and_a_resumed_lane(
        tmp_path: Path) -> None:
    watched = _screen_lane(tmp_path, thread=True)
    watched.screen = WORK + (
        f"● FACTORY_NEED: {NEED}\n"
        "● FACTORY_NEED: <what you need and why>\n")  # the refusal's own example, shown back
    _screen_turn_end(watched, 1, 120)
    _screen_turn_end(watched, 2, 180)
    watched.watch.arm(new_life=True)
    watched.report(phase="prompt-observed")
    watched.at(330)
    _screen_turn_end(watched, 3, 390)
    assert _needs(watched.root) == [NEED]
    assert _told(watched.root, NEED) == [1, 1]


@pytest.mark.parametrize("place", ["lanes", "agent-home", "clone"])
def test_a_refusal_the_hook_spooled_is_told_once_as_this_lanes(
        tmp_path: Path, place: str) -> None:
    watched = _screen_lane(tmp_path)
    folder = {"lanes": watched.lanes, "agent-home": watched.lanes / f"{watched.slot}-agent-home",
              "clone": watched.repo / ".git" / "factory-runtime" / watched.slot / "agent"}[place]
    folder.mkdir(parents=True, exist_ok=True)
    spool = folder / f"{watched.slot}-needs-spool.jsonl"
    row = {"id": "call-1", "lane": "coder", "tool": "Bash",
           "text": "Bash reaching /elsewhere/secret.txt", "refusal": "Not in this project."}
    lane_needs.spool(spool, row)
    watched.at(120)
    watched.at(180)
    assert [(need["lane"], need["text"]) for need in lane_needs.pending(watched.root)] == [
        ("tester", row["text"])]
    assert _told(watched.root, "/elsewhere/secret.txt") == [1, 1]
    lane_needs.spool(spool, {**row, "id": "call-2", "text": "Bash reaching /elsewhere/two"})
    watched.at(240)
    assert _told(watched.root, "/elsewhere/two") == [1, 1]
    assert watched.stops == []


def _spooled(watched: ScreenLane, place: str) -> None:
    lane_needs.spool(watched.lanes / f"{watched.slot}-needs-spool.jsonl", {
        "id": f"call-{place}", "lane": watched.slot, "tool": "Bash",
        "text": f"Bash reaching {place}", "refusal": "Not in this project."})


def test_a_refusal_and_the_lanes_ask_for_the_same_place_are_one_need(tmp_path: Path) -> None:
    watched = _screen_lane(tmp_path)
    reason = "the sample bookings in secret.txt, for the parser test"
    _spooled(watched, "/elsewhere/secret.txt")
    watched.screen = WORK + f"● FACTORY_NEED: {reason}\n"
    _screen_turn_end(watched, 1, 120)
    watched.at(180)
    [need] = lane_needs.pending(watched.root)
    assert need["text"] == "Bash reaching /elsewhere/secret.txt" and need["stage"] == "diagnosis"
    assert _told(watched.root, reason) == [1, 1]
    # A diagnosis made before the lane said why is made again.
    lane_needs.diagnose(watched.root, need_id=need["need_id"], finding="imagined", text="None.")
    watched.screen = WORK + "● FACTORY_NEED: a colleague's review of the parser\n"
    _screen_turn_end(watched, 2, 240)
    assert len(lane_needs.pending(watched.root)) == 2  # another ask is another need


def test_a_reason_given_after_the_diagnosis_asks_for_a_new_one(tmp_path: Path) -> None:
    root = tmp_path / "run"
    root.mkdir()
    need, _ = lane_needs.record_need(root, lane="coder", origin="refused",
                                     text="Bash reaching https://example.invalid/data")
    lane_needs.diagnose(root, need_id=need["need_id"], finding="imagined", text="None.")
    for _ in range(2):  # shown again on a later screen, it is the same ask
        again, new = lane_needs.record_need(root, lane="coder", origin="asked",
                                            text="the schema at example.invalid, to validate")
        assert again["need_id"] == need["need_id"] and not new
    [row] = lane_needs.pending(root)
    assert row["stage"] == "diagnosis"


def test_what_a_locked_inbox_held_up_is_told_at_the_next_check(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lane_needs, "WAIT_S", 0.1)
    watched = _screen_lane(tmp_path)
    watched.at(60)
    inbox = watched.root / "validator" / "inbox.jsonl"
    inbox.parent.mkdir(exist_ok=True)
    with open(inbox, "ab") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        _spooled(watched, "/elsewhere/secret.txt")
        watched.at(120)
        assert _told(watched.root, "/elsewhere/secret.txt") == [1, 0]
    watched.at(180)
    watched.at(240)
    assert _told(watched.root, "/elsewhere/secret.txt") == [1, 1]


def test_nothing_a_lane_was_refused_or_asked_is_lost_while_the_journal_is_held(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lane_needs, "WAIT_S", 0.1)
    watched = _screen_lane(tmp_path)
    watched.at(60)
    (watched.root / "needs").mkdir()
    with open(watched.root / "needs" / ".lock", "ab") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        _spooled(watched, "/elsewhere/secret.txt")
        watched.screen = WORK + f"● FACTORY_NEED: {NEED}\n"
        _screen_turn_end(watched, 1, 120)
        assert watched.stops == []  # the watch goes on
    watched.at(180)
    assert _needs(watched.root) == ["Bash reaching /elsewhere/secret.txt", NEED]
    assert _told(watched.root, NEED) == [1, 1]


def _answered(root: Path, answer: str) -> str:
    need, _ = lane_needs.record_need(root, lane="coder", text=NEED, origin="asked")
    lane_needs.diagnose(root, need_id=need["need_id"], finding="imagined",
                        text="The test needs none.")
    lane_needs.answer(root, need_id=need["need_id"], decision="declined", text=answer)
    return str(need["need_id"])


def test_the_lane_is_sent_the_answer_that_was_recorded_and_the_need_then_closes(
        tmp_path: Path) -> None:
    operator, root, env, _ = lane_fixture(tmp_path, "coder")
    need = _answered(root, "Use the fixture database in tests/fixtures.")
    other = tmp_path / "other.txt"
    other.write_text("Here is the password.\n", encoding="utf-8")
    swapped = message(operator, root, env, "validator", "coder", "need", "--need-id", need,
                      "--answer-file", str(other))
    assert swapped.returncode == 64, swapped.stdout + swapped.stderr
    assert [row["stage"] for row in lane_needs.pending(root)] == ["delivery"]

    sent = message(operator, root, env, "validator", "coder", "need", "--need-id", need)
    assert sent.returncode == 0, sent.stdout + sent.stderr
    [planned] = [row for row in read_chain(root / "dialogue" / "journal.jsonl")
                 if row["record_type"] == "message-planned"]
    assert "Use the fixture database in tests/fixtures." in planned["text"]
    assert lane_needs.pending(root) == []


def test_only_the_validators_recorded_answer_to_this_lane_is_sent(tmp_path: Path) -> None:
    operator, root, env, _ = lane_fixture(tmp_path, "tester")
    need = _answered(root, "Use the fixture database.")
    for sender, identifier in (("orchestrator", need), ("validator", need),
                               ("validator", "N-9999-00000000")):
        sent = message(operator, root, env, sender, "tester", "need", "--need-id", identifier)
        assert sent.returncode != 0, sent.stdout
    assert [row["stage"] for row in lane_needs.pending(root)] == ["delivery"]


def test_a_folder_the_operator_opened_for_reading_reaches_the_lane(tmp_path: Path) -> None:
    lanes = Lanes(tmp_path)
    opened = tmp_path / "design notes"
    opened.mkdir()
    launched = lanes.lane("coder", env={"FACTORY_READABLE_ROOTS": str(opened)})
    assert launched.returncode == 0, launched.stdout + launched.stderr
    row = read_chain(lanes.root / "tmux-lanes" / "coder-launch.jsonl")[-1]
    assert row["readable_roots"] == str(opened)
    [window] = lanes.windows("coder")
    assert f"FACTORY_READABLE_ROOTS={str(opened).replace(' ', chr(92) + ' ')}" in window


def test_a_lane_is_not_started_in_a_project_that_tracks_the_scratch_folder(
        tmp_path: Path) -> None:
    lanes = Lanes(tmp_path, inputs={f"{SCRATCH_DIR}/kept.txt": b"tracked\n"})
    refused: Any = lanes.lane("coder")
    assert refused.returncode == 70, refused.stdout + refused.stderr
    assert "already tracks" in refused.stderr
    assert lanes.windows("coder") == []


def test_scratch_output_never_reaches_a_commit(tmp_path: Path) -> None:
    lanes = Lanes(tmp_path)
    assert lanes.lane("coder").returncode == 0
    clone = lanes.clone("coder")
    (clone / SCRATCH_DIR).mkdir(exist_ok=True)
    (clone / SCRATCH_DIR / "build.log").write_text("noise\n")
    shown = subprocess.run(["git", "-C", str(clone), "status", "--porcelain"],
                           capture_output=True, text=True, check=True).stdout
    assert SCRATCH_DIR not in shown
