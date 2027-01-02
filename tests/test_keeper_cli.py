"""The keeper's command line, run as a real separate process.

Invariant: the command line keeps the same promises as the keeper behind it and reports
them in the way a caller can act on: 0 done, 64 usage, 75 another keeper holds the home, 77
refused with one line saying why. A home the machine may clear is refused before anything
is created; only one keeper runs on a home at a time; and a keeper that was killed outright
leaves nothing behind that stops the next one. Control commands given in one process are
honoured by a keeper in another, because all of it lives in the home.

Real: the ``factory`` entry point in a child process, with a synthetic user home and only
the declared fixture environment. No command-line pass here can start a build: every
``run`` is given an empty or unreadable tasks file, so these tests never launch an agent, a
terminal session or a network call. Where a command needs builds to act on, they are put
in the home by an in-process keeper over the scripted run driver, and only commands that
read or write the home (``list``, ``pause``, ``unpause``, ``accept``, and refusals) are
used on them. ``say`` and ``stop`` on a live build are left to the live scratch trial.
``retry`` also asks the run driver about the old run, so its tests have a real run record
behind them, with a ``gh`` stand-in and scripted seats (``keeper_github``).
"""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.keeper import hold_state
from tests.keeper_github import RealRuns
from tests.keeper_support import (
    BROKEN_TASK_FILES,
    REPO_ROOT,
    TIMESTAMP,
    World,
    child_environment,
    git,
    is_temporary,
    keeper_command,
    read_events,
)

REFUSED = "factory keeper: refused: "


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    return World(tmp_path)


@pytest.fixture
def factory(fixture_coordinator_env):
    """Run one ``factory`` command to completion in the fixture environment."""
    env = child_environment(fixture_coordinator_env)

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(keeper_command(*args), cwd=REPO_ROOT, env=env,
                              capture_output=True, text=True, timeout=120)

    run.env = env
    return run


def test_run_refuses_a_temporary_home_and_creates_nothing(world, factory):
    """Catches builds being kept where a reboot erases them: without the explicit scratch
    flag the command must say no, with the reason line, before it makes anything."""
    if not is_temporary(world.home.parent):
        pytest.skip("this check needs pytest's tmp_path to be inside a temporary folder")

    result = factory("keeper", "run", "--once", "--tasks", str(world.tasks_path),
                     "--home", str(world.home))

    assert result.returncode == 77, result.stderr
    assert result.stderr.splitlines()[0].startswith(REFUSED + "temporary-home")
    assert not world.home.exists(), "a refused home must not be created"


CONTROL_COMMANDS = {
    "list": ("list", "--home", "{home}", "--json"),
    "pause": ("pause", "--home", "{home}"),
    "unpause": ("unpause", "--home", "{home}"),
    "stop": ("stop", "--home", "{home}", "alpha"),
    "say": ("say", "--home", "{home}", "alpha", "hello"),
    "accept": ("accept", "--home", "{home}", "alpha", "--by", "owner", "--source", "a chat"),
    "retry": ("retry", "--home", "{home}", "alpha"),
}


@pytest.mark.parametrize("case", sorted(CONTROL_COMMANDS))
def test_a_control_command_refuses_a_temporary_home_no_keeper_has_used(world, factory, case):
    """Catches a mistyped ``--home`` quietly creating a second, empty keeper home in a
    scratch folder and reporting success from it."""
    if not is_temporary(world.home.parent):
        pytest.skip("this check needs pytest's tmp_path to be inside a temporary folder")
    arguments = [part.format(home=world.home) for part in CONTROL_COMMANDS[case]]

    result = factory("keeper", *arguments)

    assert result.returncode == 77, (result.stdout, result.stderr)
    assert result.stderr.splitlines()[0].startswith(REFUSED + "temporary-home")
    assert not world.home.exists()


def test_run_once_makes_one_pass_records_itself_and_exits_zero(world, factory):
    """Catches a single pass that hangs or fails with nothing to do, a home other users
    can read, and a scratch home that is not marked as one in the record."""
    result = factory("keeper", "run", "--once", "--allow-temporary-home", "--slots", "2",
                     "--tasks", str(world.tasks_path), "--home", str(world.home))

    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(world.home.stat().st_mode) == 0o700
    kinds = [event["kind"] for event in read_events(world.home)]
    assert kinds.count("keeper-started") == 1 and kinds.count("keeper-stopped") == 1
    assert kinds.index("keeper-started") < kinds.index("keeper-stopped")
    [started] = read_events(world.home, "keeper-started")
    assert (started["workstream"], started["task"]) == (None, None)
    assert (started["detail"]["slots"], started["detail"]["temporary"]) == (2, True)
    assert read_events(world.home, "start") == []


def _wait_for_keeper_started(home, keeper: subprocess.Popen) -> None:
    """Readiness is the keeper's own record that it began, never a guessed delay."""
    deadline = time.monotonic() + 60
    while not read_events(home, "keeper-started"):
        if keeper.poll() is not None:
            raise AssertionError(f"the keeper exited early: {keeper.stderr.read()}")
        if time.monotonic() > deadline:
            raise AssertionError("the keeper never recorded that it started")
        time.sleep(0.02)


def test_one_keeper_per_home_and_a_killed_keeper_does_not_lock_the_next_one_out(
        world, factory):
    """Catches two keepers driving one home (each would start and restart the other's
    builds), and a keeper killed outright leaving a lock that keeps every later keeper out
    until someone deletes it by hand."""
    arguments = ("keeper", "run", "--allow-temporary-home", "--every", "1",
                 "--tasks", str(world.tasks_path), "--home", str(world.home))
    first = subprocess.Popen(keeper_command(*arguments), cwd=REPO_ROOT, env=factory.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        _wait_for_keeper_started(world.home, first)

        second = factory(*arguments, "--once")

        assert second.returncode == 75, second.stderr
        assert second.stderr.strip(), "the second keeper must say why it did not run"
        assert first.poll() is None, "the first keeper must be left running"
        assert len(read_events(world.home, "keeper-started")) == 1

        first.send_signal(signal.SIGKILL)
        first.wait(timeout=30)
        after_kill = factory(*arguments, "--once")
        assert after_kill.returncode == 0, after_kill.stderr
        assert len(read_events(world.home, "keeper-started")) == 2
    finally:
        if first.poll() is None:
            first.kill()
        first.wait(timeout=30)
        first.stdout.close()
        first.stderr.close()


USAGE_ERRORS = {
    "run-without-tasks": ("run", "--home", "{home}"),
    "run-slots-not-a-number": ("run", "--tasks", "{tasks}", "--home", "{home}",
                               "--slots", "many"),
    "run-lease-too-short": ("run", "--tasks", "{tasks}", "--home", "{home}", "--once",
                            "--allow-temporary-home", "--lease-seconds", "479"),
    "unknown-subcommand": ("frobnicate", "--home", "{home}"),
    "say-without-text": ("say", "--home", "{home}", "alpha"),
    "stop-without-a-name": ("stop", "--home", "{home}"),
    "accept-without-who": ("accept", "--home", "{home}", "alpha", "--source", "a chat"),
    "retry-without-a-name": ("retry", "--home", "{home}"),
    "retry-with-two-names": ("retry", "--home", "{home}", "alpha", "beta"),
}


@pytest.mark.parametrize("case", sorted(USAGE_ERRORS))
def test_a_malformed_command_is_a_usage_error_and_changes_nothing(world, factory, case):
    """Catches a mistyped command being half carried out, or reported as a refusal or a
    success that a script would act on."""
    arguments = [part.format(home=world.home, tasks=world.tasks_path)
                 for part in USAGE_ERRORS[case]]

    result = factory("keeper", *arguments)

    assert result.returncode == 64, (result.stdout, result.stderr)
    assert not world.home.exists()


@pytest.mark.parametrize("case", ["missing", "not-json"])
def test_run_once_with_an_unreadable_tasks_file_reports_the_outage_and_exits_zero(
        world, factory, case):
    """Catches the long-running keeper dying at launch, or on any pass, because the tasks
    file is absent or half-written; that is an outage to report, not a failure."""
    damage, cause = BROKEN_TASK_FILES[case]
    damage(world.tasks_path)

    result = factory("keeper", "run", "--once", "--allow-temporary-home",
                     "--tasks", str(world.tasks_path), "--home", str(world.home))

    assert result.returncode == 0, result.stderr
    [outage] = read_events(world.home, "source-unreachable")
    assert outage["detail"]["cause"] == cause
    assert read_events(world.home, "start") == []


@pytest.fixture
def used_home(world, factory):
    """A home a keeper ``run`` has already used (one pass over an empty task list)."""
    result = factory("keeper", "run", "--once", "--allow-temporary-home",
                     "--tasks", str(world.tasks_path), "--home", str(world.home))
    assert result.returncode == 0, result.stderr
    return world.home


def listing(factory, home) -> dict:
    result = factory("keeper", "list", "--home", str(home), "--json")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_list_json_on_a_used_home_with_no_builds_is_the_promised_object(
        world, factory, used_home):
    """Catches a listing another tool cannot parse or that invents builds. The count of
    other load is whatever this machine really has, so only its type and the sum are held."""
    listed = listing(factory, used_home)

    assert set(listed) >= {"paused", "slots", "occupied", "foreign", "runs"}
    assert listed["paused"] is False and listed["runs"] == []
    assert isinstance(listed["slots"], int) and isinstance(listed["foreign"], int)
    assert listed["foreign"] >= 0 and listed["occupied"] == listed["foreign"]


@pytest.mark.parametrize("command", [
    ("say", "nosuch", "hello"),
    ("say", "--", "nosuch", "--force -x"),
    ("stop", "nosuch"),
    ("accept", "nosuch", "--by", "owner", "--source", "a chat"),
], ids=["say", "say-text-with-a-leading-dash", "stop", "accept"])
def test_an_unknown_workstream_is_refused_and_nothing_is_recorded(
        world, factory, used_home, command):
    """Catches a mistyped build name being accepted, a text that begins with a dash being
    taken for an option (a usage error instead of the message), and a refused command
    leaving a trace in the event log as if it had happened."""
    verb, *rest = command
    before = (used_home / "events.jsonl").read_bytes()

    result = factory("keeper", verb, "--home", str(used_home), *rest)

    assert result.returncode == 77, (result.stdout, result.stderr)
    lines = result.stderr.splitlines()
    assert lines[0].startswith(REFUSED + "unknown-workstream")
    assert [line for line in lines[1:] if line.strip()] == [], "no build is live here"
    assert (used_home / "events.jsonl").read_bytes() == before


def test_control_commands_from_another_process_are_honoured_by_a_keeper_on_that_home(
        world, factory, used_home):
    """Catches control commands that only change the process that ran them: a pause the
    keeper never sees, an acceptance that does not release the hold (or releases the wrong
    build), a listing that disagrees with the keeper, and a refusal that does not show the
    names that could have been meant."""
    world.add_task("t1", "alpha")
    world.add_task("t2", "beta")
    keeper = world.keeper()

    assert factory("keeper", "pause", "--home", str(used_home)).returncode == 0
    keeper.tick()
    assert world.driver.started == []
    assert listing(factory, used_home)["paused"] is True

    assert factory("keeper", "unpause", "--home", str(used_home)).returncode == 0
    keeper.tick()
    assert world.driver.started_names() == ["alpha", "beta"]

    listed = listing(factory, used_home)
    assert listed["paused"] is False
    assert listed["occupied"] == 2 + listed["foreign"]
    runs = {run["workstream"]: run for run in listed["runs"]}
    assert set(runs) == {"alpha", "beta"}
    alpha = runs["alpha"]
    assert (alpha["task"], alpha["state"], alpha["restarts"]) == ("t1", "held", 0)
    assert (alpha["branch"], alpha["question"]) == ("keeper/alpha", None)
    assert TIMESTAMP.match(alpha["since"])
    run_root = used_home / "runs" / "alpha"
    assert Path(alpha["run_root"]).resolve() == run_root.resolve()

    accept = ("keeper", "accept", "--home", str(used_home), "alpha",
              "--by", "owner", "--source", "the planning talk, 21:05")
    early = factory(*accept)
    assert (early.returncode, early.stderr) == (77, "factory keeper: refused: not-explained\n")
    (run_root / "validator-native-events.jsonl").write_text('{"event": "Stop"}\n')
    accepted = factory(*accept)
    assert accepted.returncode == 0, accepted.stderr
    keeper.tick()
    assert hold_state(run_root) == "accepted"
    assert hold_state(used_home / "runs" / "beta") == "held"
    assert world.states(keeper) == {"alpha": "working", "beta": "held"}
    [event] = read_events(used_home, "accepted")
    assert (event["workstream"], event["detail"]["by"], event["detail"]["source"]) == (
        "alpha", "owner", "the planning talk, 21:05")

    refused = factory("keeper", "accept", "--home", str(used_home), "gamma",
                      "--by", "owner", "--source", "a chat")
    assert refused.returncode == 77
    lines = refused.stderr.splitlines()
    assert lines[0].startswith(REFUSED + "unknown-workstream")
    assert sorted(line.strip() for line in lines[1:] if line.strip()) == ["alpha", "beta"]
    assert hold_state(used_home / "runs" / "beta") == "held"


@pytest.fixture
def stopped(tmp_path, fixture_coordinator_env, monkeypatch):
    """A home with one real stopped run, and the command line in the same environment."""
    world = RealRuns(tmp_path, monkeypatch)
    # A keeper in a process of its own has the real time, and both work on this home.
    world.clock.now = datetime.now(UTC)
    world.add_task("t1", "alpha")
    keeper = world.keeper()
    # As ``keeper run --tasks FILE`` does: a later command learns from the home what it reads.
    keeper.use(tasks=str(world.tasks_path.resolve()), synedrion=None)
    world.start_working(keeper, "alpha")
    world.head = world.build("alpha")
    keeper.stop("alpha")
    world.env = child_environment({**fixture_coordinator_env, "PATH": os.environ["PATH"],
                                   "GIT_CONFIG_GLOBAL": os.environ["GIT_CONFIG_GLOBAL"]})
    yield world
    world.crash()


def keeper_says(world, verb: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(keeper_command("keeper", verb, "--home", str(world.home), *args),
                          cwd=REPO_ROOT, env=world.env, capture_output=True, text=True,
                          timeout=120)


def test_retry_prints_the_new_name_alone_each_time_it_is_asked(stopped):
    """Catches a name that a script can't take from stdout, and a repeat that is an error or
    a second order."""
    first = keeper_says(stopped, "retry", "alpha")
    assert (first.returncode, first.stdout) == (0, "alpha-2\n"), first.stderr
    again = keeper_says(stopped, "retry", "alpha")
    assert (again.returncode, again.stdout) == (0, "alpha-2\n"), again.stderr
    assert len(read_events(stopped.home, "retry")) == 1


def test_both_listings_show_a_queued_retry(stopped):
    """Catches an order that only the person who gave it knows of."""
    before = json.loads(keeper_says(stopped, "list", "--json").stdout)
    assert before["retries"] == []
    assert [(run["retry_of"], run["retried_as"]) for run in before["runs"]] == [(None, None)]
    assert "alpha-2" not in keeper_says(stopped, "list").stdout
    assert keeper_says(stopped, "retry", "alpha").returncode == 0

    listed = json.loads(keeper_says(stopped, "list", "--json").stdout)
    [retry] = listed["retries"]
    assert (retry["task"], retry["name"], retry["retry_of"]) == ("t1", "alpha-2", "alpha")
    [run] = listed["runs"]
    assert (run["retry_of"], run["retried_as"]) == (None, "alpha-2")
    assert "alpha-2" in keeper_says(stopped, "list").stdout


def refused_retry(world, name: str) -> tuple[str, list[str]]:
    """The reason and the further lines of a refused ``retry``, which changed nothing."""
    files = [world.home / "keeper.json", world.home / "events.jsonl"]
    before = [path.read_bytes() for path in files]
    result = keeper_says(world, "retry", name)
    assert (result.returncode, result.stdout) == (77, ""), result.stderr
    assert [path.read_bytes() for path in files] == before
    first, *rest = result.stderr.splitlines()
    assert first.startswith(REFUSED)
    return first.removeprefix(REFUSED), [line.strip() for line in rest if line.strip()]


def test_retry_of_an_unknown_name_shows_the_names_that_can_be_retried(stopped):
    """Catches a mistyped name that leaves the operator to look for the right one."""
    assert refused_retry(stopped, "alhpa") == ("unknown-workstream", ["alpha"])


def test_retry_of_a_run_with_an_open_pull_request_shows_its_url(stopped):
    """Catches a refusal that does not say which pull request is in the way."""
    url = stopped.github.open("keeper/alpha", stopped.head, "Build alpha")
    assert refused_retry(stopped, "alpha") == ("pull-request-exists", [url])


def test_retry_of_a_live_run_is_refused(stopped):
    """Catches a second build beside one that still goes."""
    stopped.add_task("t2", "beta")
    stopped.keeper().tick()
    assert refused_retry(stopped, "beta") == ("running-here", [])


@contextmanager
def resident(world, seen: str, *options: str) -> Iterator[subprocess.Popen[str]]:
    """A real keeper process that holds this home, once it has recorded one more ``seen``."""
    earlier = len(read_events(world.home, seen))
    running = subprocess.Popen(
        keeper_command("keeper", "run", "--allow-temporary-home", *options,
                       "--tasks", str(world.tasks_path), "--home", str(world.home)),
        cwd=REPO_ROOT, env=world.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 60
        while len(read_events(world.home, seen)) == earlier:
            assert running.poll() is None, running.stderr.read()
            assert time.monotonic() < deadline, f"the keeper never recorded {seen}"
            time.sleep(0.02)
        yield running
        assert running.poll() is None, "the running keeper must be left running"
        running.send_signal(signal.SIGTERM)
        running.communicate(timeout=60)
    finally:
        if running.poll() is None:
            running.kill()
            running.communicate(timeout=30)


def test_a_retry_given_to_a_running_keeper_outlives_it(stopped):
    """Catches a command that is turned away by the running keeper's lock, and an order that
    the running keeper writes over when it ends. That keeper is offered nothing, so it can
    start no build; the next one on the home finds the task and starts it."""
    entries, stopped.entries = stopped.entries, []
    stopped.write_tasks()
    with resident(stopped, "keeper-started", "--every", "1"):
        given = keeper_says(stopped, "retry", "alpha")
        assert (given.returncode, given.stdout) == (0, "alpha-2\n"), given.stderr

    stopped.entries = entries
    stopped.write_tasks()
    stopped.clock.now = datetime.now(UTC)
    stopped.keeper().tick()
    assert stopped.launches == ["alpha", "alpha-2"]
    clone = stopped.home / "repos" / "alpha-2"
    assert git(clone, "rev-parse", "HEAD") == stopped.head


def test_the_next_pass_of_a_resident_keeper_starts_a_retry_given_meanwhile(stopped):
    """Catches a resident keeper that goes on from what it knew before the command, so that an
    order waits for its restart.

    A real keeper process would open real agent seats, so the resident is shown in two halves.
    One is a real process that holds the home's run lock throughout. Its one pass meets an
    unreadable tasks file, and its next is an hour away, so it starts nothing. The other is a
    keeper object that was there before the command and makes its own next pass after it."""
    keeper = stopped.keeper()
    keeper.tick()
    approved = stopped.tasks_path.read_bytes()
    stopped.tasks_path.write_text("{", encoding="utf-8")
    with resident(stopped, "source-unreachable", "--every", "3600"):
        given = keeper_says(stopped, "retry", "alpha")
        assert (given.returncode, given.stdout) == (0, "alpha-2\n"), given.stderr
        locked_out = keeper_says(stopped, "run", "--once", "--allow-temporary-home",
                                 "--tasks", str(stopped.tasks_path))
        assert locked_out.returncode == 75, "the home must still be held by that process"
        stopped.tasks_path.write_bytes(approved)
        stopped.clock.now = datetime.now(UTC)
        keeper.tick()
        assert stopped.launches == ["alpha", "alpha-2"]
    clone = stopped.home / "repos" / "alpha-2"
    assert git(clone, "rev-parse", "HEAD") == stopped.head
