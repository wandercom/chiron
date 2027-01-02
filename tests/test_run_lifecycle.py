"""Terminal outcome and process scope through real, disposable tmux sessions."""
from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest

from factory_runtime.storage import run_storage_lock
from harness import keeper_prepare, keeper_settings, lane_watchdog, run_lifecycle, run_record
from harness.keeper import FactoryDriver, FileSource, Keeper, Refused
from tests.keeper_support import Clock, ScriptedDriver, World, make_repository
from tests.test_validation_failure_paths import task as task

BASE = Path(__file__).resolve().parents[1]
URL = "https://github.com/example/project/pull/17"
HEAD = "a" * 40


def wait_until(predicate, *, timeout=14):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.06)
    pytest.fail("timed out waiting for observed outcome")


@pytest.mark.parametrize("fixture", [
    "green", "empty", "blocked", "stale", "pending", "unknown",
    "explicit", "explicit-missing", "explicit-duplicate", "explicit-merged",
    "explicit-merged-stale", "explicit-merged-missing", "explicit-closed", "merged",
])
def test_green_requires_exact_head_and_complete_checks(tmp_path, monkeypatch, fixture):
    run_lifecycle.track(tmp_path, URL, HEAD, ("Verify/CI", "Verify/integration")
                        if fixture.startswith("explicit") else ())
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    view = {
        "headRefOid": "b" * 40 if "stale" in fixture else HEAD,
        "state": "MERGED" if "merged" in fixture else (
            "CLOSED" if "closed" in fixture else "OPEN"),
        "isDraft": False,
        "mergeStateStatus": ("BLOCKED" if fixture == "blocked" or fixture.startswith("explicit")
                             else "CLEAN"),
    }
    checks = [] if fixture == "empty" else [
        {"name": "CI", "workflow": "Verify",
         "state": "PENDING" if fixture == "pending" else "SUCCESS"},
    ]
    if fixture.startswith("explicit") and "missing" not in fixture:
        checks.append({"name": "integration", "workflow": "Verify", "state": "SUCCESS"})
    if fixture == "explicit-duplicate":
        checks.append(dict(checks[0]))
    code = 1 if fixture == "unknown" else 0
    gh.write_text(
        "#!/bin/sh\ncase \"$2\" in\n"
        + f"view) printf '%s\\n' {shlex.quote(json.dumps(view))} ;;\n"
        + f"checks) printf '%s\\n' {shlex.quote(json.dumps(checks))}; exit {code} ;;\n"
        + "*) exit 90 ;;\nesac\n"
    )
    gh.chmod(0o700)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    should_stop = fixture in {"green", "explicit", "explicit-merged"}
    assert bool(run_lifecycle.green(tmp_path)) == should_stop


@pytest.mark.parametrize("trigger", ["exit", "green", "merged", "claim-ended", "limit"])
def test_terminal_stops_only_its_registered_run(tmp_path, monkeypatch, trigger):
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    repo = tmp_path / "project"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@example.test",
         "commit", "-q", "--allow-empty", "-m", "base"], check=True,
    )
    task = tmp_path / "task"
    task.write_text("No processes outside this run should stop.")
    runs = tmp_path / "runs"
    # Preserve the normal short tmux socket parent, not pytest's long fixture path.
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    options = {"max_minutes": 60} if trigger == "limit" else {}
    first = run_record.create(runs, "watched", repo, task.read_bytes(), **options)
    other = run_record.create(runs, "unrelated", repo, task.read_bytes())
    _, doc = run_record.load(runs, first.name)
    _, sibling = run_record.load(runs, other.name)

    def tmux(record, *args):
        return subprocess.run(
            [*run_record.tmux_command(record), *args], capture_output=True, text=True, timeout=6,
        )

    def window(record, name):
        p = tmux(record, "list-panes", "-t", name, "-F", "#{pane_pid}")
        p.check_returncode()
        return int(p.stdout.strip())

    def watcher():
        import threading

        done = threading.Thread(target=run_lifecycle.watch, args=(first,),
                                kwargs={"interval": 0.08, "ci_interval": 0.08}, daemon=True)
        done.start()
        return done

    try:
        tmux(doc, "new-session", "-d", "-s", first.name, "-n", "validator",
             "exec sleep 120").check_returncode()
        tmux(doc, "new-window", "-d", "-t", f"={first.name}", "-n", "coder",
             "exec sleep 120").check_returncode()
        for slot in ("validator", "coder"):
            tmux(doc, "set-option", "-w", "-t", f"{first.name}:{slot}",
                 "remain-on-exit", "on").check_returncode()
        tmux(sibling, "new-session", "-d", "-s", other.name, "-n", "untouched",
             "exec sleep 120").check_returncode()
        helper_pid = first / "helper-pid"
        tmux(doc, "run-shell", "-b", f"echo $$ > {shlex.quote(str(helper_pid))}; exec sleep 120"
             ).check_returncode()
        wait_until(lambda: helper_pid.is_file() and helper_pid.stat().st_size)
        helper = int(helper_pid.read_text())
        v, c = window(doc, f"{first.name}:validator"), window(doc, f"{first.name}:coder")
        table = wait_until(lambda: lane_watchdog.process_snapshot())
        identity = {"pid": v, "started": table[v]["started"]}
        (first / "validator-process.json").write_text(json.dumps({
            "schema": "factory-worker-process/1", "slot": "validator", "worker": identity,
        }))
        (first / "evidence").write_text("keep")
        green_ready = tmp_path / "green"
        bin_dir = tmp_path / "fake"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh_polled = tmp_path / "polled"
        view_pattern = json.dumps({
            "headRefOid": HEAD, "isDraft": False, "mergeStateStatus": "%s", "state": "%s",
        }) + "\n"
        checks_pattern = json.dumps([
            {"name": "verify", "workflow": "CI", "state": "%s"},
        ]) + "\n"
        gh.write_text(
            "#!/bin/sh\n"
            + f"if [ -f {shlex.quote(str(green_ready))} ]; then "
            + ("state=MERGED; merge=UNKNOWN; " if trigger == "merged"
               else "state=OPEN; merge=CLEAN; ")
            + "result=SUCCESS; else state=OPEN; merge=BLOCKED; result=PENDING; fi\n"
            + f'if [ "$2" = view ]; then printf {shlex.quote(view_pattern)} "$merge" "$state"; '
            + f"else touch {shlex.quote(str(gh_polled))}; "
            + f'printf {shlex.quote(checks_pattern)} "$result"; fi\n'
        )
        gh.chmod(0o700)
        monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
        run_lifecycle.track(first, URL, HEAD, ("CI/verify",) if trigger == "merged" else ())
        keeper_prepare.set_stop_at(first, time.time() + 600)
        monitor = watcher()
        if trigger == "merged":
            wait_until(gh_polled.is_file)
        else:
            time.sleep(0.2)
        assert not (first / run_lifecycle.TERMINAL).exists()
        def stopped():
            path = first / run_lifecycle.TERMINAL
            if path.exists():
                record = json.loads(path.read_text())
                if record["teardown"] == "stopped":
                    return record
            return None

        # A concurrent validation may still hold storage custody. It cannot veto
        # a terminal transition, although it would prevent storage compaction.
        with run_storage_lock(first, shared=True):
            if trigger == "exit":
                os.kill(v, 15)
            elif trigger == "limit":
                deadline = dt.datetime.fromisoformat(doc["created_at"]) + dt.timedelta(hours=1)
                monkeypatch.setattr(run_record, "utc_now", lambda: deadline)
            elif trigger == "claim-ended":
                # No keeper is running to stop it, and its Validator is alive and well.
                keeper_prepare.set_stop_at(first, time.time())
            else:
                green_ready.touch()

            report = wait_until(stopped)
        monitor.join(timeout=2)
        assert not monitor.is_alive()
        unfinished = trigger in ("exit", "claim-ended", "limit")
        assert report["outcome"] == ("incomplete" if unfinished else "ci-green")
        if trigger == "limit":
            assert report["reason"] == "time-limit"
            assert report["evidence"]["deadline_at"] == deadline.isoformat()
            with pytest.raises(ValueError):
                run_record.start(runs, first.name)
        assert tmux(doc, "has-session", "-t", f"={first.name}").returncode != 0
        assert tmux(sibling, "has-session", "-t", f"={other.name}").returncode == 0
        table = lane_watchdog.process_snapshot()
        assert table is not None
        assert c not in table or str(table[c]["state"]).startswith("Z")
        assert helper not in table or str(table[helper]["state"]).startswith("Z")
        assert (first / "evidence").read_text() == "keep"
    finally:
        tmux(doc, "kill-session", "-t", f"={first.name}")
        tmux(sibling, "kill-session", "-t", f"={other.name}")


def test_a_silent_run_is_stopped_in_time_and_its_task_waits_for_its_own_keeper(
        tmp_path, monkeypatch, fixture_coordinator_env):
    """The first keeper starts a run and is never heard from again. Its real watcher, at its
    real pace, has to end a Validator that ignores the first signal before the claim lapses.
    A second keeper keeps asking for the task, and gets it only once the first one is back
    and has handed it over.

    Real: both keepers, the tasks file, tmux, the processes, the watcher as startup launches
    it, the shortest claim and its margin. The first keeper's clock is set back so that its
    run's time to stop is seconds away. The second's leaps to the end of the claim."""
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    lease, margin = keeper_settings.SHORTEST_LEASE, keeper_settings.FENCE
    begun = time.time()
    world = World(tmp_path)
    world.clock.now = datetime.fromtimestamp(begun - (lease - margin) + 3, UTC)
    lapses = begun + margin + 3
    second = world.sibling("keeper-home-b", "host-b:keeper")
    second.clock = Clock()
    world.add_task("t1", "alpha")
    root = world.home / "runs" / "alpha"

    class RealRun(ScriptedDriver):
        def start(self, name, *, task_file, repo):
            run_record.create(self.home / "runs", name, repo, task_file.read_bytes())
            _, doc = run_record.load(root.parent, name)
            run_lifecycle._tmux(
                doc, "new-session", "-d", "-s", name, "-n", "validator",
                "exec sh -c 'trap \"\" TERM HUP; while :; do sleep 1; done'",
            ).check_returncode()
            pid = int(run_lifecycle._tmux(
                doc, "list-panes", "-t", name, "-F", "#{pane_pid}").stdout)
            table = wait_until(lane_watchdog.process_snapshot)
            identity.update(pid=pid, started=table[pid]["started"])
            (root / "validator-process.json").write_text(json.dumps({
                "schema": "factory-worker-process/1", "slot": "validator", "worker": identity,
            }))
            watchers.append(subprocess.Popen(
                [sys.executable, "-m", "harness.run_lifecycle", str(root)], cwd=BASE,
                env={**os.environ, "PYTHONPATH": str(BASE)}, start_new_session=True))

    identity: dict = {}
    watchers: list = []
    world.driver = RealRun(world.home)
    rival = second.keeper()

    def ask(at):
        second.clock.now = datetime.fromtimestamp(at, UTC)
        rival.tick()
        return second.driver.started_names()

    def alive():
        return run_lifecycle._alive(identity, wait_until(lane_watchdog.process_snapshot))

    def stopped():
        assert ask(time.time()) == [], "the claim still stands"
        path = root / run_lifecycle.TERMINAL
        return path.exists() and json.loads(path.read_text())["teardown"] == "stopped"

    try:
        world.keeper(lease_seconds=lease).tick()
        assert alive()
        wait_until(stopped, timeout=margin)
        assert not alive()
        assert time.time() < lapses - margin / 2, "a slower machine has as long again"
        assert ask(lapses - 5) == [] == ask(lapses + 1) == ask(lapses + 10**6)
        world.keeper(lease_seconds=lease).stop("alpha")
        assert ask(lapses + 10**6) == ["alpha"]
    finally:
        for watcher in watchers:
            watcher.kill()
            watcher.wait()
        if root.exists():
            _, doc = run_record.load(root.parent, root.name)
            run_lifecycle._tmux(doc, "kill-session", "-t", f"={root.name}")


# A keeper that starts a run through the real startup. Unless told to finish, it gets no further
# than its first seats: it waits for ever, as a hung start does, until something ends it.
FIRST_KEEPER = """
import pathlib, subprocess, sys, time
from datetime import datetime, timedelta, UTC
from harness import keeper_synedrion, run_record
from harness.keeper import FileSource, Keeper
from tests.keeper_support import ScriptedDriver

home, tasks, marker = map(pathlib.Path, sys.argv[1:4])
behind, lease, when = float(sys.argv[4]), int(sys.argv[5]), sys.argv[6]
clock = lambda: datetime.now(UTC) - timedelta(seconds=behind)
real = subprocess.run

def run(argv, **options):
    opens = "new-window" in argv
    if when == "one-seat" and opens or when == "all-seats" and "wait-for" in argv:
        marker.touch()
        time.sleep(600)
    return real(argv, **options)

class Driver(ScriptedDriver):
    def start(self, name, *, task_file, repo):
        run_record.create(home / "runs", name, repo, task_file.read_bytes())
        subprocess.run = run
        run_record.start(home / "runs", name)

if tasks.name == "synedrion.json":
    source, worker = keeper_synedrion.load(tasks)
else:
    source, worker = FileSource(tasks, clock=clock), "host-a:keeper"
Keeper(home, source, Driver(home), worker=worker, clock=clock,
       disk_free=lambda _: 2**40, allow_temporary_home=True, lease_seconds=lease).tick()
marker.touch()
"""


def _kill_watcher(root):
    """End the process that would have stopped this run, and only that one."""
    listed = subprocess.run(["ps", "-A", "-ww", "-o", "pid=,command="], check=True,
                            capture_output=True, text=True).stdout.splitlines()
    [watcher] = [int(line.split()[0]) for line in listed
                 if "harness.run_lifecycle" in line and line.rstrip().endswith(str(root))]
    os.kill(watcher, 9)


@pytest.fixture
def busy(tmp_path, monkeypatch):
    """A run whose seats ignore every request to leave and fork without pause."""
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    monkeypatch.setattr(run_lifecycle, "ASK_SECONDS", 2.0)
    root = run_record.create(tmp_path / "runs", "busy", make_repository(tmp_path / "repo"), b"x")
    _, doc = run_record.load(root.parent, root.name)
    mark = f"sleep 0.0{os.getpid()}"
    seat = f"exec sh -c 'trap \"\" TERM HUP; while :; do {mark}; done'"
    tmux = run_lifecycle._tmux
    tmux(doc, "new-session", "-d", "-s", "busy", seat).check_returncode()
    tmux(doc, "set-option", "-g", "remain-on-exit", "on").check_returncode()

    def left():
        listed = subprocess.run(["ps", "-A", "-ww", "-o", "command="], check=True,
                                capture_output=True, text=True).stdout
        return mark in listed

    def verified():
        return json.loads((root / run_lifecycle.TERMINAL).read_text())["teardown"] == "stopped"

    yield types.SimpleNamespace(
        root=root, doc=doc, left=left, verified=verified,
        open=lambda: tmux(doc, "new-window", "-d", "-t", "=busy:", seat))
    tmux(doc, "kill-session", "-t", "=busy")
    subprocess.run(["pkill", "-9", "-f", mark], check=False)


def test_a_stop_ends_seats_that_open_and_fork_while_it_looks(busy):
    """Catches a stop that gives up, or calls itself done, with a seat of the run still
    going. More of them open all the time, the last ones when the stop is nearly over."""
    done = threading.Event()

    def open_more():
        end = time.monotonic() + 4
        while time.monotonic() < end and not done.wait(0.15):
            busy.open()

    more = threading.Thread(target=open_more)
    more.start()
    try:
        run_lifecycle.stop_unfinished(busy.root, busy.doc)
    finally:
        done.set()
        more.join()
    assert busy.verified() and not busy.left()
    assert run_lifecycle._tmux(busy.doc, "has-session", "-t", "=busy").returncode != 0


def test_a_seat_that_opens_after_the_last_look_is_not_lost_with_its_session(busy, monkeypatch):
    """Catches a session closed over a seat nobody had seen yet. The seat ignores the
    hang-up, and with its session gone nothing could find it again."""
    tmux = run_lifecycle._tmux
    opened = []

    def late(doc, *args):
        answer = tmux(doc, *args)
        if args[0] == "has-session" and not opened:
            opened.append(busy.open())
            time.sleep(0.5)  # until it ignores the hang-up
        return answer

    monkeypatch.setattr(run_lifecycle, "_tmux", late)
    run_lifecycle.stop_unfinished(busy.root, busy.doc)
    assert opened[0].returncode == 0
    assert busy.verified() and not busy.left()


def test_a_run_that_cannot_be_looked_at_is_never_called_stopped(busy, monkeypatch):
    """Catches silence from tmux read as proof that nothing is left."""
    monkeypatch.setattr(run_lifecycle, "ASK_SECONDS", 0.2)
    monkeypatch.setattr(run_lifecycle, "FORCE_SECONDS", 1.0)
    terminal = {"teardown": "pending", "owned": []}
    run_lifecycle.store(busy.root / run_lifecycle.TERMINAL, terminal)
    monkeypatch.setattr(run_lifecycle, "_tmux", lambda _doc, *args: subprocess.CompletedProcess(
        args, 1, "", "error connecting: Permission denied"))
    with pytest.raises(ValueError, match="cannot be observed"):
        run_lifecycle._retire(busy.root, busy.doc, terminal)
    assert not busy.verified() and busy.left()


@pytest.mark.parametrize(("ends", "when"), [
    ("killed", "one-seat"), ("hung", "all-seats"), ("gone", "started"), ("alone", "started"),
])
def test_a_keeper_that_never_comes_back_does_not_leave_its_seats_to_the_next_worker(
        tmp_path, monkeypatch, fixture_coordinator_env, ends, when):
    """The first keeper opens a seat and is killed, or hangs, before startup is over, or it
    finishes the start and goes. It never comes back. Its seats ignore the first signal, and
    are gone before the claim ends. In the last case its watcher is killed too, so nothing is
    left to stop them. In no case does a second keeper get the task when the claim ends: it
    says whom the task waits for, and starts it only once the first machine has verified
    that this very run is gone. No other word gives the task away.

    Real: both keepers, the tasks file, the first keeper's process, startup, tmux, the seats'
    processes and the watcher. The first keeper's clock is set back so that its run's time to
    stop is seconds away. The second's leaps to the end of the claim."""
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    binary = tmp_path / "bin"
    binary.mkdir()
    for name in ("codex", "agy"):
        (binary / name).write_text(
            "#!/bin/sh\ncase \"$*\" in *--help*|*--version*) exit 0;; esac\n"
            "trap '' TERM HUP\nwhile :; do sleep 1; done\n")
        (binary / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{binary}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    lease, margin, soon = keeper_settings.SHORTEST_LEASE, keeper_settings.FENCE, 12
    world = World(tmp_path)
    world.add_task("t1", "alpha")
    root = world.home / "runs" / "alpha"
    second = world.sibling("keeper-home-b", "host-b:keeper")
    second.clock = Clock()
    rival = second.keeper()
    marker = tmp_path / "seat-open"
    behind = 0 if ends == "killed" else lease - margin - soon
    begun = time.time()
    lapses = begun - behind + lease

    def ask(at):
        second.clock.now = datetime.fromtimestamp(at, UTC)
        rival.tick()
        return second.driver.started_names()

    def seats():
        _, doc = run_record.load(root.parent, root.name)

        def look():
            try:
                return [run_lifecycle._live(root, doc, wait_until(lane_watchdog.process_snapshot))]
            except ValueError:
                return None  # a seat opened or closed between two looks

        return wait_until(look)[0]

    def open_a_seat():
        """Returns its process, because the watcher may end it before anyone can look."""
        _, doc = run_record.load(root.parent, root.name)
        late = run_lifecycle._tmux(doc, "new-session", "-d", "-P", "-F", "#{pane_pid}",
                                   "-s", root.name, str(binary / "codex"))
        late.check_returncode()
        return int(late.stdout)

    log = (tmp_path / "keeper.log").open("w")
    first = subprocess.Popen(
        [sys.executable, "-c", FIRST_KEEPER, str(world.home), str(world.tasks_path), str(marker),
         str(behind), str(lease), when], cwd=BASE, stdout=log, stderr=log,
        env={**os.environ, "PYTHONPATH": str(BASE)}, start_new_session=True)
    try:
        wait_until(lambda: marker.exists() or first.poll() is not None)
        assert marker.exists(), (tmp_path / "keeper.log").read_text()
        opened = seats()
        if ends == "killed":
            first.kill()
        if ends != "hung":
            first.wait()
        assert opened
        assert ask(time.time()) == [], "the claim still stands"

        def stopped():
            table = wait_until(lane_watchdog.process_snapshot)
            return not any(run_lifecycle._alive(seat, table) for seat in opened) and not seats()

        if ends == "gone":
            time.sleep(2)
            assert not stopped(), "a run that started well outlives its keeper"
        if ends == "alone":
            _kill_watcher(root)
            time.sleep(max(0, begun + soon + 5 - time.time()))
            assert seats(), "nothing is left to stop them"
        else:
            wait_until(stopped, timeout=soon + 30)
        if ends in ("killed", "hung"):
            late = open_a_seat()  # by a command the first keeper had already sent

            def reaped():
                row = wait_until(lane_watchdog.process_snapshot).get(late)
                return (row is None or row["state"].startswith("Z")) and not seats()

            wait_until(reaped, timeout=30)
        assert time.time() < lapses - margin / 2, "a slower machine has as long again"
        assert ask(lapses - 5) == [] == ask(lapses + 1) == ask(lapses + 10**6)
        [waits] = second.events("not-confirmed-stopped")
        assert (waits["task"], waits["detail"]["holder"]) == ("t1", "host-a:keeper")
        ledger = FileSource(world.tasks_path, clock=second.clock)
        for word in (None, "alpha-0"):
            with pytest.raises(Refused, match="stop-not-verified"):
                ledger.release("t1", "host-a:keeper", note="it stopped", branch="b", stopped=word)
        assert bool(seats()) == (ends == "alone") and ask(lapses + 10**6) == []
        first.kill()  # A hung keeper still holds its own records.
        first.wait()
        home = Keeper(world.home, ledger, FactoryDriver(world.home), worker="host-a:keeper",
                      clock=second.clock, allow_temporary_home=True)
        home.stop("alpha")
        assert not seats()
        assert ask(lapses + 10**6) == ["alpha"]
    finally:
        if first.poll() is None:
            first.kill()
            first.wait()
        if root.exists():
            _, doc = run_record.load(root.parent, root.name)
            run_lifecycle._tmux(doc, "kill-session", "-t", f"={root.name}")
            keeper_prepare.set_stop_at(root, 0)  # the first keeper's guard leaves too


def test_a_stop_waits_for_the_watchers_look_and_not_for_ever(tmp_path, monkeypatch):
    """Catches a person's stop failing because the run's own watcher was just looking, or
    was just ending a run that ignores the first signal."""
    assert keeper_settings.STOP_WAIT > run_lifecycle.ASK_SECONDS + run_lifecycle.FORCE_SECONDS
    monkeypatch.setattr(keeper_settings, "STOP_WAIT", 0.5)
    runs = tmp_path / "runs"
    root = run_record.create(runs, "alpha", make_repository(tmp_path / "repo"), b"x")
    asked = []
    monkeypatch.setattr(run_lifecycle, "stop_unfinished", lambda root, _doc: asked.append(root))
    driver = FactoryDriver(tmp_path)
    look = run_storage_lock(root, lifecycle=True)
    look.__enter__()
    try:
        with pytest.raises(BlockingIOError):
            driver.stop("alpha")
        assert asked == []
        threading.Timer(0.2, lambda: look.__exit__(None, None, None)).start()
        driver.stop("alpha")
    finally:
        look.__exit__(None, None, None)
    assert asked == [root]


def test_the_guard_of_an_earlier_start_leaves_a_newer_one_alone(tmp_path, monkeypatch):
    """Its keeper died, came back, stopped the run and is starting it again."""
    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    root = run_record.create(tmp_path / "runs", "again", make_repository(tmp_path / "repo"), b"x")
    _, doc = run_record.load(root.parent, root.name)
    keeper_prepare.set_stop_at(root, 0)
    run_lifecycle.store(root / run_lifecycle.GUARD, {"token": "newer"})
    ours, theirs = socket.socketpair()
    try:
        run_lifecycle._tmux(doc, "new-session", "-d", "-s", "again", "exec sleep 60")
        with ours, theirs:
            run_lifecycle.guard(root, theirs, 0, "earlier", interval=0.01)
        assert run_lifecycle._tmux(doc, "has-session", "-t", "=again").returncode == 0
        assert not (root / run_lifecycle.TERMINAL).exists()
    finally:
        run_lifecycle._tmux(doc, "kill-session", "-t", "=again")


@pytest.mark.parametrize("trigger", ["close", "exit", "handoff", "expired-handoff", "limit"])
def test_kickoff_teardown_and_handoff(tmp_path, monkeypatch, trigger):
    import signal
    import threading

    from harness import inbox_wake, seat_supervisor

    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@example.test",
         "commit", "-q", "--allow-empty", "-m", "base"], check=True,
    )
    root = run_record.create(tmp_path / "runs", "watched", repo, b"kickoff acceptance",
                             max_minutes=10 if trigger == "limit" else None)
    outside = run_record.create(tmp_path / "runs", "outside", repo, b"external seat")
    _, doc = run_record.load(root.parent, root.name)
    _, external_doc = run_record.load(outside.parent, outside.name)
    # Startup metadata is exercised separately through the real start entry point.
    run_lifecycle.record_validator_mode(root, "kickoff")

    def tmux(record, *args, check=True):
        process = run_lifecycle._tmux(record, *args)
        if check:
            process.check_returncode()
        return process.stdout.strip()

    def worker(name):
        pid_file = outside / name
        command = f"sleep 120 & p=$!; echo \"$p\" > {shlex.quote(str(pid_file))}; wait \"$p\""
        pane = tmux(external_doc, "new-window", "-d", "-t", "=outside", "-n", name,
                    "-P", "-F", "#{pane_id}", command)
        wait_until(lambda: pid_file.is_file() and pid_file.stat().st_size)
        pid = int(pid_file.read_text())
        table = lane_watchdog.process_snapshot()
        return pane, {"pid": pid, "started": table[pid]["started"]}

    def terminal():
        path = root / run_lifecycle.TERMINAL
        if path.is_file():
            record = json.loads(path.read_text())
            if record["teardown"] == "stopped":
                return record
        return None

    runner = None
    try:
        tmux(doc, "new-session", "-d", "-s", "watched", "-n", "coder", "exec sleep 120")
        tmux(doc, "set-option", "-w", "-t", "watched:coder", "remain-on-exit", "on")
        tmux(external_doc, "new-session", "-d", "-s", "outside", "-n", "parent", "exec sleep 120")
        socket, server = tmux(external_doc, "display-message", "-p",
                              "#{socket_path} #{pid}").split()
        monkeypatch.setenv("TMUX", f"{socket},{server},0")
        pane, old = worker("old")
        if trigger != "close":
            seat_supervisor.bind_validator(root, root.name, old["pid"], old["started"], pane)
        if "handoff" in trigger:
            seat_supervisor.prepare_validator_rebind(root, root.name)
        runner = threading.Thread(target=run_lifecycle.watch, args=(root,),
                                  kwargs={"interval": 0.08}, daemon=True)
        runner.start()
        if trigger == "close":
            inbox_wake.stop(root)
        elif trigger == "limit":
            deadline = dt.datetime.fromisoformat(doc["deadline_at"])
            monkeypatch.setattr(run_record, "utc_now", lambda: deadline)
        else:
            os.kill(old["pid"], signal.SIGTERM)
        if trigger == "handoff":
            # Allow the watcher to observe the old process dead *before* there is a replacement.
            wait_until(lambda: old["pid"] not in lane_watchdog.process_snapshot())
            time.sleep(0.45)
            assert not (root / run_lifecycle.TERMINAL).exists()
            pane, new = worker("new")
            os.kill(new["pid"], signal.SIGSTOP)
            wait_until(lambda: "T" in lane_watchdog.process_snapshot()[new["pid"]]["state"])
            seat_supervisor._store(root / "orchestrator/seat-processes.json", {
                "validator": {"identity": old, "identities": [old]},
            })
            seat_supervisor.rebind_validator(
                root, root.name, new["pid"], new["started"], pane,
                old["pid"], old["started"], None, "disposable handoff fixture",
            )
            time.sleep(0.25)
            assert not (root / run_lifecycle.TERMINAL).exists()
            holds = seat_supervisor.load_state(root)["validator"]
            assert "stop:validator-rebind-validation" in holds
            os.kill(new["pid"], signal.SIGKILL)
        if trigger == "expired-handoff":
            path = root / "orchestrator/validator-handoff.json"
            seat_supervisor._store(path, {**json.loads(path.read_text()),
                                         "expires_at": "2000-01-01T00:00:00+00:00"})
        record = wait_until(terminal)
        expected = {"close": "validator-closed", "limit": "time-limit"}.get(
            trigger, "validator-exited")
        assert record["reason"] == expected
        assert record["outcome"] == "incomplete"
        assert tmux(external_doc, "list-sessions", "-F", "#{session_name}") == "outside"
        assert old not in record["owned"]
        if trigger in {"close", "limit"}:
            assert inbox_wake.stopped(root)
            assert lane_watchdog.process_snapshot()[old["pid"]]["started"] == old["started"]
        runner.join(timeout=5)
        inbox = root / "validator/inbox.jsonl"
        assert "FACTORY_RUN_STOPPED" not in (inbox.read_text() if inbox.exists() else "")
    finally:
        tmux(doc, "kill-session", "-t", "=watched", check=False)
        tmux(external_doc, "kill-session", "-t", "=outside", check=False)
        if runner:
            runner.join(timeout=2)


def test_a_kickoff_run_whose_tmux_server_dies_tells_its_validator(tmp_path, monkeypatch):
    import threading

    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@example.test",
         "commit", "-q", "--allow-empty", "-m", "base"], check=True,
    )
    root = run_record.create(tmp_path / "runs", "crashed", repo, b"kickoff acceptance")
    _, doc = run_record.load(root.parent, root.name)
    run_lifecycle.record_validator_mode(root, "kickoff")
    inbox = root / "validator/inbox.jsonl"
    runner = None
    try:
        # A stray child outlives the server, as a lane's background command can.
        stray = tmp_path / "stray.pid"
        run_lifecycle._tmux(doc, "new-session", "-d", "-s", "crashed", "-n", "coder",
                            f"nohup sleep 120 >/dev/null 2>&1 & echo $! > {stray}; "
                            "exec sleep 120").check_returncode()
        runner = threading.Thread(target=run_lifecycle.watch, args=(root,),
                                  kwargs={"interval": 0.08}, daemon=True)
        runner.start()
        time.sleep(0.5)
        assert runner.is_alive() and not inbox.exists()
        # The whole server goes, as when a laptop sleeps through it or tmux is killed.
        run_lifecycle._tmux(doc, "kill-server")
        wait_until(inbox.exists)
        time.sleep(0.5)
        rows = [json.loads(line) for line in inbox.read_text().splitlines()]
        assert [row["text"].split(" ", 1)[0] for row in rows] == ["FACTORY_RUN_STOPPED"]
        assert run_record.operator_command("resume", "crashed", root.parent) in rows[0]["text"]
    finally:
        run_lifecycle._tmux(doc, "kill-server")
        if stray.exists():
            subprocess.run(["kill", stray.read_text().strip()], check=False)
        if runner:
            runner.join(timeout=2)


def test_a_validator_hears_once_of_an_orchestrator_at_a_dialog_or_ended(tmp_path, monkeypatch):
    import threading

    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@example.test",
         "commit", "-q", "--allow-empty", "-m", "base"], check=True,
    )
    root = run_record.create(tmp_path / "runs", "seatwatch", repo, b"kickoff acceptance")
    _, doc = run_record.load(root.parent, root.name)
    run_lifecycle.record_validator_mode(root, "kickoff")
    inbox = root / "validator/inbox.jsonl"
    exits = root / "orchestrator-exits.jsonl"
    exits.write_text('{"rc":0,"slot":"orchestrator"}\n')  # an earlier life, before this watcher
    runner = None
    # Antigravity's command approval, as its pane shows it, held at the bottom.
    dialog = ("printf 'Requesting permission for:\\n   sleep 300\\nRun this command?\\n"
              "> 1. Yes, run command\\n  4. No, cancel\\n"
              "  ctrl+g edit/expand command\\n'; exec sleep 120")

    def texts():
        rows = inbox.read_text().splitlines() if inbox.exists() else []
        return [json.loads(row)["text"] for row in rows]

    try:
        run_lifecycle._tmux(doc, "new-session", "-d", "-s", "seatwatch", "-n", "orchestrator",
                            dialog).check_returncode()
        run_lifecycle._tmux(doc, "new-window", "-d", "-t", "=seatwatch", "-n", "coder",
                            "exec sleep 120").check_returncode()
        runner = threading.Thread(target=run_lifecycle.watch, args=(root,),
                                  kwargs={"interval": 0.08}, daemon=True)
        runner.start()
        wait_until(lambda: texts())
        time.sleep(0.5)
        assert [t.split(" ", 1)[0] for t in texts()] == ["FACTORY_SEAT_DIALOG_POSSIBLE"]
        assert "permission_prompt" in texts()[0]
        assert "unverified" in texts()[0]
        # The Orchestrator ends while the coder lane keeps the session.
        run_lifecycle._tmux(doc, "kill-window", "-t", "=seatwatch:=orchestrator")
        with exits.open("a") as stream:
            stream.write('{"rc":0,"slot":"orchestrator"}\n')
        wait_until(lambda: len(texts()) == 2)
        time.sleep(0.5)
        told = texts()
        assert [t.split(" ", 1)[0] for t in told] == [
            "FACTORY_SEAT_DIALOG_POSSIBLE", "FACTORY_SEAT_EXITED",
        ]
        assert "(exit 0)" in told[1]
        restart = run_record.operator_command(
            "resume", "seatwatch", root.parent, "--seat", "orchestrator")
        assert f"`{restart}`" in told[1]
        # Once the Validator stops its inbox, an Orchestrator leaving is the run ending.
        importlib.import_module("harness.inbox_wake").stop(root)
        with exits.open("a") as stream:
            stream.write('{"rc":0,"slot":"orchestrator"}\n')
        time.sleep(0.6)
        assert len(texts()) == 2
    finally:
        run_lifecycle._tmux(doc, "kill-session", "-t", "=seatwatch")
        if runner:
            runner.join(timeout=2)


def test_dialog_words_on_a_working_orchestrator_screen_are_not_its_dialog(tmp_path, monkeypatch):
    import threading

    if not shutil.which("tmux"):
        pytest.skip("tmux unavailable")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@example.test",
         "commit", "-q", "--allow-empty", "-m", "base"], check=True,
    )
    root = run_record.create(tmp_path / "runs", "echoed", repo, b"kickoff acceptance")
    _, doc = run_record.load(root.parent, root.name)
    run_lifecycle.record_validator_mode(root, "kickoff")
    inbox = root / "validator/inbox.jsonl"
    # A lane's prompt, as the Orchestrator's dispatcher printed it, under a seat still at work.
    working = ("while :; do clear; printf 'Requesting permission for:\\n   sleep 300\\n"
               "  ctrl+g edit/expand command\\n'; date +%s%N; sleep 0.2; done")
    runner = None
    try:
        run_lifecycle._tmux(doc, "new-session", "-d", "-s", "echoed", "-n", "orchestrator",
                            working).check_returncode()
        runner = threading.Thread(target=run_lifecycle.watch, args=(root,),
                                  kwargs={"interval": 1.0}, daemon=True)
        runner.start()
        time.sleep(5)
        assert runner.is_alive()
        # The screen is not the agent's receipt. Under heavy scheduling a
        # working pane may look static; only an explicitly uncertain notice is
        # justified. It must never be mistaken for a confirmed native report.
        if inbox.exists():
            notices = [json.loads(row)["text"] for row in inbox.read_text().splitlines()]
            assert len(notices) == 1 and notices[0].startswith("FACTORY_SEAT_DIALOG_POSSIBLE ")
            assert "unverified" in notices[0]
    finally:
        run_lifecycle._tmux(doc, "kill-session", "-t", "=echoed")
        if runner:
            runner.join(timeout=3)


def test_pr_body_edit_keeps_explicit_checks(tmp_path):
    run_lifecycle.track(tmp_path, URL, HEAD, ("CI/required", "CI/slow"))
    run_lifecycle.track(tmp_path, URL, "b" * 40, preserve_checks=True)
    assert json.loads((tmp_path / run_lifecycle.TRACK).read_text()) == {
        "url": URL, "head": "b" * 40, "expected_checks": ["CI/required", "CI/slow"],
    }
    run_lifecycle.track(tmp_path, URL, HEAD, ("CI/replacement",), preserve_checks=True)
    assert json.loads((tmp_path / run_lifecycle.TRACK).read_text())["expected_checks"] == [
        "CI/replacement",
    ]


@pytest.mark.parametrize("terminal, kickoff, reopens", [
    ({"reason": "validator-exited", "outcome": "incomplete", "teardown": "stopped"}, False, True),
    ({"reason": "validator-exited", "outcome": "incomplete", "teardown": "stopped"}, True, False),
    ({"reason": "validator-closed", "outcome": "incomplete", "teardown": "stopped"}, True, False),
    ({"reason": "validator-exited", "outcome": "incomplete", "teardown": "pending"}, False, False),
    ({"reason": "required-checks-green", "outcome": "ci-green", "teardown": "stopped"},
     False, False),
])
def test_resume_reopens_only_a_native_validator_exit(task, monkeypatch, terminal, kickoff, reopens):
    from harness import seat_supervisor

    runs, _, repo, _ = task
    root = run_record.create(runs, "r1", repo, b"resume test")
    record = {**terminal, "observed_at": "2026-12-04T20:39:21.880639+00:00",
              "evidence": {}, "owned": []}
    monkeypatch.setattr(seat_supervisor, "kickoff_validator", lambda _root: kickoff)
    started = []
    monkeypatch.setattr(run_record, "_start_locked", lambda runs_dir, run, *_: started.append(run))
    for _ in range(2 if reopens else 1):  # a second crash and resume keeps both records
        (root / run_lifecycle.TERMINAL).write_text(json.dumps(record))
        if reopens:
            run_record.start(runs, "r1")
            assert not (root / run_lifecycle.TERMINAL).exists()
        else:
            with pytest.raises(ValueError, match="retiring or stopped"):
                run_record.start(runs, "r1")
            assert json.loads((root / run_lifecycle.TERMINAL).read_text()) == record
    kept = sorted(root.glob("lifecycle-terminal.reopened-*.json"))
    assert started == (["r1", "r1"] if reopens else [])
    assert [json.loads(path.read_text()) for path in kept] == ([record, record] if reopens else [])


def test_resume_with_missing_run_record_preserves_terminal(tmp_path):
    runs = tmp_path / "runs"
    root = runs / "r1"
    root.mkdir(parents=True)
    terminal = root / run_lifecycle.TERMINAL
    record = {
        "reason": "validator-exited", "outcome": "incomplete", "teardown": "stopped",
        "observed_at": "2026-12-04T20:39:21.880639+00:00", "evidence": {}, "owned": [],
    }
    original = json.dumps(record, indent=2).encode()
    terminal.write_bytes(original)

    with pytest.raises(FileNotFoundError) as missing:
        run_record.start(runs, "r1")

    assert missing.value.filename == str(root / "harness.json")
    assert terminal.read_bytes() == original
    assert not list(root.glob("lifecycle-terminal.reopened-*.json"))


def test_a_kickoff_validators_unreceived_notices_are_flagged_to_its_human(tmp_path, monkeypatch):
    # PLAT-5399: a Tester's turn-end and waiting notices sat unread for two hours after the
    # kickoff Validator's conversation ended its turn without a dispatcher wait.
    import sys

    from harness import inbox_wake

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=t@example.test",
         "commit", "-q", "--allow-empty", "-m", "base"], check=True,
    )
    root = run_record.create(tmp_path / "runs", "unattended", repo, b"kickoff task")
    run_lifecycle.record_validator_mode(root, "kickoff")
    clock, told = [1000.0], []
    monkeypatch.setattr(run_lifecycle.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(run_lifecycle, "_notify", told.append)
    state: dict = {}

    def notice(text="FACTORY_LANE_TURN_ENDED tester"):
        run_record.message(root, "validator", "host", text, log=os.devnull)

    def wait():  # the Validator's own wait, which hands back what it prints
        out = subprocess.run(
            [sys.executable, str(BASE / "harness/dispatcher.py"), "--run", root.name,
             "--root", str(root), "--observe", "--inbox", "validator", "--until-inbox-stopped",
             "--after", "{}", "--wait-seconds", "0"], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def check(after_s=0.0, **kw):
        clock[0] += after_s
        run_lifecycle._kickoff_unattended(root, state, **kw)

    # Work from before the watcher started is still pending: a restart forgets nothing.
    notice()
    check()
    check(run_lifecycle.UNATTENDED_S - 1)
    assert told == []
    check(1)
    assert len(told) == 1 and "Run unattended: 1 Validator inbox event(s)" in told[0]
    check(run_lifecycle.UNATTENDED_AGAIN_S)  # again, hourly, while it lasts
    assert len(told) == 2
    # A wait that hands it back resolves it; nothing more is told.
    assert "FACTORY_LANE_TURN_ENDED" in wait()["entries"][0]["text"]
    check(run_lifecycle.UNATTENDED_AGAIN_S * 2)
    assert len(told) == 2
    # A wait that ends before handing back (no handoff recorded) leaves the work pending,
    # with no later traffic needed.
    notice("FACTORY_LANE_WAITING tester")
    (root / "inbox-wake/validator-handoff.json").rename(root / "inbox-wake/kept.json")
    state.clear()  # and the watcher restarts
    check()
    check(run_lifecycle.UNATTENDED_S)
    assert len(told) == 3 and "2 Validator inbox event(s)" in told[2]
    (root / "inbox-wake/kept.json").rename(root / "inbox-wake/validator-handoff.json")
    # The watcher's last check, its run gone, tells at once.
    check(run_lifecycle.UNATTENDED_AGAIN_S)
    assert len(told) == 4
    state.clear()
    check(final=True)
    assert len(told) == 5
    # A stopped inbox is the run's end, never flagged.
    inbox_wake.stop(root)
    check(run_lifecycle.UNATTENDED_AGAIN_S * 2)
    assert len(told) == 5
