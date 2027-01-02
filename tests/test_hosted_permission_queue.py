"""Every permission request a hosted agent makes gets its own answer.

Expected values come from rules R1-R7 of the agy-questions contract, revision 2, never from a run
of the host. The wire tests run the real wrapper and host in a pseudo-terminal, with the synthetic
provider of test_hosted_transport_contract.py; no model is called. The direct tests hand provider
frames to the host object as test_project_boundary.py does, so that arrival order is exact.
"""

from __future__ import annotations

import json
import os
import subprocess
import termios
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_hosted_transport_contract import FAKE, H, hosted, until  # noqa: F401
from tests.test_project_boundary import _host, world  # noqa: F401

CHOICES = ("yes", "no", "always")


def _permission(agent: str, name: str, *, session: str = "s-1", turn: str = "turn-1",
                tool: str = "bash", command: str | None = None,
                offered: tuple[str, ...] = CHOICES) -> dict[str, Any]:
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
             "always": ("approved", "localPersistent")}
    return {"jsonrpc": "2.0", "id": name, "method": "approval/request", "params": {
        "sessionId": session, "approvalId": name, "toolName": tool,
        "currentRequirementId": {"approvalId": name, "sourceIndex": 0},
        "rawArgs": json.dumps({"command": command}), "subject": {"kind": "command"},
        "turnId": turn, "itemId": f"item-{name}", "toolCallId": f"call-{name}",
        "availableChoices": [{"choiceId": c, "label": c, "decision": terms[c][0],
                              "scope": terms[c][1]} for c in offered]}}


def _answers(frames: list[dict[str, Any]], *names: str) -> list[tuple[str, str | None]]:
    """(request, choice) for each answer written to the provider, in order."""

    found = []
    for frame in frames:
        if frame.get("method") == "approval/decide" or "outcome" in (frame.get("result") or {}):
            text = json.dumps(frame)
            [name] = [n for n in names if f'"{n}"' in text]
            found.append((name, next((c for c in CHOICES if f'"{c}"' in text), None)))
    return found


# --- Over the wire: real wrapper, real host, real terminal keys -------------------------------


def _provider() -> str:
    """The synthetic provider, made to hold its turn and to send the frames the test hands it."""

    feed = '''
def send_feed():
    n = 0
    while True:
        path = folder / f"feed-{n}.json"
        if path.exists():
            frames = json.loads(path.read_text())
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
        # Muse answers at once and holds the turn open (hold-turn), as the original provider does.
        (prompted, '        if agent == "agy":\n            continue\n' + prompted),
        ('assert r["id"] == "permission-1" and ', "assert "),
        ('    if m == "initialize":\n',
         '    if m == "approval/decide":\n        answer(r, {})\n'
         '        settled = {"sessionId": sid, "approvalId": p.get("approvalId")}\n'
         '        notify("approval/resolved", settled)\n'
         '    elif m == "initialize":\n'),
    ):
        assert source.count(old) == 1, f"the synthetic provider changed: {old!r}"
        source = source.replace(old, new)
    return source


@pytest.fixture
def window(hosted):  # noqa: F811
    """A running hosted lane whose first turn is open, and the terminal a person sees it in."""

    lane = hosted
    executable = lane.folder / lane.agent
    executable.write_text(executable.read_text().splitlines()[0] + "\n" + _provider())
    (lane.folder / "hold-turn").touch()
    master, slave = os.openpty()
    child = subprocess.Popen(lane.command, cwd=lane.project, env=lane.env,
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

    def answers(*names: str) -> list[tuple[str, str | None]]:
        return _answers([r["wire_received"] for r in lane.rows() if "wire_received" in r], *names)

    def ask(name: str, **request: Any) -> dict[str, Any]:
        # Under the session the host really opened: for Muse the host chooses the id itself.
        prompt = prompts()[-1]
        return _permission(lane.agent, name, session=prompt["params"]["sessionId"],
                           turn=f"turn-{prompt['id']}", tool=name, **request)

    try:
        wait(prompts)
        if lane.agent == "muse":
            wait(lambda: any("turn_started" in r for r in lane.rows()))
        yield SimpleNamespace(
            lane=lane, agent=lane.agent, wait=wait, prompts=prompts, feed=feed, shown=shown,
            wait_shown=wait_shown, answers=answers, press=lambda keys: os.write(master, keys),
            ask=ask)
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
    window.press(b"d")
    window.wait(lambda: len(window.answers(*names)) == 2)
    assert window.answers(*names) == [("first-question", "yes"), ("second-question", "no")]


@pytest.mark.parametrize("hosted", ["agy"], indirect=True)
def test_a_double_press_does_not_answer_the_question_behind(window) -> None:
    """R3. Red when the second key of one read allows a question nobody has seen."""

    names = ("first-question", "second-question")
    window.feed(*(window.ask(name) for name in names))
    window.wait_shown("first-question")
    window.press(b"aa")
    window.wait_shown("second-question")
    window.press(b"d")
    window.wait(lambda: len(window.answers(*names)) == 2)
    assert window.answers(*names) == [("first-question", "yes"), ("second-question", "no")]


@pytest.mark.parametrize("hosted", ["muse"], indirect=True)
def test_a_double_press_that_sets_a_question_aside_does_not_refuse_the_next(window) -> None:
    """R3 with R5. Red when setting a question aside leaves its read's second key live."""

    names = ("first-question", "second-question")
    window.feed(window.ask("first-question", offered=("yes",)), window.ask("second-question"))
    window.wait_shown("first-question")
    window.press(b"dd")
    window.wait_shown("second-question")
    window.press(b"a")
    window.wait(lambda: window.answers(*names))
    assert window.answers(*names) == [("second-question", "yes")]


@pytest.mark.parametrize("hosted", ["agy"], indirect=True)
def test_questions_left_from_an_ended_turn_are_dropped(window) -> None:
    """R7. Red when a leftover question is shown, or takes the key, in a later turn."""

    names = ("first-question", "second-question", "later-question")
    window.feed(*(window.ask(name) for name in names[:2]))
    window.wait_shown("first-question")
    window.feed({"jsonrpc": "2.0", "id": window.prompts()[0]["id"],
                 "result": {"stopReason": "end_turn"}})
    message = window.lane.plan("the next turn")

    def next_turn_open() -> bool:
        window.lane.send(message)  # asked again while the lane is busy; never given twice
        return len(window.prompts()) == 2

    window.wait(next_turn_open)
    window.feed(window.ask("later-question"))
    window.wait_shown("later-question")
    window.press(b"a")
    window.wait(lambda: ("later-question", "yes") in window.answers(*names))
    assert [a for a in window.answers(*names) if a[1] in {"yes", "always"}] == [
        ("later-question", "yes")]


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
        self.host.say = self.shown.append
        self.host.report = lambda event, **fields: self.notices.append((event, fields))

    def take(self, frame: dict[str, Any]) -> None:
        take = self.host.take_acp if self.agent == "agy" else self.host.take_msp
        take(frame, frame["method"], frame["params"])

    def question(self) -> str:
        """The last question's own text, without what was said of the request on its arrival."""

        _, mark, text = "\n".join(self.shown).rpartition("[asking the operator]")
        assert mark, self.shown
        return text

    def ask(self, name: str, **request: Any) -> None:
        self.take(_permission(self.agent, name, **request))


AGENTS = pytest.mark.parametrize("agent", ["agy", "muse"])


@AGENTS
def test_waiting_questions_are_shown_one_at_a_time_as_a_first_one_is(
        world: dict[str, Path], agent: str) -> None:  # noqa: F811
    """R1, R2. The oracle for "the same way" is the same request asked with nothing before it.
    Red when order is lost, a question is shown early, silently or not at all, or a key that
    finds no question still answers one."""

    names = ("one", "two", "three")
    lane = _Direct(world, agent)
    for name in names:
        lane.ask(name)
    for count, name in enumerate(names, start=1):
        alone = _Direct(world, agent)
        alone.ask(name)
        assert alone.shown and "permission_prompt" in json.dumps(alone.notices)
        assert lane.shown[-len(alone.shown):] == alone.shown
        assert len(lane.notices) == count and lane.notices[-1:] == alone.notices
        lane.host.decide("a")
        assert _answers(lane.sent, *names) == [(n, "yes") for n in names[:count]]
    lane.host.decide("a")
    assert len(_answers(lane.sent, *names)) == 3


@AGENTS
def test_an_outside_request_is_refused_while_another_question_waits(
        world: dict[str, Path], agent: str) -> None:  # noqa: F811
    """R4. Red when the refusal waits its turn, or changes or answers the question shown."""

    lane = _Direct(world, agent)
    lane.ask("waiting")
    lane.ask("outside", command=f"cat {world['outside'] / 'secret.txt'}")
    assert _answers(lane.sent, "waiting", "outside") == [("outside", "no")]
    assert len(lane.notices) == 1
    lane.host.decide("a")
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
    lane.host.decide("a")
    assert len(lane.notices) == 2 and lane.question() == alone.question()
    lane.host.decide("a")
    assert _answers(lane.sent, *names) == [("one", "yes")] and len(lane.notices) == 2
    lane.host.decide("d")
    assert _answers(lane.sent, *names) == [("one", "yes")] and len(lane.notices) == 3
    lane.host.decide("a")
    assert _answers(lane.sent, *names) == [("one", "yes"), ("three", "yes")]
    assert len(lane.notices) == 4 and lane.question() == alone.question()
    for key in "da":  # nothing else waits: it stays, and still cannot be allowed
        lane.host.decide(key)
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
    lane.host.decide("d")
    assert _answers(lane.sent, *names) == []
    for _ in names:
        lane.host.decide("a")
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
    lane.host.decide("a")
    resolved("one")  # Muse's own word on the answer just given: "two" is the one shown now
    resolved("three")
    assert len(lane.notices) == 2
    resolved("two")
    assert len(lane.notices) == 3
    lane.host.decide("a")
    assert _answers(lane.sent, *names) == [("one", "yes"), ("four", "yes")]
    resolved("four")
    assert lane.host.asking is None
