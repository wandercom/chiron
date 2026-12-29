"""What a late review of the keeper found: doubt read as proof, and commands that mislead.

Invariant: the keeper reports a run stopped, a task its own or a job explained only when it
can show it, and says so when it cannot. Real: the keeper, both work sources, git, the file
system, and where a test names tmux also tmux, the watcher and the seats' processes. Doubles:
the run driver elsewhere, and the clock.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from harness import (
    keeper_cli,
    keeper_driver,
    keeper_prepare,
    keeper_source,
    lane_watchdog,
    run_lifecycle,
)
from harness import keeper_settings as defaults
from harness.keeper import (
    FactoryDriver,
    FileSource,
    PullRequest,
    Refused,
    ReleasePending,
    SourceUnavailable,
)
from tests.keeper_support import FAULT_MARKER, SwitchableSource, World
from tests.test_keeper_synedrion import offer, service, source  # noqa: F401
from tests.test_run_lifecycle import busy, wait_until  # noqa: F401


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path, worker="mac-1")


# -- a stop is reported only once nothing of the run is left --------------------------------
def _orphaned(busy):  # noqa: F811
    """The run's tmux server is gone, and its seats ignored the hang-up."""
    server = run_lifecycle._tmux(busy.doc, "list-sessions", "-F", "#{pid}").stdout.strip()
    os.kill(int(server), signal.SIGKILL)
    wait_until(lambda: "no server" in run_lifecycle._tmux(busy.doc, "list-sessions").stderr)
    assert busy.left()


def test_seats_that_outlive_tmux_and_the_watcher_are_found_and_stopped(busy):  # noqa: F811
    keeper_prepare.lease_path(busy.root).parent.mkdir()
    keeper_prepare.set_stop_at(busy.root, 10**12)
    watcher = subprocess.Popen(
        [sys.executable, "-m", "harness.run_lifecycle", str(busy.root)],
        cwd=Path(__file__).resolve().parents[1], stderr=subprocess.DEVNULL)
    try:
        wait_until(lambda: keeper_prepare.remembered(busy.root))
    finally:
        watcher.kill()
        watcher.wait()
    _orphaned(busy)
    FactoryDriver(busy.root.parent.parent).stop("busy")
    assert busy.verified() and not busy.left()


def test_a_seats_own_receipt_is_enough_to_find_it(busy):  # noqa: F811
    pane = run_lifecycle._tmux(busy.doc, "list-panes", "-s", "-F", "#{pane_pid}").stdout
    seat = lane_watchdog.process_snapshot()[int(pane)]
    (busy.root / "tmux-lanes").mkdir()
    (busy.root / "tmux-lanes/coder-process.json").write_text(json.dumps(
        {"worker": {"pid": seat["pid"], "started": seat["started"]}, "wrapper": None}))
    _orphaned(busy)
    run_lifecycle.stop_unfinished(busy.root, busy.doc)
    assert busy.verified() and not busy.left()


def test_a_deleted_run_record_does_not_show_that_the_run_stopped(busy):  # noqa: F811
    keeper_prepare.lease_path(busy.root).parent.mkdir()
    driver = FactoryDriver(busy.root.parent.parent)
    pane = run_lifecycle._tmux(busy.doc, "list-panes", "-s", "-F", "#{pane_pid}").stdout
    seat = lane_watchdog.process_snapshot()[int(pane)]
    keeper_prepare.remember(busy.root, [{"pid": seat["pid"], "started": seat["started"]}])
    shutil.rmtree(busy.root)
    with pytest.raises(ValueError, match="not its processes"):
        driver.stop("busy")
    os.kill(seat["pid"], signal.SIGKILL)
    wait_until(lambda: seat["pid"] not in lane_watchdog.process_snapshot())
    driver.stop("busy")


def test_a_receipt_speaks_for_a_run_whose_record_is_gone(busy):  # noqa: F811
    """Its own seats' receipts count, and without any the run cannot be called stopped."""
    driver = FactoryDriver(busy.root.parent.parent)
    keeper_prepare.remember(busy.root, [])
    (busy.root / defaults.RECORD).unlink()
    with pytest.raises(ValueError, match="nothing shows what it ran"):
        driver.stop("busy")
    pane = run_lifecycle._tmux(busy.doc, "list-panes", "-s", "-F", "#{pane_pid}").stdout
    seat = lane_watchdog.process_snapshot()[int(pane)]
    (busy.root / "coder-process.json").write_text(json.dumps(
        {"worker": {"pid": seat["pid"], "started": seat["started"]}, "wrapper": None}))
    with pytest.raises(ValueError, match="not its processes"):
        driver.stop("busy")
    assert busy.left()


def test_a_note_of_the_processes_that_could_not_be_written_is_written_later(
        busy, monkeypatch):  # noqa: F811
    keeper_prepare.lease_path(busy.root).parent.mkdir()
    keeper_prepare.set_stop_at(busy.root, 10**12)
    write, tries = keeper_prepare.remember, []

    def full(root, processes):
        tries.append(processes)
        if len(tries) == 1:
            raise OSError("no space left")
        write(root, processes)

    monkeypatch.setattr(keeper_prepare, "remember", full)
    run_lifecycle.watch(busy.root, interval=0.05)
    assert len(tries) > 1 and keeper_prepare.remembered(busy.root)


def test_a_stop_signals_by_a_look_taken_after_tmux_answered(busy, monkeypatch):  # noqa: F811
    """Catches a process number that ended and was given to another program meanwhile."""
    order = []
    look, tmux = run_lifecycle._processes, run_lifecycle._tmux
    signalled = lane_watchdog.signal_identity
    monkeypatch.setattr(run_lifecycle, "_processes", lambda: order.append("look") or look())
    monkeypatch.setattr(run_lifecycle, "_tmux",
                        lambda *args: order.append("tmux") or tmux(*args))
    monkeypatch.setattr(lane_watchdog, "signal_identity",
                        lambda *a, **k: order.append("signal") or signalled(*a, **k))
    run_lifecycle.stop_unfinished(busy.root, busy.doc)
    before = [order[i - 1] for i, step in enumerate(order) if step == "signal"]
    assert before and "tmux" not in before


def test_a_process_table_that_cannot_be_read_does_not_end_the_watcher(monkeypatch):
    """The watcher goes on after an OSError, and ends at anything it does not know."""
    monkeypatch.setattr(lane_watchdog, "process_snapshot", lambda: None)
    with pytest.raises(OSError, match="cannot verify"):
        run_lifecycle._processes()


def test_a_run_is_restarted_only_after_a_look_for_what_is_left_of_it(world):
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    world.driver.kill("alpha")
    world.driver.faults.add(("stop", "alpha"))
    keeper.tick()
    assert world.driver.resumed == []
    world.driver.faults.clear()
    keeper.tick()
    assert (world.driver.confirmed, world.driver.resumed) == (["alpha"], ["alpha"])


# -- only this keeper's own runs, and only the ledger they came from ------------------------
def test_an_old_hold_does_not_make_somebody_elses_run_the_keepers(world):
    world.add_task("t1", "alpha")
    root = world.home / "runs/alpha"
    root.mkdir(parents=True)
    (root / defaults.RECORD).write_text(json.dumps({"repository": str(world.repo)}))
    hold = keeper_prepare.hold_path(root)
    hold.parent.mkdir()
    hold.write_text('{"state": "accepted"}')
    world.keeper().tick()
    assert (world.driver.start_attempts, world.driver.stopped) == ([], [])
    assert hold.read_text() == '{"state": "accepted"}'
    [refused] = world.events("start-refused")
    assert refused["detail"]["reason"] == "name-in-use"


def test_a_keeper_with_open_runs_does_not_report_them_to_another_ledger(world):
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    world.driver.finish("alpha")
    elsewhere = world.root / "other.json"
    shutil.copy(world.tasks_path, elsewhere)
    other = world.keeper(source=FileSource(elsewhere, clock=world.clock))
    for act in (other.tick, lambda: other.stop("alpha")):
        with pytest.raises(Refused, match="another-source"):
            act()
    assert FileSource(elsewhere).ready() != []
    keeper.tick()
    assert world.events("finished")
    other.tick()


def _switch(world, home, *options):
    other = world.root / "other.json"
    shutil.copy(world.tasks_path, other)
    return keeper_cli.main(["run", "--tasks", str(other), "--home", str(home), "--once",
                            "--allow-temporary-home", *options])


@pytest.mark.parametrize("legacy", [False, True])
def test_a_refused_switch_leaves_the_home_with_the_ledger_it_had(world, legacy):
    """A home from before sources had names shows only the file it was started with."""
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    keeper.use(tasks=str(world.tasks_path.resolve()), synedrion=None)
    keeper.tick()
    state = world.home / defaults.STATE
    if legacy:
        old = json.loads(state.read_text())
        del old["source"]
        state.write_text(json.dumps(old))
    before = json.loads(state.read_text())
    assert _switch(world, world.home) == 77
    assert json.loads(state.read_text()) == before
    keeper.use(tasks=str(world.tasks_path.resolve()), synedrion=None)
    keeper.stop("alpha")
    assert _switch(world, world.home) == 0


def test_an_owed_release_whose_run_still_works_is_not_called_stopped(world):
    """An older keeper noted the owed release without noting that it saw the run end."""
    world.add_task("t1", "alpha")
    switch = SwitchableSource(world.source())
    keeper = world.keeper(source=switch)
    keeper.tick()
    switch.reachable = False
    with pytest.raises(ReleasePending):
        keeper.stop("alpha")
    state = world.home / defaults.STATE
    old = json.loads(state.read_text())
    del old["runs"]["alpha"]["stopped"]
    state.write_text(json.dumps(old))
    switch.reachable = True
    world.driver.faults.add(("stop", "alpha"))
    with pytest.raises(RuntimeError, match="could not stop"):
        keeper.stop("alpha")
    assert world.holder("t1") == world.worker


# -- the operator's word --------------------------------------------------------------------
def test_a_run_that_has_said_nothing_cannot_be_accepted(world, monkeypatch):
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    keeper.tick()
    root = world.home / "runs/alpha"
    keeper.driver = FactoryDriver(world.home)
    with pytest.raises(Refused, match="not-explained"):
        keeper.accept("alpha", by="owner", source="talk")
    assert keeper_prepare.hold_state(root) == "held"
    monkeypatch.setattr(keeper.driver, "deliver", lambda *_: None)
    (root / defaults.VALIDATOR_EVENTS).write_text('{"event": "Stop"}\n')
    keeper.accept("alpha", by="owner", source="talk")
    assert keeper_prepare.hold_state(root) == "accepted"


def test_a_lost_hold_still_holds_the_authors_of_a_claimed_run(world):
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    keeper.tick()
    root = world.home / "runs/alpha"
    keeper_prepare.hold_path(root).unlink()
    assert keeper_prepare.hold_state(root) == "held"
    keeper.stop("alpha")
    assert keeper_prepare.hold_state(root) == "none", "what is left of it is the operator's own"


def test_a_stop_says_so_when_the_task_stays_claimed_and_can_be_repeated(world, monkeypatch, capsys):
    world.add_task("t1", "alpha")
    switch = SwitchableSource(world.source())
    keeper = world.keeper(source=switch)
    keeper.tick()
    switch.reachable = False
    for _ in range(2):
        with pytest.raises(ReleasePending):
            keeper.stop("alpha")
    assert not world.driver.runs["alpha"].alive
    switch.reachable = True
    keeper.stop("alpha")
    assert world.holder("t1") is None

    monkeypatch.setattr(keeper_cli, "_command", lambda _args: (_ for _ in ()).throw(ReleasePending))
    assert keeper_cli.main(["stop", "alpha"]) == 75
    assert "stays claimed" in capsys.readouterr().err


def test_a_pass_starts_nothing_more_while_a_stop_or_pause_waits(world):
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper()
    held = []

    def asks():
        stream = (world.home / defaults.WAITING_LOCK).open("a")
        fcntl.flock(stream, fcntl.LOCK_SH)
        held.append(stream)

    world.driver.meanwhile["alpha"] = asks
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]
    held.pop().close()
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "beta"]


# -- what is approved is what is started ----------------------------------------------------
def test_an_approval_withdrawn_during_a_slow_clone_starts_nothing(world, monkeypatch):
    entry = world.add_task("t1", "alpha")
    prepare = keeper_prepare.prepare

    def slow(*args):
        made = prepare(*args)
        entry["approval"] = None
        world.write_tasks()
        return made

    monkeypatch.setattr("harness.keeper.prepare", slow)
    world.keeper().tick()
    assert world.driver.start_attempts == []
    assert world.source().holder("t1") is None
    [refused] = world.events("start-refused")
    assert refused["detail"]["reason"] == "offer-changed"


@pytest.mark.parametrize("missing", ["by", "at", "source"])
def test_an_approval_names_who_when_and_where(world, missing):
    world.add_task("t1", "alpha", approval={
        "by": "owner", "at": "2026-12-28T20:48:00Z", "source": "talk", missing: " "})
    world.keeper().tick()
    [refused] = world.events("start-refused")
    assert (refused["detail"]["reason"], world.driver.start_attempts) == ("no-approval", [])


@pytest.mark.parametrize("field", ["repo", "handover"])
def test_a_path_that_depends_on_where_the_keeper_was_started_is_refused(world, field, monkeypatch):
    entry = world.add_task("t1", "alpha")
    monkeypatch.chdir(world.root)
    if field == "repo":
        entry["repo"] = os.path.relpath(entry["repo"])
    else:
        entry["handover"]["dir"] = os.path.relpath(entry["handover"]["dir"])
    world.write_tasks()
    world.keeper().tick()
    [refused] = world.events("start-refused")
    assert (refused["detail"]["reason"], world.driver.start_attempts) == ("relative-path", [])


def test_the_validator_is_told_the_title_and_the_goal(world):
    world.add_task("t1", "alpha")
    world.keeper().tick()
    assert world.driver.started[0].task_text.startswith("Task: Build alpha\nGoal: g1\n")


def test_a_restart_does_not_go_on_from_a_handover_that_was_changed(world):
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    (world.home / "handover/alpha/2-spec.md").write_text("something else")
    world.driver.kill("alpha")
    keeper.tick()
    assert world.driver.resumed == [] and world.source().holder("t1") is None
    [failure] = world.events("failure")
    assert "handover" in failure["detail"]["note"]


# -- failures end, and are told -------------------------------------------------------------
def test_a_run_that_can_never_be_started_again_gives_its_task_back(world):
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    world.driver.kill("alpha")
    world.driver.faults.add(("resume", "alpha"))
    for _ in range(defaults.START_TRIES - 1):
        keeper.tick()
    assert world.holder("t1") == world.worker
    keeper.tick()
    assert world.holder("t1") is None and world.events("failure")


@pytest.mark.parametrize("cause", ["resume", "handover"])
def test_a_run_given_up_on_with_an_open_pull_request_waits_for_its_review(world, cause):
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    url = "https://example.invalid/pull/1"
    world.driver.pulls["alpha"] = PullRequest(url, "0" * 40, "OPEN", True)
    if cause == "handover":
        (world.home / "handover/alpha/2-spec.md").write_text("something else")
    world.driver.kill("alpha")
    world.driver.faults.add(("resume", "alpha"))
    for _ in range(defaults.START_TRIES):
        keeper.tick()
    assert world.run(keeper, "alpha")["state"] == "review"
    assert world.holder("t1") == world.worker and world.events("failure") == []


def test_a_sign_in_is_waited_for_however_long_it_takes(world):
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    world.start_working(keeper, "alpha")
    world.driver.kill("alpha")
    world.driver.sign_in_needed = True
    for _ in range(defaults.START_TRIES * 2):
        keeper.tick()
    world.driver.sign_in_needed = False
    keeper.tick()
    assert world.driver.resumed == ["alpha"] and world.events("failure") == []


def test_a_pass_that_cannot_schedule_says_so_in_the_event_log(world):
    keeper = world.keeper()
    keeper.disk_free = lambda _: (_ for _ in ()).throw(RuntimeError(FAULT_MARKER))
    keeper.tick()
    keeper.tick()
    [error] = world.events("keeper-error")
    assert error["detail"] == {"where": "schedule", "error": "RuntimeError"}
    keeper.disk_free = lambda _: 2**40
    keeper.tick()
    assert json.loads((world.home / "keeper.json").read_text())["errors"] == []


# -- the work sources -----------------------------------------------------------------------
def test_a_lost_claims_file_is_not_an_empty_one(world):
    world.add_task("t1", "alpha")
    assert world.ready_ids() == ["t1"], "no claim was ever written, so there is none to miss"
    world.source().claim("t1", "mac-2", branch="b", lease_seconds=600)
    world.tasks_path.with_name("tasks.json.claims").unlink()
    with pytest.raises(SourceUnavailable) as lost:
        world.source().ready()
    assert lost.value.cause == "claims-unreadable"


def test_a_claims_file_from_before_this_check_is_missed_too(world):
    world.add_task("t1", "alpha")
    world.source().claim("t1", "mac-2", branch="b", lease_seconds=600)
    claims = world.tasks_path.with_name("tasks.json.claims")
    claims.with_name(claims.name + ".lock").write_text("")
    world.source().ready()
    claims.unlink()
    with pytest.raises(SourceUnavailable):
        world.source().ready()


def test_a_claim_cut_short_while_it_is_first_written_leaves_a_ledger_to_miss(world, monkeypatch):
    world.add_task("t1", "alpha")
    real, saved = keeper_source.save, []

    def cut(path, value):
        if value:
            raise SystemExit
        saved.append(path)
        real(path, value)

    monkeypatch.setattr(keeper_source, "save", cut)
    with pytest.raises(SystemExit):
        world.source().claim("t1", "mac-2", branch="b", lease_seconds=600)
    monkeypatch.undo()
    assert saved and world.ready_ids() == ["t1"]
    saved[0].unlink()
    with pytest.raises(SourceUnavailable):
        world.source().ready()


@pytest.mark.parametrize("edit", ["dependency", "removed"])
def test_a_task_can_be_handed_back_whatever_became_of_its_row(world, edit):
    entry = world.add_task("t1", "alpha")
    keeper = world.keeper()
    keeper.tick()
    if edit == "removed":
        world.entries.remove(entry)
        world.write_tasks()
    else:
        world.add_task("t0", "first")
        entry["after"] = ["t0"]
        world.write_tasks()
    keeper.stop("alpha")
    claims = json.loads(world.tasks_path.with_name("tasks.json.claims").read_text())
    assert "worker" not in claims["t1"]


@pytest.mark.parametrize("claim", [["mac-1"], {}, {"worker": 7}, "mac-1", False])
def test_a_holder_that_cannot_be_read_is_an_outage(world, service, source, claim):  # noqa: F811
    """Catches a garbled answer taken for a confirmed claim, under which the run goes on."""
    service.override = (200, {"ok": True, "task": {"claim": claim}})
    with pytest.raises(SourceUnavailable):
        source.holder("one")
    service.override = (409, {"ok": False, "reason": "held-by", "holder": "mac-1"})
    with pytest.raises(Refused, match="held-by"):
        source.holder("one")


def test_outside_runs_are_counted_on_linux_too(tmp_path, monkeypatch):
    listing = tmp_path / "unix"
    socket = f"/tmp/tmux-{os.getuid()}/factory-"
    listing.write_text(f"Num Path\n1: {socket}{'a' * 20}\n2: {socket}{'b' * 20}\n3: @x\n")
    monkeypatch.setattr(keeper_driver.defaults, "LINUX_SOCKETS", listing)
    assert FactoryDriver(tmp_path).foreign() == 2
