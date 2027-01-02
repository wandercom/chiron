"""Waiting notices belong to the last copy of the selected local source."""

import json
import random

import pytest

from harness import keeper_cli
from harness.keeper import FileSource, Keeper, Refused
from tests.keeper_support import (
    APPROVAL,
    ORDER,
    SPECIFICATION,
    TASKS_SCHEMA,
    Clock,
    ScriptedDriver,
    iso,
)


def task_file(root, name):
    task = {
        "id": name, "workstream": name, "title": f"Build {name}",
        "repo": str(root), "goal": "g1", "after": [], "approval": APPROVAL,
        "specification": {"file": SPECIFICATION, "sha256": "a" * 64},
        "handover": {"dir": str(root), "order": list(ORDER)},
    }
    path = root / f"{name}.json"
    path.write_text(json.dumps({"schema": TASKS_SCHEMA, "tasks": [task]}))
    return path


class Home:
    def __init__(self, root):
        self.home = root / "home"
        self.state = self.home / "keeper.json"
        self.clock = Clock()
        self.driver = ScriptedDriver(self.home)
        self.a = task_file(root, "bevel")
        self.b = task_file(root, "hinge")

    def source(self, path):
        return FileSource(path, clock=self.clock)

    def open(self, path):
        return Keeper(self.home, self.source(path), self.driver, worker="shop",
                      clock=self.clock, allow_temporary_home=True)

    def select(self, path):
        keeper = self.open(path)
        keeper.use(tasks=str(path), synedrion=None)
        return keeper


@pytest.fixture
def site(tmp_path):
    site = Home(tmp_path)
    source = site.source(site.a)
    source.claim("bevel", "bench", branch="bevel", lease_seconds=60, keep="bevel-1")
    site.clock.advance(61)
    site.select(site.a).tick()
    [notice] = source.silent()
    assert (notice["task"], notice["holder"], notice["run"]) == ("bevel", "bench", "bevel-1")
    assert site.open(site.a).list()["silent"] == [notice]
    return site


def display(site, capsys, *options):
    assert keeper_cli.main(["list", "--home", str(site.home), *options]) == 0
    return capsys.readouterr().out


def check_views(site, keeper, path, copied, notices, capsys):
    live = keeper.list()
    saved = json.loads(site.state.read_text())
    reopened = site.open(path).list()
    listed = json.loads(display(site, capsys, "--json"))
    compact = display(site, capsys)
    for view in (live, reopened, listed):
        assert (view["copy_of"], view["copied_at"]) == (str(path), copied)
    assert f"copy_of={path}" in compact
    assert f"copied_at={copied}" in compact
    waits = [line for line in compact.splitlines() if "waits_for=" in line]
    expected = [
        f"waits_for={row['holder']} task={row['task']} run={row['run']} since={row['since']}"
        for row in notices
    ]
    actual = {
        "live": live["silent"], "reopened": reopened["silent"], "json": listed["silent"],
        "saved": saved.get("silent", []), "compact": waits,
    }
    assert actual == {
        "live": notices, "reopened": notices, "json": notices, "saved": notices,
        "compact": expected,
    }


def test_switch_before_refresh(site, capsys):
    assert site.open(site.a).list()["runs"] == []
    assert site.source(site.b).silent() == []
    assert [task.id for task in site.source(site.b).ready()] == ["hinge"]
    check_views(site, site.select(site.b), site.b, None, [], capsys)


def test_reselect_keeps_notice(site, capsys):
    copied = iso(site.clock())
    site.clock.advance(5)
    check_views(site, site.select(site.a), site.a, copied, site.source(site.a).silent(), capsys)


def save_run(site, state):
    data = json.loads(site.state.read_text())
    data["runs"]["rail"] = {
        "workstream": "rail", "task": "rail", "state": state, "since": iso(site.clock()),
        "run": "rail-1", "planned_by": str(site.a),
    }
    site.state.write_text(json.dumps(data))


def test_refused_switch_preserves_view(site, capsys):
    save_run(site, "working")
    before = site.open(site.a).list()
    saved = json.loads(site.state.read_text())
    other = site.open(site.b)
    with pytest.raises(Refused) as caught:
        other.use(tasks=str(site.b), synedrion=None)
    assert caught.value.reason == "another-source"
    assert json.loads(site.state.read_text()) == saved
    assert site.open(site.a).list() == before
    check_views(site, site.open(site.a), site.a, iso(site.clock()), site.source(site.a).silent(),
                capsys)


def test_history_keeps_original_planner(site, capsys):
    save_run(site, "stopped")
    keeper = site.select(site.b)
    listed = json.loads(display(site, capsys, "--json"))
    for view in (keeper.list(), site.open(site.b).list(), listed):
        assert view["copy_of"] == str(site.b)
        [run] = view["runs"]
        assert (run["workstream"], run["state"], run["planned_by"]) == (
            "rail", "stopped", str(site.a)
        )


@pytest.mark.parametrize("seed", range(10))
def test_source_sequences(site, seed):
    """Only refresh can repopulate a copy, even when returning to a former source."""
    rng = random.Random(seed)
    path = site.a
    keeper = site.open(path)
    copied = iso(site.clock())
    site.source(site.b).claim("hinge", "rack", branch="hinge", lease_seconds=60, keep="hinge-1")
    site.clock.advance(61)
    notices = {p: site.source(p).silent() for p in (site.a, site.b)}
    differences = []
    for step in range(50):
        action = rng.choice(("switch", "reselect", "refresh", "reopen", "list"))
        if action == "switch":
            path = site.b if path == site.a else site.a
            keeper = site.select(path)
            copied = None
        elif action == "reselect":
            keeper = site.select(path)
        elif action == "refresh":
            site.clock.advance(1)
            keeper.tick()
            copied = iso(site.clock())
        elif action == "reopen":
            keeper = site.open(path)
        expected = notices[path] if copied else []
        for label, reader in (("live", keeper), ("reopened", site.open(path))):
            view = reader.list()
            assert (view["copy_of"], view["copied_at"]) == (str(path), copied)
            if view["silent"] != expected:
                differences.append((step, action, label, path.name, expected, view["silent"]))
    # Finish all 50 actions even if an earlier switch leaked a notice.
    assert differences[:1] == []
