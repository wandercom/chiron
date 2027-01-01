"""A coordinator at its provider's usage limit can be handed to the next best model.

Real tmux, real processes and the real start command run stub CLIs: nothing reaches a provider.
"""

import json
import os
import shutil
import subprocess
import sys
import time

import pytest

from factory_runtime.storage import run_storage_lock
from harness import lane_watchdog, next_best, run_lifecycle, run_record, seat_takeover

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")
LIMIT = "You've hit your usage limit. Upgrade to Pro or try again at 7:10 AM."


@pytest.fixture
def run(tmp_path, monkeypatch):
    repository = tmp_path / "source"
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm",
                    "base"], check=True)
    binary = tmp_path / "bin"
    binary.mkdir()
    for name, says in (("codex", f"■ {LIMIT}"), ("agy", "reading the run")):
        path = binary / name
        path.write_text(f"#!{sys.executable}\nimport sys, time\n"
                        "if {'--version', '--help'} & set(sys.argv): raise SystemExit(1)\n"
                        f"import os, subprocess\nif os.path.exists({str(tmp_path / 'child')!r}):\n"
                        # Detached, and deaf to a polite request.
                        " subprocess.Popen([sys.executable, '-c', 'import signal, time; signal."
                        "signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],"
                        " start_new_session=True)\n"
                        f"print({says!r}, flush=True)\ntime.sleep(300)\n")
        path.chmod(0o755)
    (tmp_path / "home").mkdir()
    config = tmp_path / "config.toml"
    for key in list(os.environ):
        if key.startswith(("FACTORY_", "TMUX")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", f"{binary}:{os.environ['PATH']}")
    monkeypatch.setenv("FACTORY_CONFIG", str(config))
    monkeypatch.setattr(next_best, "CONFIRM_S", 0.0)
    real = subprocess.Popen
    # These tests take the host watcher's checks one at a time; the run's own is not started.
    monkeypatch.setattr(subprocess, "Popen", lambda argv, *args, **options: real(
        ["true"] if "harness.run_lifecycle" in argv else argv, *args, **options))
    roots = []

    def start(text: str):
        config.write_text("[roles.validator]\nagent = 'codex'\n"
                          "[roles.orchestrator]\nagent = 'codex'\n" + text)
        root = run_record.create(tmp_path / "runs", "limits", repository, b"Do the task.\n")
        roots.append(root)
        run_record.start(root.parent, root.name)
        doc = run_record.load(root.parent, root.name)[1]
        for role in next_best.COORDINATORS:
            wait(lambda role=role: LIMIT in screen(doc, root, role))
        return root, doc

    yield start
    for root in roots:
        run_lifecycle._tmux(run_record.load(root.parent, root.name)[1], "kill-server")


def wait(true, seconds=15):
    deadline = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < deadline
        time.sleep(0.1)


def screen(doc, root, role):
    return run_lifecycle._tmux(doc, "capture-pane", "-pJ", "-t", f"={root.name}:={role}").stdout


def worker(root, role):
    return json.loads((root / f"{role}-process.json").read_text())["worker"]


def alive(identity):
    return seat_takeover._living(lane_watchdog.process_snapshot(), identity)


def children(identity):
    return [{"pid": row["pid"], "started": row["started"]}
            for row in lane_watchdog.process_snapshot().values() if row["ppid"] == identity["pid"]]


def inbox(root, role):
    return (root / role / "inbox.jsonl").read_text()


class Watcher:
    """The run's host watcher, one check at a time, and what a restarted one would know."""

    def __init__(self, root, doc):
        self.root, self.doc = root, doc
        self.limits, self.state = {}, {"exits": 0}

    def check(self, times=1):
        phase = ""
        for _ in range(times):
            phase = run_lifecycle._limit_watch(
                self.root, self.doc, False, self.limits, self.state)
        return phase

    def confirmed(self):
        """Past the checks that see a limit stand and tell it."""
        self.check(3)
        return self


def phase(root):
    return seat_takeover.handoff(root).get("phase")


def ask(root, doc, role="orchestrator", by="validator"):
    return seat_takeover.ask(root, doc, role, by)


AGY = "[[next_best]]\nagent = 'agy'\n"


def test_a_coordinators_possible_limit_is_told_and_its_seat_is_kept(run):
    root, doc = run(AGY)
    before = {role: worker(root, role) for role in next_best.COORDINATORS}
    Watcher(root, doc).check(5)
    assert next_best.seats(root) == {} and all(map(alive, before.values()))
    for reader in next_best.COORDINATORS:
        assert inbox(root, reader).count("FACTORY_SEAT_LIMIT") == 2  # one for each seat
        assert "hand-on" in inbox(root, reader)


def test_both_coordinators_can_be_handed_to_one_model_and_the_run_goes_on(run):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    for role, other in (("orchestrator", "validator"), ("validator", "orchestrator")):
        before = worker(root, role)
        ask(root, doc, role, other)
        assert alive(before)  # the request alone ends nothing
        assert watcher.check() == "done"
        assert not alive(before) and alive(worker(root, role))
        wait(lambda role=role: "reading the run" in screen(doc, root, role))
        assert "agy now holds" in inbox(root, other)
        watcher.confirmed()
    assert [row["agent"] for row in next_best.used_up(root)] == ["codex"]
    # A later start of the run comes back on what took over, not on the used-up choice.
    assert run_record._coordinator_choices(root)["validator"]["agent"] == "agy"
    assert run_lifecycle.check_validator_mode(root, "agy")


def test_the_command_a_coordinator_is_told_puts_the_request_on_record(run):
    root, doc = run(AGY)
    Watcher(root, doc).confirmed()
    asked = subprocess.run(
        [sys.executable, run_record.__file__, "hand-on", "--runs", str(root.parent), "--run",
         root.name, "--slot", "orchestrator", "--from", "validator"],
        capture_output=True, text=True)
    assert asked.returncode == 0, asked.stderr
    assert phase(root) == "asked" and seat_takeover.handoff(root)["by"] == "validator"


def test_a_seat_that_works_again_keeps_its_role(run, monkeypatch):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    before = worker(root, "orchestrator")
    ask(root, doc)
    real = run_lifecycle._seat_screen
    monkeypatch.setattr(run_lifecycle, "_seat_screen", lambda *args: (
        (seen := real(*args)) and (seen[0], seen[1].rstrip() + "\nReading both inboxes\n")))
    assert watcher.check() == "refused"
    assert alive(before) and next_best.seats(root) == {} and next_best.used_up(root) == []
    assert "keeps its seat" in inbox(root, "validator")


def test_a_request_never_counts_for_a_limit_that_comes_after_a_gap(run, monkeypatch):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    before, seen = worker(root, "orchestrator"), run_lifecycle._seat_screen
    told = inbox(root, "validator").count("FACTORY_SEAT_LIMIT")
    ask(root, doc)
    monkeypatch.setattr(run_lifecycle, "_seat_screen", lambda *args: None)
    assert watcher.check() == "refused"
    with pytest.raises(ValueError, match="does not see"):
        ask(root, doc)  # nothing is confirmed while the seat cannot be read
    monkeypatch.setattr(run_lifecycle, "_seat_screen", seen)
    watcher.check(5)
    assert alive(before) and next_best.seats(root) == {} and phase(root) == "refused"
    # The limit that stands now is told again for each seat the gap covered, with a request
    # waiting or none, and takes a request of its own.
    assert inbox(root, "validator").count("FACTORY_SEAT_LIMIT") == told + 2
    ask(root, doc)
    assert watcher.check() == "done" and not alive(before)


def test_a_watcher_that_is_new_never_acts_on_what_an_earlier_one_confirmed(run):
    root, doc = run(AGY)
    Watcher(root, doc).confirmed()
    before = worker(root, "orchestrator")
    ask(root, doc)
    after = Watcher(root, doc)
    assert after.check() == "refused"
    after.check(3)
    assert alive(before) and next_best.used_up(root) == []


def test_a_limit_nobody_confirmed_cannot_be_named(run):
    root, doc = run(AGY)
    with pytest.raises(ValueError, match="does not see"):
        ask(root, doc)
    assert phase(root) is None and alive(worker(root, "orchestrator"))


def test_a_request_for_an_earlier_session_never_touches_the_one_after_it(run):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    ask(root, doc)
    row = seat_takeover.handoff(root)
    row["worker"] = {**row["worker"], "started": "earlier"}
    run_lifecycle.store(root / seat_takeover.HANDOFF, row)
    assert watcher.check() == "refused" and alive(worker(root, "orchestrator"))


def test_a_run_another_operation_holds_is_left_for_the_next_check(run):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    before = worker(root, "orchestrator")
    ask(root, doc)
    with run_storage_lock(root), pytest.raises(BlockingIOError):
        watcher.check()
    assert alive(before) and watcher.check() == "done"


@pytest.mark.parametrize("config", ["", "[[next_best]]\nagent = 'muse'\n"],
                         ids=["none-listed", "not-installed"])
def test_a_seat_waits_and_says_so_when_no_other_model_can_take_it(run, config):
    root, doc = run(config)
    Watcher(root, doc).check(5)
    assert inbox(root, "validator").count("No other model is left") == 2
    with pytest.raises(ValueError, match="no other model"):
        ask(root, doc)
    assert alive(worker(root, "orchestrator"))


def test_a_choice_refused_at_the_last_look_leaves_the_seat_running(run, monkeypatch):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    before = worker(root, "orchestrator")
    ask(root, doc)
    monkeypatch.setattr(seat_takeover, "_refusal", lambda *args: "its model is not served")
    assert watcher.check() == "refused" and alive(before)
    assert "its model is not served" in inbox(root, "validator")


def test_approved_overage_keeps_the_seat_and_claims_no_charge(run):
    root, doc = run(AGY + "[overage]\napproved = ['codex']\n")
    before = {role: worker(root, role) for role in next_best.COORDINATORS}
    Watcher(root, doc).check(5)
    assert next_best.seats(root) == {} and all(map(alive, before.values()))
    assert inbox(root, "validator").count("approved for this model") == 2
    assert "seems to have used up" not in inbox(root, "validator")


class Ended(BaseException):
    """The watcher's process ended here."""


@pytest.mark.parametrize("boundary", ["stopping", "starting", "done"])
def test_a_watcher_that_ends_half_way_is_followed_by_one_that_finishes(
        run, monkeypatch, boundary):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    before = worker(root, "orchestrator")
    ask(root, doc)
    keep = seat_takeover._keep

    def ends(where, row, **changes):
        if changes.get("phase") == boundary and boundary == "done":
            raise Ended  # the seat was started and nobody wrote that down
        keep(where, row, **changes)
        if changes.get("phase") == boundary:
            raise Ended

    monkeypatch.setattr(seat_takeover, "_keep", ends)
    with pytest.raises(Ended):
        watcher.check()
    monkeypatch.setattr(seat_takeover, "_keep", keep)
    started = worker(root, "orchestrator")
    assert Watcher(root, doc).check() == "done"
    assert not alive(before) and alive(worker(root, "orchestrator"))
    if boundary == "done":
        assert worker(root, "orchestrator") == started  # never a second one
    assert next_best.seats(root)["orchestrator"]["agent"] == "agy"
    assert [row["agent"] for row in next_best.used_up(root)] == ["codex"]


def test_what_outlives_the_seats_own_process_is_gone_before_another_starts(
        run, tmp_path, monkeypatch):
    """The watcher ends right after the seat's own process was asked to, while a detached child
    of it goes on and takes no notice of the signal."""
    (tmp_path / "child").touch()
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    before = worker(root, "orchestrator")
    [child] = children(before)
    ask(root, doc)
    signalled, started = lane_watchdog.signal_identity, run_record._start_locked

    def ends(identity, *args):
        signalled(identity, *args)
        if identity["pid"] == before["pid"]:
            raise Ended

    def starts(*args):
        gone.append(not alive(before) and not alive(child))
        return started(*args)

    gone = []
    monkeypatch.setattr(seat_takeover, "ASK_S", 0.5)
    monkeypatch.setattr(run_record, "_start_locked", starts)
    monkeypatch.setattr(lane_watchdog, "signal_identity", ends)
    with pytest.raises(Ended):
        watcher.check()
    wait(lambda: not alive(before))
    assert alive(child) and child in seat_takeover.handoff(root)["processes"]
    monkeypatch.setattr(lane_watchdog, "signal_identity", signalled)
    assert Watcher(root, doc).check() == "done" and gone == [True]


def test_a_process_found_while_the_seat_ends_is_on_record_before_any_signal(run, monkeypatch):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    ask(root, doc)
    tree, late = lane_watchdog.process_tree, {"pid": 2**22 + 1, "started": "late"}
    monkeypatch.setattr(lane_watchdog, "process_tree", lambda table, known: [
        *tree(table, known), *([late] if phase(root) == "stopping" and late not in known else [])])

    def first(*args):
        assert late in seat_takeover.handoff(root)["processes"]
        raise Ended

    monkeypatch.setattr(lane_watchdog, "signal_identity", first)
    with pytest.raises(Ended):
        watcher.check()


def test_a_choice_that_does_not_start_gives_way_to_the_next(run, monkeypatch):
    root, doc = run("[[next_best]]\nagent = 'muse'\n" + AGY)
    watcher = Watcher(root, doc).confirmed()
    monkeypatch.setattr(seat_takeover, "following", lambda where, role, without: [
        one for one in ({"agent": "muse", "model": "", "effort": ""},
                        {"agent": "agy", "model": "", "effort": ""})
        if not any(next_best.same(one, row) for row in without)])
    monkeypatch.setattr(seat_takeover, "_refusal", lambda *args: "")
    ask(root, doc)
    assert watcher.check() == "done"
    assert [row["agent"] for row in seat_takeover.handoff(root)["failed"]] == ["muse"]
    assert next_best.seats(root)["orchestrator"]["agent"] == "agy"


def test_a_seat_nobody_can_start_is_reported_with_the_way_back(run, monkeypatch):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    ask(root, doc)
    notices = []
    monkeypatch.setattr(run_lifecycle, "_notify", notices.append)

    def fails(*args, **kwargs):
        raise run_record.SeatStartFailed("stub: it did not start")

    monkeypatch.setattr(run_record, "_start_locked", fails)
    assert watcher.check() == "unresolved"
    assert watcher.check() == ""  # it is given up once, not tried for ever
    assert "resume" in inbox(root, "validator") and "resume" in notices[0]


def test_a_seat_that_cannot_be_stopped_is_never_joined_by_a_second(run, monkeypatch):
    root, doc = run(AGY)
    watcher = Watcher(root, doc).confirmed()
    before = worker(root, "orchestrator")
    ask(root, doc)

    def stuck(*args):
        raise OSError("the orchestrator's processes did not end")

    monkeypatch.setattr(seat_takeover, "_stop", stuck)
    assert [watcher.check() for _ in range(seat_takeover.STOPS)][-1] == "unresolved"
    assert alive(before) and worker(root, "orchestrator") == before
    assert run_record._coordinator_choices(root)["orchestrator"]["agent"] == "codex"


def test_the_runs_watcher_does_not_retire_a_run_while_it_moves_the_validator(run):
    root, doc = run(AGY)
    Watcher(root, doc).confirmed()
    gone = {"pid": 2**22 + 1, "started": "earlier"}
    assert run_lifecycle._validator_terminal(root, False, gone, {}) is not None
    ask(root, doc, "validator", "orchestrator")
    assert run_lifecycle._validator_terminal(root, False, gone, {}) is None


def test_a_start_of_the_whole_run_ends_an_open_handoff(run):
    root, doc = run(AGY)
    Watcher(root, doc).confirmed()
    ask(root, doc)
    seat_takeover.supersede(root)
    assert phase(root) == "superseded" and Watcher(root, doc).check() == ""


def test_the_conversation_that_started_the_run_is_never_handed_on(run):
    root, doc = run(AGY)
    run_lifecycle.store(root / run_lifecycle.VALIDATOR_MODE, {"agent": "kickoff"})
    with pytest.raises(ValueError, match="person who owns it"):
        ask(root, doc, "validator", "orchestrator")
