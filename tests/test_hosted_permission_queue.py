"""Every permission request a hosted agent makes gets its own answer.

Expected values come from rules R1-R11 of the agy-questions contract, revision 7, K1-K3 of the
hosted-keys contract, revision 4, M1-M3 of the hosted-ignored contract, revision 3, and K1-K9 of
the hosted-lines contract, revision 5, cited here as L1-L9; never from a run of the host.
T1-T8 are R1-R8 of "When a Muse turn ends, refuse the questions it left open" (chiron-498-muse).
The wire tests run the real wrapper and host in a pseudo-terminal, with the synthetic provider of
test_hosted_transport_contract.py; no model is called. The direct tests hand provider frames to
the host object as test_project_boundary.py does, so that arrival order is exact.
"""

from __future__ import annotations

import json
import os
import re
import select
import shlex
import subprocess
import sys
import termios
import threading
import time
import tty
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_hosted_transport_contract import FAKE, H, hosted, until  # noqa: F401
from tests.test_project_boundary import _host, world  # noqa: F401

CHOICES = ("yes", "no", "always")
LOCKED = 0.5  # R3: seconds for which a question that took another's place accepts no key
IGNORED = b"  ignored: press a or d alone, in lowercase"  # M1, word for word


def _settle() -> None:
    """Let R3's half second pass in real time. A longer wait never changes a result, so a slow
    machine cannot turn a test red here. A test that must act within a limit holds the clock."""

    time.sleep(LOCKED + 0.25)


def _permission(agent: str, name: str, *, session: str = "s-1", turn: str = "turn-1",
                tool: str = "bash", command: str | None = None,
                offered: tuple[str, ...] = CHOICES, step: int = 0,
                subagent: bool = False) -> dict[str, Any]:
    """One request, carrying `name` as its identity and in what a person is shown."""

    command = command or f"echo {name}"
    if agent == "agy":
        kinds = {"yes": "allow_once", "no": "reject_once", "always": "allow_always"}
        return {"jsonrpc": "2.0", "id": name, "method": "session/request_permission", "params": {
            "sessionId": session,
            "toolCall": {"toolCallId": f"call-{name}", "title": name, "kind": "execute",
                         "rawInput": {"command": command}},
            "options": [{"optionId": c, "name": c, "kind": kinds[c]} for c in offered]}}
    terms = {"yes": ("approved", "once"), "no": ("denied", "once"),
             "always": ("approved", "localPersistent"), "abort": ("abort", "once"),
             "never": ("denied", "session")}
    return {"jsonrpc": "2.0", "id": name, "method": "approval/request", "params": {
        "sessionId": session, "approvalId": name, "toolName": tool,
        "currentRequirementId": {"approvalId": name, "sourceIndex": step},
        "rawArgs": json.dumps({"command": command}), "subject": {"kind": "command"},
        "turnId": turn, "itemId": f"item-{name}", "toolCallId": f"call-{name}",
        **({"subagentOrigin": {"sessionId": "s-child"}} if subagent else {}),
        "availableChoices": [{"choiceId": c, "label": c, "decision": terms[c][0],
                              "scope": terms[c][1]} for c in offered]}}


def _answers(frames: list[dict[str, Any]], *names: str) -> list[tuple[str, str | None]]:
    """(request, choice) for each answer written to the provider, in order."""

    found = []
    for frame in frames:
        if frame.get("method") == "approval/decide" or "outcome" in (frame.get("result") or {}):
            text = json.dumps(frame)
            [name] = [n for n in names if f'"{n}"' in text]
            found.append((name, next(
                (c for c in (*CHOICES, "abort", "never", "cancelled") if f'"{c}"' in text), None)))
    return found


def _steps(frames: list[dict[str, Any]]) -> list[int]:
    """Which step of its approval each decision sent to Muse names, in order."""

    return [(frame.get("params") or frame)["requirementId"]["sourceIndex"] for frame in frames
            if frame.get("method") == "approval/decide"]


def _screen(pane: bytes) -> str:
    """What the terminal shows: without colours, bells and carriage returns."""

    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|[\r\x07]", "", pane.decode(errors="replace"))


def _blank_rows(pane: bytes, said: str) -> int | None:
    """Blank rows between `said` and the next written row; None until that row has appeared."""

    _, found, after = _screen(pane).partition(said)
    rest, *rows = after.split("\n")
    if found and rest.strip():
        return 0  # the next line was written on the agent's own row
    return next((n for n, row in enumerate(rows) if row.strip()), None)


# --- Over the wire: real wrapper, real host, real terminal keys -------------------------------


def _provider() -> str:
    """The synthetic provider, made to hold its turn and to send the frames the test hands it."""

    feed = '''
requirements = {}


def send_feed():
    n = 0
    while True:
        path = folder / f"feed-{n}.json"
        if path.exists():
            frames = json.loads(path.read_text())
            for f in frames:
                if f.get("method") == "approval/request":
                    q = f["params"]
                    requirements[q["approvalId"]] = q["currentRequirementId"]
            with output_lock:
                sys.stdout.write("".join(json.dumps(f) + "\\n" for f in frames))
                sys.stdout.flush()
            n += 1
        else:
            time.sleep(0.02)


threading.Thread(target=send_feed, daemon=True).start()
'''
    reading = "threading.Thread(target=read_wire, daemon=True).start()\n"
    prompted = '        if (folder / "permission").exists():\n'
    source = FAKE
    for old, new in (
        (reading, reading + feed),
        # Antigravity answers a prompt when its turn ends, so the test sends that answer itself.
        # Muse answers at once and holds the turn open (hold-turn), as the original provider does,
        # unless the test sends its receipt too (hold-receipt).
        (prompted, '        if agent == "agy" or (folder / "hold-receipt").exists():\n'
                   '            continue\n' + prompted),
        ('assert r["id"] == "permission-1" and ', "assert "),
        ('    if m == "initialize":\n',
         '    if m == "approval/decide" and (\n'
         '        p.get("requirementId") != requirements.get(p.get("approvalId"), "none")\n'
         '    ):\n'
         '        emit({"id": r["id"], "error": {"code": -32053, "message": "wrong step"}})\n'
         '    elif m == "approval/decide" and (folder / "hold-decisions").exists():\n'
         '        pass  # the test sends the reply\n'
         '    elif m == "approval/decide":\n        answer(r, {})\n'
         '        settled = {"sessionId": sid, "approvalId": p.get("approvalId")}\n'
         '        notify("approval/resolved", settled)\n'
         '    elif m == "initialize":\n'),
    ):
        assert source.count(old) == 1, f"the synthetic provider changed: {old!r}"
        source = source.replace(old, new)
    return source


# Runs the program it is given, as Python would. Only the host's own time.monotonic can be held,
# by a file named "hold"; each reading leaves a file saying which clock it was. The libraries
# imported here first keep the real clock for their own timeouts.
CLOCK = """
import os, runpy, subprocess, sys, threading, time
from pathlib import Path

folder, program = Path(__file__).parent, sys.argv[1]
sys.executable, sys.argv = str(folder / "python"), sys.argv[1:]  # helpers get this Python too
if not sys.flags.isolated:
    sys.path[0] = os.path.dirname(program)
real, held_at = time.monotonic, None


def monotonic():
    global held_at
    if (folder / "hold").exists():
        held_at = real() if held_at is None else held_at
        (folder / "read-held").touch()
        return held_at
    held_at = None
    (folder / "read-running").touch()
    return real()


if os.path.basename(program) == "protocol_host.py":
    time.monotonic = monotonic
runpy.run_path(program, run_name="__main__")
"""


def _python_with_a_clock(folder: Path) -> str:
    """A stand-in for this Python. A lane starts its helpers with the Python it was started with,
    isolated from the environment, so this is how a clock reaches the host."""

    folder.mkdir()
    (folder / "clock.py").write_text(CLOCK)
    python = folder / "python"
    real, clock = shlex.quote(sys.executable), shlex.quote(str(folder / "clock.py"))
    python.write_text(f"""#!/bin/sh
flags=
while [ "$1" = -I ] || [ "$1" = -S ]; do flags="$flags $1"; shift; done
case "$1" in *.py) exec {real} $flags {clock} "$@";; esac
exec {real} $flags "$@"
""")
    python.chmod(0o755)
    return str(python)


@pytest.fixture
def window(hosted, request):  # noqa: F811
    """A running hosted lane whose first turn is open, and the terminal a person sees it in.
    With the parameter "hold-receipt" the provider has the first message but has not said so."""

    lane = hosted
    executable = lane.folder / lane.agent
    executable.write_text(executable.read_text().splitlines()[0] + "\n" + _provider())
    (lane.folder / "hold-turn").touch()
    hold_receipt = getattr(request, "param", None) == "hold-receipt"
    if hold_receipt:
        (lane.folder / "hold-receipt").touch()
    master, slave = os.openpty()
    clock = lane.root / "clock"
    command = [_python_with_a_clock(clock), *lane.command[1:]]
    child = subprocess.Popen(command, cwd=lane.project, env=lane.env,
                             preexec_fn=lambda: os.login_tty(slave))
    os.close(slave)
    pane = bytearray()

    def read_pane() -> None:
        try:
            while chunk := os.read(master, 65536):
                pane.extend(chunk)
        except OSError:
            pass  # the terminal closed with its last program

    reader = threading.Thread(target=read_pane, daemon=True)
    reader.start()
    fed = 0

    def wait(predicate):
        (lane.root / "pane.log").write_bytes(bytes(pane))
        try:
            return until(predicate, child)
        except BaseException:
            (lane.root / "pane.log").write_bytes(bytes(pane))
            print(pane.decode(errors="replace"))
            raise

    def hold_clock() -> None:
        """Stop the host's clock. Fails unless the host is then seen to read the stopped one."""

        (clock / "hold").touch()
        wait((clock / "read-held").exists)

    def let_clock_go() -> None:
        """Let it run again, and give the host time to act on what it then reads."""

        (clock / "read-running").unlink()
        (clock / "hold").unlink()
        wait((clock / "read-running").exists)
        _settle()

    def prompts() -> list[dict[str, Any]]:
        return [r["request"] for r in lane.rows()
                if r.get("request", {}).get("method") in {"session/prompt", "turn/start"}]

    def feed(*frames: dict[str, Any]) -> None:
        nonlocal fed
        part = lane.folder / "feed.part"
        part.write_text(json.dumps(frames))
        part.rename(lane.folder / f"feed-{fed}.json")
        fed += 1

    def shown(name: str) -> bool:
        return name.encode() in pane

    def wait_shown(name: str) -> None:
        # A single key reaches the host only once it has taken the terminal out of line mode.
        wait(lambda: shown(name) and not termios.tcgetattr(master)[3] & termios.ICANON)

    def text_from(name: str) -> str:
        return pane.decode(errors="replace").partition(name)[2]

    def wait_asked(name: str) -> None:
        """Until the question shown last is the one called `name`."""

        def asked() -> bool:
            last = pane.decode(errors="replace").rpartition("[asking the operator]")[2]
            found = re.search(r"[a-z]+-question", last)
            return found is not None and found.group() == name

        wait(asked)

    def end_turn() -> None:
        feed(turn_end())

    def received() -> list[dict[str, Any]]:
        return [r["wire_received"] for r in lane.rows() if "wire_received" in r]

    def first_state() -> str | None:
        return lane.state().get("deliveries", {}).get("initial", {}).get("state")

    def journal() -> list[dict[str, Any]]:
        [path] = lane.root.rglob("coder-native-events.jsonl")
        text = path.read_text()
        return [json.loads(row) for row in text[:text.rfind("\n") + 1].splitlines()]

    def asked_rows(*, notices: bool) -> list[dict[str, Any]]:
        """The journal's rows that name an open question: its notices, or all the others."""

        return [row for row in journal() if row.get("notification_type") == "permission_prompt"
                and ("Notification" in row.values()) == notices]

    def wait_stopped() -> None:
        """Until the lane has reported the end of its turn."""

        wait(lambda: any("Stop" in row.values() for row in journal()))

    def feed_receipt() -> None:
        """What tells the lane that the session has its first message."""

        first = prompts()[0]
        session = first["params"]["sessionId"]
        if lane.agent == "agy":
            feed(*({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": session,
                "update": {"sessionUpdate": "user_message_chunk", "content": part}}}
                for part in first["params"]["prompt"]))
            return
        turn = {"sessionId": session, "turnId": f"turn-{first['id']}",
                "commandId": first["params"]["commandId"]}
        feed({"jsonrpc": "2.0", "id": first["id"], "result": {
                 **turn, "status": "accepted", "disposition": "started", "startedNewTurn": True}},
             {"jsonrpc": "2.0", "method": "turn/started", "params": turn})

    def text(said: str, item: str = "said") -> dict[str, Any]:
        """The agent's own words, as its session reports them."""

        prompt = prompts()[-1]
        session, turn = prompt["params"]["sessionId"], f"turn-{prompt['id']}"
        if lane.agent == "agy":
            return {"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": session, "update": {"sessionUpdate": "agent_message_chunk",
                                                 "content": {"type": "text", "text": said}}}}
        return {"jsonrpc": "2.0", "method": "item/completed", "params": {
            "sessionId": session, "turnId": turn, "item": {
                "itemId": item, "kind": "agentMessage", "turnId": turn, "revision": 1,
                "status": "completed", "recordedAt": "2026-11-14T09:00:00Z", "text": said}}}

    def streamed(said: str, item: str) -> list[dict[str, Any]]:
        """One of Muse's messages, shown piece by piece and then reported whole."""

        prompt = prompts()[-1]
        where = {"sessionId": prompt["params"]["sessionId"], "turnId": f"turn-{prompt['id']}"}
        return [
            {"jsonrpc": "2.0", "method": "item/started", "params": {**where, "item": {
                "itemId": item, "kind": "agentMessage", "turnId": where["turnId"], "revision": 1,
                "status": "inProgress", "recordedAt": "2026-11-14T09:00:00Z"}}},
            {"jsonrpc": "2.0", "method": "item/delta", "params": {
                **where, "itemId": item, "field": "text", "delta": said}},
            text(said, item)]

    def turn_end() -> dict[str, Any]:
        prompt = prompts()[-1]
        if lane.agent == "agy":
            return {"jsonrpc": "2.0", "id": prompt["id"], "result": {"stopReason": "end_turn"}}
        return {"jsonrpc": "2.0", "method": "turn/completed", "params": {
            "sessionId": prompt["params"]["sessionId"], "turnId": f"turn-{prompt['id']}",
            "terminal": "completed"}}

    def hold_decisions() -> None:
        (lane.folder / "hold-decisions").touch()

    def refuse_last_decision(code: int) -> None:
        """Muse's error for the newest decision, once that has arrived."""

        decisions = wait(lambda: [f for f in received() if f.get("method") == "approval/decide"])
        feed({"jsonrpc": "2.0", "id": decisions[-1]["id"],
              "error": {"code": code, "message": "refused"}})

    def answers(*names: str) -> list[tuple[str, str | None]]:
        return _answers(received(), *names)

    def ask(name: str, **request: Any) -> dict[str, Any]:
        # Under the session the host really opened: for Muse the host chooses the id itself.
        prompt = prompts()[-1]
        return _permission(lane.agent, name, session=prompt["params"]["sessionId"],
                           turn=f"turn-{prompt['id']}", tool=name, **request)

    try:
        wait(prompts)
        if lane.agent == "muse" and not hold_receipt:
            wait(lambda: any("turn_started" in r for r in lane.rows()))
        yield SimpleNamespace(
            lane=lane, agent=lane.agent, wait=wait, prompts=prompts, feed=feed, shown=shown,
            wait_shown=wait_shown, answers=answers, press=lambda keys: os.write(master, keys),
            ask=ask, text_from=text_from, wait_asked=wait_asked, end_turn=end_turn, pane=pane,
            received=received, hold_decisions=hold_decisions,
            refuse_last_decision=refuse_last_decision, first_state=first_state,
            feed_receipt=feed_receipt, text=text, streamed=streamed, turn_end=turn_end,
            asked_rows=asked_rows, wait_stopped=wait_stopped, hold_clock=hold_clock,
            let_clock_go=let_clock_go)
    finally:
        if child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        os.close(master)
        reader.join(timeout=5)


def test_two_requests_open_at_once_each_get_their_own_answer(window) -> None:
    """The reported defect. Red when the second request replaces, or is lost behind, the first."""

    names = ("first-question", "second-question")
    window.feed(*(window.ask(name) for name in names))
    window.wait_shown("first-question")
    assert not window.shown("second-question")
    window.press(b"a")
    window.wait_shown("second-question")
    window.wait(lambda: window.answers(*names))
    assert window.answers(*names) == [("first-question", "yes")]
    _settle()
    window.press(b"d")
    window.wait(lambda: len(window.answers(*names)) == 2)
    assert window.answers(*names) == [("first-question", "yes"), ("second-question", "no")]


@pytest.mark.parametrize("keys, early", [(b"aa", b"a"), (b"a" * 200, b"a"), (b"a", b"x")],
                         ids=["double-press", "long-paste", "stray-key"])
def test_keys_typed_before_a_following_question_can_be_read_are_thrown_away(
        window, keys: bytes, early: bytes) -> None:
    """R3b, M1, M2. Red when the second key of one read, or a key of a later read within half a
    second, answers a question nobody has read; or when the lane drops an early a or d without a
    word, or says anything of another early key. Red too when ignored input is not said once for
    each question, is said with nothing typed or of keys thrown away, or when either line stops
    the other."""

    names = ("first-question", "second-question")
    window.feed(*(window.ask(name) for name in names))
    window.wait_shown("first-question")
    _settle()  # only so that all of the first question's text is in
    usual = window.text_from("first-question").replace(*names).splitlines()
    assert window.pane.count(IGNORED) == 0
    window.press(b"x")
    window.wait(lambda: IGNORED in window.pane)
    window.press(b"x")
    time.sleep(1)  # clearly later, as below
    assert window.pane.count(IGNORED) == 1
    window.hold_clock()
    window.press(keys)
    window.wait_shown("second-question")
    window.press(early)
    _settle()
    assert window.answers(*names) == [("first-question", "yes")]
    said = window.text_from("second-question").splitlines()
    dropped = [line for line in said if line.strip() and line not in usual]
    assert bool(dropped) == (early in b"ad"), dropped
    assert window.pane.count(IGNORED) == 1
    window.let_clock_go()
    window.press(b"x")
    window.wait(lambda: window.pane.count(IGNORED) == 2)
    time.sleep(1)
    window.press(b"d")
    window.wait(lambda: len(window.answers(*names)) == 2)
    assert window.answers(*names) == [("first-question", "yes"), ("second-question", "no")]


@pytest.mark.parametrize("hosted", ["agy"], indirect=True)
@pytest.mark.parametrize("early", [b"a", b"x"], ids=["answer-letter", "stray-key"])
def test_a_key_typed_before_a_new_request_arrives_does_not_answer_it(
        window, early: bytes) -> None:
    """R3a, M2. Red when a key left in the terminal answers the question that appears after it,
    or is said to be ignored though no question was open."""

    window.press(early)
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    _settle()
    window.press(b"d")
    window.wait(lambda: window.answers("first-question"))
    assert window.answers("first-question") == [("first-question", "no")]
    assert IGNORED not in window.pane


def test_a_double_press_does_not_answer_a_request_that_arrives_just_after(window) -> None:
    """R3b. Red when the second press answers a question that came up, with nothing open before
    it, less than half a second after the first press answered another."""

    names = ("first-question", "second-question")
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    window.hold_clock()
    window.press(b"a")
    window.wait(lambda: window.answers(*names))
    window.feed(window.ask("second-question"))
    window.wait_shown("second-question")
    window.press(b"a")
    _settle()
    assert window.answers(*names) == [("first-question", "yes")]
    window.let_clock_go()
    window.press(b"d")
    window.wait(lambda: len(window.answers(*names)) == 2)
    assert window.answers(*names) == [("first-question", "yes"), ("second-question", "no")]


@pytest.mark.parametrize("hosted", ["muse"], indirect=True)
def test_a_key_meant_for_a_question_muse_settled_does_not_answer_the_next_request(window) -> None:
    """R3b. Red when Muse settles the only open question and a key typed for it answers the
    request that arrives straight after."""

    names = ("first-question", "second-question")
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    settled = {"sessionId": window.prompts()[-1]["params"]["sessionId"],
               "approvalId": "first-question"}
    window.hold_clock()
    window.feed({"jsonrpc": "2.0", "method": "approval/resolved", "params": settled},
                window.ask("second-question"))
    window.wait_shown("second-question")
    window.press(b"a")
    _settle()
    assert window.answers(*names) == []
    window.let_clock_go()
    window.press(b"d")
    window.wait(lambda: window.answers(*names))
    assert window.answers(*names) == [("second-question", "no")]


@pytest.mark.parametrize("hosted", ["agy"], indirect=True)
@pytest.mark.parametrize("pieces, gap, key, choice, said", [
    ((b"A",), 0, b"d", "no", 1),
    ((b"D",), 0, b"a", "yes", 1),
    ((b"\x1b[A",), 0, b"d", "no", 0),
    ((b"\x1b[", b"D"), 0.2, b"a", "yes", 0),
    ((b"bad",), 0, b"d", "no", 1),
    ((b"\x1b[200~a\x1b[201~",), 0, b"d", "no", 1),
    ((b"\x1b]11;rgb:", b"00/", b"dada/adad\x07"), 0.2, b"d", "no", 0),
    ((b"\x1b",), 0, b"d", "no", 0),
    ((b"\r",), 0, b"d", "no", 1),
], ids=["capital-a", "capital-d", "arrow-whole", "arrow-in-two", "pasted-word", "bracketed-paste",
        "terminal-reply", "lone-escape", "enter-alone"])
def test_input_that_is_not_one_answer_letter_is_ignored_and_a_later_key_answers(
        window, pieces: tuple[bytes, ...], gap: float, key: bytes, choice: str,
        said: int) -> None:
    """K1, K3, M1, M2, L5. Red when a letter inside such input answers, when what was ignored holds
    back a key typed clearly later, when the lane does not say, once, that it ignored characters,
    Enter alone or a paste, or when it says so of escape sequences, which terminals
    also send by themselves."""

    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    window.hold_clock()
    for n, piece in enumerate(pieces, start=1):
        window.press(piece)
        if n < len(pieces):
            time.sleep(gap)
    window.wait(lambda: window.pane.count(IGNORED) >= said)
    time.sleep(1)  # "clearly later": a person's pause, and more only makes it clearer
    assert window.answers("first-question") == []
    window.let_clock_go()
    window.press(key)
    window.wait(lambda: window.answers("first-question"))
    assert window.answers("first-question") == [("first-question", choice)]
    assert window.pane.count(IGNORED) == said


@pytest.mark.parametrize("hosted", ["agy"], indirect=True)
@pytest.mark.parametrize("keys, choice", [(b"a\r", "yes"), (b"d\n", "no")], ids=["cr", "lf"])
def test_a_letter_followed_by_enter_answers(window, keys: bytes, choice: str) -> None:
    """K1, M1. Red when Enter typed with the letter makes the lane ignore both, or say it did."""

    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    window.press(keys)
    window.wait(lambda: window.answers("first-question"))
    assert window.answers("first-question") == [("first-question", choice)]
    assert IGNORED not in window.pane


@pytest.mark.parametrize("hosted", ["muse"], indirect=True)
def test_a_double_press_that_sets_a_question_aside_does_not_refuse_the_next(window) -> None:
    """R3 with R5. Red when setting a question aside leaves its read's second key live."""

    names = ("first-question", "second-question")
    window.feed(window.ask("first-question", offered=("yes",)), window.ask("second-question"))
    window.wait_shown("first-question")
    window.press(b"dd")
    window.wait_shown("second-question")
    _settle()
    window.press(b"a")
    window.wait(lambda: window.answers(*names))
    assert window.answers(*names) == [("second-question", "yes")]


def test_questions_left_from_an_ended_turn_are_cancelled_and_dropped(window) -> None:
    """R7, T1, T4. Red when the shown or the waiting question gets no refusal, an approval or two
    answers; when the report of the turn's end names one, or the next message is not taken; or
    when one left over is shown, or takes the key, in a later turn."""

    left = ("first-question", "second-question")
    names = (*left, "later-question")
    window.feed(*(window.ask(name) for name in left))
    window.wait_shown("first-question")
    window.end_turn()
    window.wait_stopped()
    assert window.asked_rows(notices=False) == []  # the turn's end names no open question
    window.wait(lambda: len(window.answers(*names)) >= 2)
    message = window.lane.plan("the next turn")

    def next_turn_open() -> bool:
        window.lane.send(message)  # asked again while the lane is busy; never given twice
        return len(window.prompts()) == 2

    window.wait(next_turn_open)
    window.feed(window.ask("later-question"))
    window.wait_shown("later-question")
    _settle()  # the questions before it were dropped
    window.press(b"a")
    window.wait(lambda: ("later-question", "yes") in window.answers(*names))
    *cancelled, last = window.answers(*names)
    refusal = "cancelled" if window.agent == "agy" else "no"
    assert sorted(cancelled) == [(name, refusal) for name in left]
    assert last == ("later-question", "yes")


@pytest.mark.parametrize("hosted", ["agy"], indirect=True)
@pytest.mark.parametrize("early", [b"a", b"x"], ids=["answer-letter", "stray-key"])
def test_a_key_meant_for_a_question_dropped_with_its_turn_does_not_answer_the_next_turns(
        window, early: bytes) -> None:
    """R3b with R7, M2. Red when a key typed within half a second of the drop answers the question
    a new turn has just asked, or is said to be ignored, or when that question takes no key
    afterwards either."""

    names = ("first-question", "second-question")
    # The session's echo of the first message is its receipt. Only then, and with no question on
    # screen, does the lane accept the next message, which it holds until the turn ends.
    window.feed_receipt()
    window.wait(lambda: window.first_state() == "observed")
    message = window.lane.plan("the next turn")
    window.wait(lambda: window.lane.send(message).get("state") != "busy")
    # Accepted may still mean only queued; submitted means it was handed to the session.
    window.wait(lambda: window.lane.state().get("deliveries", {}).get(message, {}).get("state")
                == "submitted")
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    assert len(window.prompts()) == 1
    window.hold_clock()
    window.end_turn()
    window.wait(lambda: len(window.prompts()) == 2)
    window.feed(window.ask("second-question"))
    window.wait_shown("second-question")
    window.press(early)
    _settle()
    assert window.answers(*names) == [("first-question", "cancelled")]
    window.let_clock_go()
    window.press(b"d")
    window.wait(lambda: len(window.answers(*names)) == 2)
    assert window.answers(*names) == [("first-question", "cancelled"), ("second-question", "no")]
    assert IGNORED not in window.pane


@pytest.mark.parametrize("hosted", ["agy"], indirect=True)
@pytest.mark.parametrize("end", ["\n", ""], ids=["newline", "no-newline"])
@pytest.mark.parametrize("kind, text", [("NEED", "db access"), ("QUESTION", "which port")])
def test_the_lanes_own_lines_never_become_part_of_what_the_agent_asks(
        window, kind: str, text: str, end: str) -> None:
    """M3, L2, L3. Red when the watchdog, reading the screen, takes one of the lane's lines for
    the end of the agent's own, or when a reply to a key is not set off by exactly one blank row.
    What it reads from the agent's line with nothing below is what it must read."""

    from harness.lane_watchdog import _screen_asks

    said = f"FACTORY_{kind}: {text}"
    alone = list(_screen_asks(f"{said}\n", kind))
    assert len(alone) == 1 and text in alone[0]

    def read_above(line: bytes, key: bytes) -> list[str]:
        """What is read once the agent has spoken and then `key` has brought up `line`."""

        start = len(window.pane)
        window.feed(window.text(said + end))
        window.wait(lambda: said.encode() in window.pane[start:])
        window.press(key)
        window.wait(lambda: line in window.pane[start:])
        assert _blank_rows(window.pane[start:], said) == 1
        return list(_screen_asks(_screen(window.pane[start:]), kind))

    window.feed(*(window.ask(name) for name in ("first-question", "second-question",
                                                "third-question")))
    window.wait_shown("first-question")
    assert read_above(IGNORED.strip(), b"x") == alone
    time.sleep(1)  # clearly later
    window.hold_clock()
    window.press(b"a")
    window.wait_shown("second-question")
    early = b"a key pressed before you could read this was ignored; it is still open"
    assert read_above(early, b"a") == alone
    window.let_clock_go()
    assert read_above(b"allowed once", b"a") == alone
    window.wait_shown("third-question")
    _settle()
    assert read_above(b"denied", b"d") == alone


@pytest.mark.parametrize("hosted", ["agy"], indirect=True)
def test_a_request_made_while_no_turn_runs_is_cancelled_and_said(window) -> None:
    """R7. Red when such a request is left on screen, gets no outcome, or goes without a word."""

    window.end_turn()
    window.wait(lambda: window.lane.state().get("deliveries", {}).get("initial", {}).get("state")
                == "observed")
    before = len(window.pane)
    window.feed(window.ask("first-question"))
    window.wait(lambda: window.answers("first-question"))
    window.wait(lambda: window.pane[before:].strip())
    assert window.answers("first-question") == [("first-question", "cancelled")]
    assert b"[asking the operator]" not in window.pane[before:]


@pytest.mark.parametrize("end", ["", "\n", "\n\n", "\n\n\x1b[0m"],
                         ids=["no-newline", "newline", "blank-row", "blank-row-then-style"])
@pytest.mark.parametrize("line", ["question", "turn-end"])
def test_one_blank_row_separates_the_agents_text_from_the_lanes_next_line(
        window, line: str, end: str) -> None:
    """L2, L3, L8. Red when the lane's line follows the agent's text with no blank row, or when the
    separation is added to a newline or a blank row the agent wrote itself, or when a style
    sequence after that row is taken for text."""

    said = "the agent's own words"
    start = len(window.pane)
    window.feed(window.text(said + end),
                window.ask("first-question") if line == "question" else window.turn_end())
    window.wait(lambda: _blank_rows(window.pane[start:], said) is not None)
    assert _blank_rows(window.pane[start:], said) == 1


def test_one_blank_row_separates_a_reply_to_a_key_from_the_question_above_it(window) -> None:
    """L2. Red when the reply stands directly under the question, on its last row, or more than
    one blank row below it. The agent writes nothing between them."""

    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    _settle()  # only so that all of the question's text is in
    window.press(b"x")
    window.wait(lambda: IGNORED in window.pane)
    above, _, _ = _screen(window.pane).partition(IGNORED.decode())
    assert len(above) - len(above.rstrip("\n")) == 2, above  # the row's own end, and one blank


@pytest.mark.parametrize("window", ["hold-receipt"], indirect=True)
@pytest.mark.parametrize("hosted, close", [
    ("agy", "answered"), ("muse", "answered"), ("muse", "settled")], indirect=["hosted"])
def test_a_receipt_that_comes_while_a_question_is_open_leaves_the_lane_asking(
        window, close: str) -> None:
    """L1, L6, L9. Red when the receipt takes the lane out of asking-operator, so that a new message
    is accepted over an open question; when the receipt is lost, or its own journal row does not
    say that a question is open; when the question is reported twice; or when the lane stays busy
    after the question has closed, with the turn still running and nothing more reported."""

    window.hold_decisions()  # Muse says nothing of the answer: sending it closes the question
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    window.wait(lambda: window.lane.state().get("phase") == "asking-operator")
    asking = window.lane.state()["asking"]
    assert asking and window.first_state() != "observed"
    window.feed_receipt()
    window.wait(lambda: window.first_state() == "observed")
    message = window.lane.plan("sent while the question is open")
    assert window.lane.send(message)["state"] == "busy"
    state = window.lane.state()
    assert (state["phase"], state["asking"]) == ("asking-operator", asking)
    assert len(window.prompts()) == 1
    if close == "answered":
        window.press(b"d")
        window.wait(lambda: window.answers("first-question"))
    else:
        window.feed({"jsonrpc": "2.0", "method": "approval/resolved", "params": {
            "sessionId": window.prompts()[0]["params"]["sessionId"],
            "approvalId": "first-question"}})
    window.wait(lambda: window.lane.state()["phase"] == "prompt-observed")
    window.wait(lambda: window.lane.send(message)["state"] != "busy")
    # The close has been read by now, so every row written before it is in the journal.
    [receipt] = window.asked_rows(notices=False)
    assert "UserPromptSubmit" in receipt.values()
    assert len(window.asked_rows(notices=True)) == 1


MUSE = pytest.mark.parametrize("hosted", ["muse"], indirect=True)


@MUSE
@pytest.mark.parametrize("end", ["", "\n", "\n\n"], ids=["no-newline", "newline", "blank-row"])
@pytest.mark.parametrize("first, second", [
    ("whole", "streamed"), ("streamed", "streamed"), ("whole", "whole")])
def test_one_blank_row_separates_two_messages_of_muses(
        window, first: str, second: str, end: str) -> None:
    """L7. Red when the second message continues the first one's row or stands right below it, when
    a blank row is added to one the agent wrote, or when a streamed first message is shown again
    once it is complete."""

    def frames(how: str, said: str, item: str) -> list[dict[str, Any]]:
        return window.streamed(said, item) if how == "streamed" else [window.text(said, item)]

    one, two = "the first message", "the second message"
    start = len(window.pane)
    window.feed(*frames(first, one + end, "I1"), *frames(second, two, "I2"))
    window.wait(lambda: two.encode() in window.pane[start:])
    _, _, after = _screen(window.pane[start:]).partition(one)
    assert after.startswith(f"\n\n{two}"), after


def _answer_in_turn(window, names: tuple[str, ...],
                    *turns: tuple[str, bytes]) -> None:
    """Press each key once its question is the one on screen and can have been read."""

    for name, key in turns:
        window.wait_asked(name)
        _settle()
        before = len(window.answers(*names))
        window.press(key)
        window.wait(lambda before=before: len(window.answers(*names)) > before)


@MUSE
def test_questions_left_open_by_an_ended_turn_keep_the_lane_asking_until_the_last_is_answered(
        window) -> None:
    """L1, L6, L9. Red when the turn's end, or the first answer, lets a message in over an open
    question; when the last answer leaves the lane busy; or when the row for the turn's end does
    not say that a question is open, or a question is reported again for it."""

    names = ("first-question", "second-question")
    # A subagent's: the turn's end refuses its own questions (T1, T2).
    window.feed(*(window.ask(name, subagent=True) for name in names))
    window.wait_asked("first-question")
    window.end_turn()
    window.wait(lambda: len(window.asked_rows(notices=False)) == 1)  # the turn's end
    _answer_in_turn(window, names, ("first-question", b"a"))
    window.wait_asked("second-question")
    message = window.lane.plan("sent after the turn ended")
    assert window.lane.send(message)["state"] == "busy"
    assert window.lane.state()["phase"] == "asking-operator"
    _answer_in_turn(window, names, ("second-question", b"d"))
    window.wait(lambda: window.lane.state()["phase"] == "stop-reported")
    window.wait(lambda: window.lane.send(message)["state"] != "busy")
    assert len(window.asked_rows(notices=True)) == len(names)


@MUSE
def test_a_refused_decision_leaves_its_question_open_to_answer_again(window) -> None:
    """R8. Red when a question whose decision Muse refused can no longer be answered."""

    window.hold_decisions()
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    window.press(b"a")
    window.refuse_last_decision(-32603)

    def answered_again() -> bool:
        # Nothing tells when the host has read the refusal, so the key is repeated.
        return len(window.answers("first-question")) > 1 or not window.press(b"a")

    window.wait(answered_again)
    assert window.answers("first-question") == [("first-question", "yes")] * 2


@MUSE
def test_a_refused_decision_is_asked_again_right_after_the_question_now_shown(window) -> None:
    """R8, M1. Red when the refused question is lost, replaces the one shown, or goes to the back;
    or when ignored input is said again of a question shown again, or not said of another one."""

    def type_ignored(name: str, said: int) -> None:
        window.wait_asked(name)
        _settle()
        window.press(b"x")
        window.wait(lambda: window.pane.count(IGNORED) >= said)
        time.sleep(1)  # clearly later
        assert window.pane.count(IGNORED) == said

    names = ("first-question", "second-question", "third-question")
    window.hold_decisions()
    window.feed(*(window.ask(name) for name in names))
    type_ignored("first-question", said=1)
    _answer_in_turn(window, names, ("first-question", b"a"))
    window.refuse_last_decision(-32603)
    type_ignored("second-question", said=2)
    _answer_in_turn(window, names, ("second-question", b"d"))
    type_ignored("first-question", said=2)
    _answer_in_turn(window, names, ("first-question", b"a"), ("third-question", b"d"))
    assert window.answers(*names) == [("first-question", "yes"), ("second-question", "no"),
                                      ("first-question", "yes"), ("third-question", "no")]


@MUSE
@pytest.mark.parametrize("code", [-32050, -32051, -32059], ids=["gone", "resolved", "resolving"])
def test_a_decision_refused_because_muse_settled_it_is_not_asked_again(window, code: int) -> None:
    """R8. Red when a question Muse no longer has, or is settling itself, is opened again."""

    names = ("first-question", "second-question", "third-question")
    window.hold_decisions()
    window.feed(*(window.ask(name) for name in names))
    _answer_in_turn(window, names, ("first-question", b"a"))
    window.refuse_last_decision(code)
    _answer_in_turn(window, names, ("second-question", b"d"), ("third-question", b"d"))
    assert window.answers(*names) == [("first-question", "yes"), ("second-question", "no"),
                                      ("third-question", "no")]


@MUSE
def test_a_late_error_for_an_old_step_does_not_reopen_it(window) -> None:
    """R10. Red when the old step is asked again beside, or in place of, the new one."""

    names = ("first-question", "second-question", "third-question")
    window.hold_decisions()
    window.feed(*(window.ask(name) for name in names))
    _answer_in_turn(window, names, ("first-question", b"a"))
    window.feed(window.ask("first-question", step=1))
    window.refuse_last_decision(-32603)
    _answer_in_turn(window, names, ("second-question", b"d"), ("first-question", b"a"),
                    ("third-question", b"d"))
    assert window.answers(*names) == [("first-question", "yes"), ("second-question", "no"),
                                      ("first-question", "yes"), ("third-question", "no")]
    assert _steps(window.received()) == [0, 0, 1, 0]


@MUSE
def test_a_key_meant_for_the_old_step_does_not_answer_the_new_one(window) -> None:
    """R10 with R3. Red when a new step that takes the shown one's place takes a key at once."""

    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    _settle()
    before = len(window.pane)
    window.hold_clock()
    window.feed(window.ask("first-question", step=1))
    window.wait(lambda: b"first-question" in window.pane[before:])
    window.press(b"a")
    _settle()
    window.let_clock_go()
    window.press(b"d")
    window.wait(lambda: window.answers("first-question"))
    assert window.answers("first-question") == [("first-question", "no")]


@MUSE
def test_a_key_pressed_after_the_turns_end_answers_neither_its_question_nor_the_next(
        window) -> None:
    """T2, T3. Red when `a` still approves a question whose turn is over, when that key answers
    the subagent's question which then comes up, or when that one can no longer be answered."""

    names = ("first-question", "second-question")
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    window.hold_clock()
    window.feed(window.turn_end(), window.ask("second-question", subagent=True))
    window.wait_stopped()
    window.press(b"a")
    window.wait_shown("second-question")  # at the latest once the first one is closed
    _settle()
    assert window.answers(*names) == [("first-question", "no")]
    window.let_clock_go()
    window.press(b"d")
    window.wait(lambda: len(window.answers(*names)) == 2)
    assert window.answers(*names) == [("first-question", "no"), ("second-question", "no")]


@MUSE
def test_a_decision_muse_did_not_accept_is_not_asked_again_once_its_turn_has_ended(
        window) -> None:
    """T1, T5. Red when the question is shown again, or is left without a refusal."""

    window.hold_decisions()
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    window.press(b"a")
    window.wait(lambda: window.answers("first-question"))
    window.end_turn()
    window.wait_stopped()
    assert window.answers("first-question") == [("first-question", "yes")]  # already answered
    window.refuse_last_decision(-32603)
    asked = b"[asking the operator]"
    window.wait(lambda: len(window.answers("first-question")) > 1 or window.pane.count(asked) > 1)
    assert window.pane.count(asked) == 1
    assert window.answers("first-question") == [("first-question", "yes"),
                                                ("first-question", "no")]


@pytest.mark.parametrize("pieces, last", [
    (("\x1b", "[0m"), "the agent's own words"),
    (("\x1b[", "0m"), "the agent's own words"),
    (("\x1b[1", ";31", "m"), "the agent's own words"),
    (("\x1b[", "0mand more"), "and more"),
], ids=["after-escape", "after-bracket", "in-three", "text-after-it"])
def test_a_style_sequence_cut_between_two_chunks_adds_no_rows(
        window, pieces: tuple[str, ...], last: str) -> None:
    """T8. Red when a part of the sequence is taken for text, so that more than one blank row
    stands above the lane's line; when text right after it is not; or when a part is held back,
    changed or moved on its way to the window."""

    first, *rest = ("the agent's own words\n\n" + pieces[0], *pieces[1:])
    start, sent = len(window.pane), ""
    for piece in (first, *rest):
        if window.agent == "agy":
            window.feed(window.text(piece))
        else:
            begun, delta, _ = window.streamed(piece, "cut")
            window.feed(*([delta] if sent else [begun, delta]))
        sent += piece
        # Each part must be in the window before the next is sent.
        window.wait(lambda sent=sent: bytes(window.pane[start:]).replace(b"\r\n", b"\n")
                    .endswith(sent.encode()))
    window.feed(window.turn_end())
    window.wait(lambda: _blank_rows(window.pane[start:], last) is not None)
    assert _blank_rows(window.pane[start:], last) == 1


@pytest.mark.parametrize("pieces", [
    ("\x1b[2A",), ("\x1b[2", "A"), ("\x1b[2A", "more\n\n"),
], ids=["whole", "split", "text-after-it"])
def test_the_lanes_line_stays_off_the_agents_after_the_agent_moved_the_cursor_up(
        window, pieces: tuple[str, ...]) -> None:
    """T8, L3. Red when a line end the agent wrote, before or after it moved the cursor up, still
    counts, so that the lane writes fewer than two of its own before its line, which can then land
    on the agent's FACTORY_ line; or when the agent's bytes are held back or changed."""

    said = "FACTORY_NEED: db access\n\n"
    start, sent = len(window.pane), ""
    for piece in (said + pieces[0], *pieces[1:]):
        if window.agent == "agy":
            window.feed(window.text(piece))
        else:
            begun, delta, _ = window.streamed(piece, "moved")
            window.feed(*([delta] if sent else [begun, delta]))
        sent += piece
        # Each part must be in the window before the next is sent.
        window.wait(lambda sent=sent: bytes(window.pane[start:]).replace(b"\r\n", b"\n")
                    .endswith(sent.encode()))
    window.feed(window.ask("first-question"))
    window.wait_shown("first-question")
    window.press(b"a")
    window.wait(lambda: window.answers("first-question"))
    assert window.answers("first-question") == [("first-question", "yes")]
    pane = bytes(window.pane[start:]).replace(b"\r\n", b"\n")
    _, whole, after = pane.partition(sent.encode())
    between, asked, _ = after.partition(b"[asking the operator]")
    assert whole and asked
    assert between.count(b"\n") >= 2, between


# --- Directly: exact arrival order, and what a person is shown ---------------------------------


@pytest.fixture(autouse=True)
def _host_siblings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host imports its siblings when a request arrives, so they stay importable all test."""

    monkeypatch.syspath_prepend(str(H))


class _Direct:
    def __init__(self, world: dict[str, Path], agent: str) -> None:  # noqa: F811
        self.agent = agent
        self.host, self.sent, _ = _host(world)
        self.shown: list[str] = []
        self.notices: list[tuple[str, dict[str, Any]]] = []
        self.stops: list[dict[str, Any]] = []
        self.host.say = self.shown.append

        def report(event: str, **fields: Any) -> None:
            # Only what reports a question: the close of the last one is a notice too (L9).
            if event == "Notification" and "permission_prompt" in json.dumps(fields):
                self.notices.append((event, fields))
            if event == "Stop":
                self.stops.append(fields)

        self.host.report = report

    def take(self, frame: dict[str, Any]) -> None:
        take = self.host.take_acp if self.agent == "agy" else self.host.take_msp
        take(frame, frame["method"], frame["params"])

    def press(self, key: str) -> None:
        """A key pressed once the question shown can have been read (R3)."""

        if len(self.notices) > 1:  # the one shown may have taken another's place
            _settle()
        self.host.decide(key)

    def question(self) -> str:
        """The last question's own text, without what was said of the request on its arrival."""

        _, mark, text = "\n".join(self.shown).rpartition("[asking the operator]")
        assert mark, self.shown
        return text

    def ask(self, name: str, **request: Any) -> None:
        self.take(_permission(self.agent, name, **request))

    def end_turn(self) -> None:
        """Muse's turn-1, the turn of every question that names no other, runs and ends."""

        self.host.turns["turn-1"] = {"text": "a message", "observed": True, "turn": "turn-1"}
        self.take({"jsonrpc": "2.0", "method": "turn/completed", "params": {
            "sessionId": "s-1", "turnId": "turn-1", "terminal": "completed"}})


AGENTS = pytest.mark.parametrize("agent", ["agy", "muse"])


def test_a_letter_that_ends_a_slow_escape_sequence_is_not_a_typed_letter(
        world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """K1, K3. Red when one look that finds nothing makes the lane forget an unfinished sequence,
    so that its last letter answers, or when a letter typed alone a second later does not count.
    The terminal is real; the clock is the test's, at the host's documented time.monotonic()."""

    master, slave = os.openpty()
    with os.fdopen(master, "wb", buffering=0) as keyboard, os.fdopen(slave) as terminal:
        tty.setcbreak(terminal)
        lane = _Direct(world, "agy")
        with monkeypatch.context() as patch:
            now = 1000.0
            patch.setattr(sys, "stdin", terminal)
            patch.setattr(time, "monotonic", lambda: now)
            lane.ask("one")

            def look(at: float, typed: bytes = b"") -> list[str]:
                nonlocal now
                now = 1000.0 + at
                if typed:
                    keyboard.write(typed)
                    assert select.select([terminal], [], [], 5)[0], "the keys never arrived"
                return list(lane.host.read_keys())

            assert look(0, b"\x1b[") == []
            assert look(0.2) == []
            assert look(0.4, b"a") == []
            assert [look(at) for at in (0.6, 0.8, 1.0, 1.2)] == [[]] * 4
            assert look(1.4, b"a") == ["a"]


@AGENTS
def test_waiting_questions_are_shown_one_at_a_time_as_a_first_one_is(
        world: dict[str, Path], agent: str) -> None:  # noqa: F811
    """R1, R2, K2. The oracle for "the same way" is the same request asked with nothing before it.
    Red when order is lost, a question is shown early, silently or not at all, or without saying
    that its keys must be lowercase, or a key that finds no question still answers one."""

    names = ("one", "two", "three")
    lane = _Direct(world, agent)
    for name in names:
        lane.ask(name)
    for count, name in enumerate(names, start=1):
        alone = _Direct(world, agent)
        alone.ask(name)
        assert alone.shown and "permission_prompt" in json.dumps(alone.notices)
        assert "lowercase" in "\n".join(alone.shown).lower()
        assert lane.shown[-len(alone.shown):] == alone.shown
        assert len(lane.notices) == count and lane.notices[-1:] == alone.notices
        lane.press("a")
        assert _answers(lane.sent, *names) == [(n, "yes") for n in names[:count]]
    lane.press("a")
    assert len(_answers(lane.sent, *names)) == 3


@AGENTS
def test_a_request_made_twice_is_one_question(
        world: dict[str, Path], agent: str) -> None:  # noqa: F811
    """R10. Red when a repeat of the shown or of a waiting request is shown or answered again."""

    lane = _Direct(world, agent)
    for name in ("one", "two", "one", "two"):
        lane.ask(name)
    assert len(lane.notices) == 1
    for _ in range(4):
        lane.press("a")
    assert _answers(lane.sent, "one", "two") == [("one", "yes"), ("two", "yes")]
    assert len(lane.notices) == 2


def test_a_copy_of_a_request_already_answered_is_ignored(
        world: dict[str, Path]) -> None:  # noqa: F811
    """R10. Red when Muse's repeat of a request it has yet to settle is asked or answered again."""

    lane = _Direct(world, "muse")
    lane.ask("one")
    lane.press("a")
    lane.ask("one")
    lane.press("a")
    assert _answers(lane.sent, "one") == [("one", "yes")] and len(lane.notices) == 1


@pytest.mark.parametrize("before, name, shown, answered", [
    (0, "one", 2, [("one", 1), ("two", 0), ("three", 0)]),
    (0, "two", 1, [("one", 0), ("two", 1), ("three", 0)]),
    (3, "three", 4, [("one", 0), ("two", 0), ("three", 0), ("three", 1)]),
], ids=["shown", "waiting", "answered"])
def test_the_next_step_of_an_approval_takes_the_old_ones_place(
        world: dict[str, Path], before: int, name: str, shown: int,  # noqa: F811
        answered: list[tuple[str, int]]) -> None:
    """R10. Red when the new step is taken for a repeat, is asked beside the old one or out of
    its place, or is answered with the old step's requirement."""

    names = ("one", "two", "three")
    lane = _Direct(world, "muse")
    for each in names:
        lane.ask(each)
    for _ in range(before):
        lane.press("a")
    lane.ask(name, step=1)
    assert len(lane.notices) == shown
    for _ in range(len(answered) - before):
        lane.press("a")
    given = [who for who, _ in _answers(lane.sent, *names)]
    assert list(zip(given, _steps(lane.sent), strict=True)) == answered


@pytest.mark.parametrize("offered, key, expected", [
    (("abort", "yes", "no"), "d", [("one", "no")]),
    (("never", "always", "yes", "abort"), "d", [("one", "abort")]),
    (("always", "never", "abort", "no"), "a", []),
], ids=["denied-first", "abort-when-no-once-only-denial", "nothing-lasting-allowed"])
def test_a_key_picks_only_the_once_only_choice_it_stands_for(
        world: dict[str, Path], offered: tuple[str, ...], key: str,  # noqa: F811
        expected: list[tuple[str, str]]) -> None:
    """R11. Red when d cannot deny with "abort", prefers it to a denial, or takes a lasting
    choice; or when a takes anything but an approval for once."""

    lane = _Direct(world, "muse")
    lane.ask("one", offered=offered)
    lane.press(key)
    assert _answers(lane.sent, "one") == expected


@pytest.mark.parametrize("offered, choice", [
    (("yes", "abort", "never"), "never"), (("yes", "abort"), "abort")])
def test_an_outside_request_is_refused_with_abort_only_when_no_denial_is_offered(
        world: dict[str, Path], offered: tuple[str, ...], choice: str) -> None:  # noqa: F811
    """R11. Red when the request is left open though "abort" refuses it, or "abort" is chosen
    over a denial."""

    lane = _Direct(world, "muse")
    lane.ask("outside", command=f"cat {world['outside'] / 'secret.txt'}", offered=offered)
    assert _answers(lane.sent, "outside") == [("outside", choice)]


@AGENTS
def test_an_outside_request_is_refused_while_another_question_waits(
        world: dict[str, Path], agent: str) -> None:  # noqa: F811
    """R4. Red when the refusal waits its turn, or changes or answers the question shown."""

    lane = _Direct(world, agent)
    lane.ask("waiting")
    lane.ask("outside", command=f"cat {world['outside'] / 'secret.txt'}")
    assert _answers(lane.sent, "waiting", "outside") == [("outside", "no")]
    assert len(lane.notices) == 1
    lane.press("a")
    assert _answers(lane.sent, "waiting", "outside") == [("outside", "no"), ("waiting", "yes")]


def test_an_outside_request_with_no_refusal_keeps_its_place_and_cannot_be_allowed(
        world: dict[str, Path]) -> None:  # noqa: F811
    """R5. Red when it is dropped, jumps the order, is allowed, lets its key reach the next, or
    holds back the one behind it for ever."""

    names = ("one", "outside", "three")
    outside = {"command": f"cat {world['outside'] / 'secret.txt'}", "offered": ("yes",)}
    alone = _Direct(world, "muse")
    alone.ask("outside", **outside)
    lane = _Direct(world, "muse")
    lane.ask("one")
    lane.ask("outside", **outside)
    lane.ask("three")
    lane.press("a")
    assert len(lane.notices) == 2 and lane.question() == alone.question()
    lane.press("a")
    assert _answers(lane.sent, *names) == [("one", "yes")] and len(lane.notices) == 2
    lane.press("d")
    assert _answers(lane.sent, *names) == [("one", "yes")] and len(lane.notices) == 3
    lane.press("a")
    assert _answers(lane.sent, *names) == [("one", "yes"), ("three", "yes")]
    assert len(lane.notices) == 4 and lane.question() == alone.question()
    for key in "da":  # nothing else waits: it stays, and still cannot be allowed
        lane.press(key)
        assert lane.host.asking is not None and len(_answers(lane.sent, *names)) == 2


def test_a_question_that_cannot_be_refused_goes_to_the_back_still_open(
        world: dict[str, Path]) -> None:  # noqa: F811
    """R5, in general. Red when d discards such a question, answers it, or puts it anywhere but
    behind every other."""

    names = ("one", "two", "three")
    lane = _Direct(world, "muse")
    lane.ask("one", offered=("yes",))
    lane.ask("two")
    lane.ask("three")
    lane.press("d")
    assert _answers(lane.sent, *names) == []
    for _ in names:
        lane.press("a")
    assert _answers(lane.sent, *names) == [("two", "yes"), ("three", "yes"), ("one", "yes")]


def test_a_question_muse_settles_itself_is_removed_wherever_it_waits(
        world: dict[str, Path]) -> None:  # noqa: F811
    """R6. Red when a settlement removes the shown question instead of the one it names, leaves
    a settled one to be asked, or does not bring up the next."""

    names = ("one", "two", "three", "four")
    lane = _Direct(world, "muse")

    def resolved(name: str) -> None:
        lane.take({"jsonrpc": "2.0", "method": "approval/resolved",
                   "params": {"sessionId": "s-1", "approvalId": name}})

    for name in names:
        lane.ask(name)
    lane.press("a")
    resolved("one")  # Muse's own word on the answer just given: "two" is the one shown now
    resolved("three")
    assert len(lane.notices) == 2
    resolved("two")
    assert len(lane.notices) == 3
    lane.press("a")
    assert _answers(lane.sent, *names) == [("one", "yes"), ("four", "yes")]
    resolved("four")
    assert lane.host.asking is None


OWN: dict[str, Any] = {}
CHILD = {"subagent": True}
OTHER = {"turn": "turn-2"}


@pytest.mark.parametrize("asked, still_open", [
    ({"one": OWN, "two": OWN}, ()),
    ({"one": OWN, "two": CHILD, "three": OWN, "four": OTHER}, ("two", "four")),
    ({"one": CHILD, "two": OWN, "three": OTHER}, ("one", "three")),
    ({"one": {"offered": ("never", "always", "yes", "abort")}}, ()),
], ids=["all-its-own", "its-own-shown", "a-subagents-shown", "abort-is-the-only-once"])
def test_a_turns_end_refuses_its_own_questions_and_leaves_the_others_open(
        world: dict[str, Path], asked: dict[str, dict[str, Any]],  # noqa: F811
        still_open: tuple[str, ...]) -> None:
    """T1-T4. Red when a question of the ended turn, shown or waiting, gets no refusal, two, or a
    lasting one, or can still be approved; when a subagent's or another turn's is refused, lost,
    out of order or not shown; or when the turn's end names an open question and none is, or
    does not and one is."""

    lane = _Direct(world, "muse")
    for name, request in asked.items():
        lane.ask(name, **request)
    lane.end_turn()
    refused = [(name, "abort" if "offered" in request else "no")
               for name, request in asked.items() if name not in still_open]
    assert sorted(_answers(lane.sent, *asked)) == sorted(refused)
    [stop] = lane.stops
    assert ("permission_prompt" in stop.values()) == bool(still_open)
    for name in still_open:
        assert name in lane.question()
        lane.press("a")
    lane.press("a")  # nothing is left for it to answer
    assert _answers(lane.sent, *asked)[len(refused):] == [(name, "yes") for name in still_open]


def test_a_turns_end_refuses_a_question_that_waits_again_after_muse_refused_its_approval(
        world: dict[str, Path]) -> None:  # noqa: F811
    """T1, T3, T5. Red when the question is taken for answered because an approval was once sent
    for it, so that the turn's end leaves it open, shows it or sends no refusal for it; when
    either question gets two refusals; or when `a` still approves one afterwards."""

    lane = _Direct(world, "muse")
    lane.ask("one")
    lane.ask("two")
    lane.press("a")
    [decision] = lane.host.decided
    lane.host.decision_answered({"id": decision, "error": {"code": -32603}})
    assert "two" in lane.question()  # still the one shown; "one" waits behind it
    lane.end_turn()
    lane.press("a")
    approved, *refused = _answers(lane.sent, "one", "two")
    assert approved == ("one", "yes")
    assert sorted(refused) == [("one", "no"), ("two", "no")]
    assert lane.host.asking is None and not lane.host.waiting


@pytest.mark.parametrize("before, late, answered, steps", [
    (None, OWN, ["no"], [0]),
    ("a", {"step": 1}, ["yes", "no"], [0, 1]),
    (None, CHILD, [], []),
], ids=["a-new-one", "the-next-step", "a-subagents"])
def test_a_question_that_arrives_after_its_turn_has_ended_is_refused_and_never_shown(
        world: dict[str, Path], before: str | None, late: dict[str, Any],  # noqa: F811
        answered: list[str], steps: list[int]) -> None:
    """T5, T2. Red when such a question or step is shown or left without a refusal of its own, or
    when a subagent's late question is refused instead of shown."""

    lane = _Direct(world, "muse")
    if before:
        lane.ask("one")
        lane.press(before)
    lane.end_turn()
    shown = len(lane.notices)
    lane.ask("one", **late)
    assert len(lane.notices) - shown == (late is CHILD)
    assert _answers(lane.sent, "one") == [("one", choice) for choice in answered]
    assert _steps(lane.sent) == steps


@pytest.mark.parametrize("late", [False, True], ids=["open-at-the-end", "arrives-after-it"])
def test_a_question_of_an_ended_turn_with_no_once_only_refusal_is_dropped_and_said(
        world: dict[str, Path], late: bool) -> None:  # noqa: F811
    """T6. Red when it is answered, with a lasting refusal too, or stays open, shown or waiting;
    or when the window says no more of it than of a question that was refused, or than `d` brings
    up on such a question while its turn still runs."""

    def rows(lane: _Direct, before: int) -> set[str]:
        return {row for row in "\n".join(lane.shown[before:]).splitlines() if row.strip()}

    def said_of(*offered: str) -> tuple[_Direct, set[str]]:
        lane = _Direct(world, "muse")
        if late:
            lane.end_turn()
        before = len(lane.shown)
        lane.ask("one", offered=offered)
        if not late:
            before = len(lane.shown)
            lane.end_turn()
        return lane, rows(lane, before)

    live = _Direct(world, "muse")
    live.ask("one", offered=("yes", "never"))
    before = len(live.shown)
    live.press("d")
    _, usual = said_of(*CHOICES)
    lane, said = said_of("yes", "never")
    assert said - usual - rows(live, before), said
    assert lane.host.asking is None and not lane.host.waiting
    lane.press("a")
    assert _answers(lane.sent, "one") == []


def test_a_turns_end_is_reported_though_muses_server_is_gone(
        world: dict[str, Path]) -> None:  # noqa: F811
    """T7. Red when a refusal that cannot be written keeps the turn's end from being reported.
    The pipe is the double: it fails as one whose reader has gone does."""

    lane = _Direct(world, "muse")
    lane.ask("one")
    lane.ask("two")

    def gone(*_: Any) -> None:
        raise BrokenPipeError

    lane.host.write = lane.host.request = gone
    lane.end_turn()
    assert len(lane.stops) == 1
