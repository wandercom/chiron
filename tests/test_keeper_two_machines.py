"""Two machines and one real Synedrion ledger, after the first machine's keeper has died.

Real: the ledger's own service over loopback, both keepers, the first keeper's process,
startup, tmux, the seats' processes and the teardown. The service's clock is moved past the
end of the claim. Set FACTORY_TEST_SYNEDRION to a Synedrion checkout to run it. The checkout
is a second repository, so this suite cannot bring its own.
"""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime

import pytest

from harness import keeper_settings, keeper_synedrion, run_lifecycle, run_record
from harness.keeper import FactoryDriver, Keeper, Refused
from tests.keeper_support import ORDER, SPECIFICATION, World, make_handover, sha256_file
from tests.test_run_lifecycle import BASE, FIRST_KEEPER, _kill_watcher

SYNEDRION = os.environ.get("FACTORY_TEST_SYNEDRION")  # read before a test cleans its environment
LEASE = keeper_settings.SHORTEST_LEASE
SERVICE = """
import datetime, pathlib, sys
checkout, ahead, *rest = sys.argv[1:]
sys.path.insert(0, checkout)
from synedrion import cli
cli.clock = lambda: (datetime.datetime.now(datetime.timezone.utc)
                     + datetime.timedelta(seconds=float(pathlib.Path(ahead).read_text())))
from synedrion import service
service.main("serve", rest)
"""


@pytest.fixture
def ledger(tmp_path):
    """A running service with one approved task, and the settings of two machines."""
    if not SYNEDRION:
        pytest.skip("needs FACTORY_TEST_SYNEDRION")
    store = str(tmp_path / "store")

    def synedrion(*words):
        command = [sys.executable, f"{SYNEDRION}/bin/synedrion", "--store", store, *words]
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        return json.loads(done.stdout)

    folder = make_handover(tmp_path / "handover", "alpha")
    specification = folder / SPECIFICATION
    for words in (
        ["init"],
        ["goal", "add", "g", "--result", "Fees are visible"],
        ["contribution", "add", "c", "--goal", "g", "--repo", "shop", "--engineer", "ada"],
        ["goal", "approve", "g", "--by", "ada", "--words", "Yes", "--where", "talk",
         "--said-at", datetime.now(UTC).isoformat(), "--spec", str(specification),
         "--spec-sha256", sha256_file(specification), "--finish", '["Guests see the fee"]',
         "--repos", "shop", "--handover", str(folder)],
        ["task", "add", "alpha", "--repo", "shop", "--title", "Fees", "--paths", "src",
         "--contribution", "c", "--item", "1"],
        ["approver", "add", "ada"],
    ):
        assert synedrion(*words)["ok"], words
    names = ("mac-1", "mac-2", "ada")
    digests = [hashlib.sha256(f"fixture-{name}-0123456789".encode()).hexdigest()
               for name in names]
    callers = tmp_path / "callers.json"
    callers.write_text(json.dumps({"callers": [
        {"name": name, "token_sha256": digest}
        for name, digest in zip(names, digests, strict=True)]}))
    callers.chmod(0o600)
    ahead = tmp_path / "ahead"
    ahead.write_text("0")
    server = subprocess.Popen(
        [sys.executable, "-c", SERVICE, SYNEDRION, str(ahead), "--store", store,
         "--callers", str(callers), "--port", "0"], stdout=subprocess.PIPE, text=True)
    url = f"http://127.0.0.1:{json.loads(server.stdout.readline())['port']}"

    def settings(world, name):
        home = tmp_path / f"settings-{name}"
        home.mkdir()
        (home / "token").write_text(f"fixture-{name}-0123456789")
        (home / "synedrion.json").write_text(json.dumps({
            "url": url, "token_file": str(home / "token"),
            "ledger_account": pwd.getpwuid(os.geteuid()).pw_name, "worker": name, "engineer": "ada",
            "model": name, "repos": {"shop": str(world.repo)}, "handover_order": list(ORDER)}))
        return home / "synedrion.json"

    yield synedrion, settings, lambda seconds: ahead.write_text(str(seconds))
    server.kill()
    server.wait()


@pytest.fixture
def left_alone(tmp_path, monkeypatch, fixture_coordinator_env, ledger):
    """A run whose keeper and watcher are both dead while its seats work on."""
    _, settings, ahead = ledger
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    binary = tmp_path / "bin"
    binary.mkdir()
    for name in ("codex", "agy"):
        (binary / name).write_text(
            "#!/bin/sh\ncase \"$*\" in *--help*|*--version*) exit 0;; esac\n"
            "trap '' TERM HUP\nwhile :; do sleep 1; done\n")
        (binary / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{binary}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("TMUX_TMPDIR", "/tmp")
    world = World(tmp_path, worker="mac-1")
    mine = settings(world, "mac-1")
    root = world.home / "runs" / "alpha"
    subprocess.run(
        [sys.executable, "-c", FIRST_KEEPER, str(world.home), str(mine),
         str(tmp_path / "marker"), "0", str(LEASE), "started"], cwd=BASE, check=True,
        env={**os.environ, "PYTHONPATH": str(BASE)}, timeout=60)
    _, doc = run_record.load(root.parent, root.name)
    try:
        _kill_watcher(root)
        ahead(LEASE + 1)
        yield world, mine, lambda: bool(run_lifecycle._live(
            root, doc, run_lifecycle._processes()))
    finally:
        run_lifecycle.stop_unfinished(root, doc)


def test_only_a_verified_stop_on_its_own_machine_moves_the_task_on(left_alone, ledger):
    """Catches a second build beside the first through any word but that: a general release,
    one for another run, one from the other machine, and break-glass for a guessed run."""
    world, mine, alive = left_alone
    synedrion, settings, _ = ledger
    second = world.sibling("keeper-home-b", "mac-2")
    source, _ = keeper_synedrion.load(settings(second, "mac-2"))
    rival = second.keeper(source=source)
    rival.tick()
    [waits] = rival.list()["silent"]
    assert waits["holder"] == "mac-1"

    home, _ = keeper_synedrion.load(mine)
    ada, _ = keeper_synedrion.load(settings(second, "ada"))
    word = {"note": "I looked, and it stopped", "branch": "b"}
    for refused in (
        lambda: home.release("alpha", "mac-1", **word),
        lambda: home.release("alpha", "mac-1", **word, stopped="alpha-0"),
        lambda: home.done("alpha", "mac-1", evidence="it is over", commit="0" * 40),
        lambda: source.release("alpha", "mac-2", **word, stopped=waits["run"]),
        lambda: ada.break_glass("alpha", run="alpha-0", by="ada", why="guess"),
        lambda: rival.break_glass("alpha", run=waits["run"], by="mac-2", why="no approver"),
    ):
        with pytest.raises(Refused, match="stop-not-verified|not-holder|not-approver"):
            refused()
    rival.tick()
    assert alive() and second.driver.start_attempts == []

    Keeper(world.home, home, FactoryDriver(world.home), worker="mac-1",
           allow_temporary_home=True).stop("alpha")
    assert not alive()
    rival.tick()
    assert second.driver.started_names() == ["alpha"]
    kinds = [event["kind"] for event in synedrion("events", "--task", "alpha")["events"]]
    assert "break-glass" not in kinds


def test_break_glass_overlaps_and_says_so(left_alone, ledger):
    """Catches the override passing for a verified stop in the ledger's own record."""
    _, _, alive = left_alone
    synedrion, settings, _ = ledger
    second = left_alone[0].sibling("keeper-home-b", "mac-2")
    source, _ = keeper_synedrion.load(settings(second, "mac-2"))
    ada, _ = keeper_synedrion.load(settings(second, "ada"))
    rival = second.keeper(source=source)
    rival.tick()
    [waits] = rival.list()["silent"]
    ada.break_glass("alpha", run=waits["run"], by="ada", why="that laptop is lost")
    rival.tick()
    assert second.driver.started_names() == ["alpha"] and alive()
    [event] = [e for e in synedrion("events", "--task", "alpha")["events"]
               if e["kind"] == "break-glass"]
    said = {"run": waits["run"], "by": "ada", "why": "break-glass", "may_overlap": True,
            "reason": "that laptop is lost"}
    assert {key: event["detail"][key] for key in said} == said


def test_a_run_from_before_the_upgrade_moves_on_without_breaking_the_glass(left_alone, ledger,
                                                                         tmp_path):
    """Catches an upgrade that strands the claims it finds. The store and the keeper's state
    are set back to what the older version wrote: a claim kept for a run without a name."""
    world, mine, alive = left_alone
    synedrion, settings, _ = ledger
    state = world.home / "keeper.json"
    kept = json.loads(state.read_text())
    name = kept["runs"]["alpha"].pop("run")
    del kept["runs"]["alpha"]["stopped"]
    state.write_text(json.dumps(kept))
    store = sqlite3.connect(tmp_path / "store")
    with store:
        changed = store.execute(
            "UPDATE records SET data = replace(data, ?, 'true') WHERE category = 'task' "
            "AND instr(data, ?)", (json.dumps(name), f'"keep": {json.dumps(name)}'))
        assert changed.rowcount == 1
    store.close()

    second = world.sibling("keeper-home-b", "mac-2")
    source, _ = keeper_synedrion.load(settings(second, "mac-2"))
    rival = second.keeper(source=source)
    rival.tick()
    assert alive() and second.driver.start_attempts == []
    home, _ = keeper_synedrion.load(mine)
    Keeper(world.home, home, FactoryDriver(world.home), worker="mac-1",
           allow_temporary_home=True).stop("alpha")
    assert not alive()
    rival.tick()
    assert second.driver.started_names() == ["alpha"]
    kinds = [event["kind"] for event in synedrion("events", "--task", "alpha")["events"]]
    assert "break-glass" not in kinds
