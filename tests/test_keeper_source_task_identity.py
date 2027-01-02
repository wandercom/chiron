"""Regression for F-chiron-fin-keeper-source-task-identity-1.

Ordinary task IDs belong to a source. Workstream names belong to the home.
World supplies a scripted driver with free slots and no pull requests, a fixed
clock and ample disk. Both file sources, their claims and Keeper's home are real.
"""

import json
import os
import subprocess

import pytest

from harness.keeper import FileSource, Refused, ReleasePending
from tests.keeper_support import (
    EVENT_SCHEMA,
    ORDER,
    REPO_ROOT,
    SPECIFICATION,
    TASKS_SCHEMA,
    World,
    keeper_command,
    make_handover,
    sha256_file,
)


def select_source(world, path):
    source = FileSource(path, clock=world.clock)
    keeper = world.keeper(source=source, slots=2)
    keeper.use(tasks=str(path), synedrion=None)
    return keeper


@pytest.fixture
def world(tmp_path, fixture_coordinator_env):
    world = World(tmp_path)
    world.add_task("t1", "alpha")
    keeper = select_source(world, world.tasks_path)
    keeper.tick()
    assert world.driver.started_names() == ["alpha"]
    assert world.source().holder("t1") == world.worker
    return world


def other_tasks(world, task_id="t1", workstream="beta"):
    """Offer independent work in the same repository, with its own approved handover."""
    folder = make_handover(world.root / "handover-b", workstream)
    task = {
        **world.entries[0], "id": task_id, "workstream": workstream,
        "title": f"Build {workstream}",
        "specification": {"file": SPECIFICATION, "sha256": sha256_file(folder / SPECIFICATION)},
        "handover": {"dir": str(folder), "order": list(ORDER)},
    }
    path = world.root / "B.json"
    path.write_text(json.dumps({"schema": TASKS_SCHEMA, "tasks": [task]}), encoding="utf-8")
    return path


@pytest.fixture
def released(world):
    keeper = world.keeper()
    keeper.stop("alpha")
    assert world.states(keeper) == {"alpha": "stopped"}
    assert keeper.list()["occupied"] == 0
    assert world.source().holder("t1") is None
    assert world.ready_ids() == ["t1"]
    return world


def factory_keeper(world, *args):
    """Use the package entry point so the exit status and persisted view reach a new process."""
    return subprocess.run(
        keeper_command("keeper", *args, "--home", str(world.home)),
        cwd=world.root,
        env={
            "PATH": os.defpath, "HOME": str(world.root), "PYTHONPATH": str(REPO_ROOT),
            "PYTHONSAFEPATH": "1", "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True, text=True, timeout=30,
    )


def listing(world):
    result = factory_keeper(world, "list", "--json")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("task_id", ["t1", "t2"], ids=["same-id", "distinct-id-control"])
def test_previous_source_cannot_suppress_a_ready_task(released, task_id):
    """Catch a skipped or repeated beta launch, or history reassigned to B."""
    world = released
    path = other_tasks(world, task_id)
    source = FileSource(path, clock=world.clock)
    assert [(task.id, task.workstream) for task in source.ready()] == [(task_id, "beta")]

    keeper = select_source(world, path)
    keeper.tick()
    first_pass = world.driver.started_names()
    keeper.tick()

    assert first_pass == ["alpha", "beta"]
    assert world.driver.started_names() == ["alpha", "beta"]
    assert world.driver.resumed == []
    assert world.events("start-refused") == []
    assert [(e["schema"], e["task"], e["workstream"]) for e in world.events("start")] == [
        (EVENT_SCHEMA, "t1", "alpha"), (EVENT_SCHEMA, task_id, "beta"),
    ]
    assert source.holder(task_id) == world.worker
    assert world.source().holder("t1") is None
    claims = json.loads(path.with_name(path.name + ".claims").read_text(encoding="utf-8"))
    assert claims[task_id]["worker"] == world.worker
    view = listing(world)
    assert view["copy_of"] == str(path)
    assert sorted((r["workstream"], r["task"], r["state"], r["planned_by"])
                  for r in view["runs"]) == [
        ("alpha", "t1", "stopped", str(world.tasks_path)),
        ("beta", task_id, "held", str(path)),
    ]


@pytest.mark.parametrize("legacy", [False, True], ids=["reselect", "return-to-legacy-source"])
def test_reselecting_the_same_source_does_not_rebuild_t1(released, legacy):
    """Neither a source round trip nor a new name makes A's stopped task fresh work."""
    world = released
    if legacy:
        # Older homes recorded the source once, without a planner on each run.
        state = world.home / "keeper.json"
        saved = json.loads(state.read_text(encoding="utf-8"))
        assert saved["source"] == str(world.tasks_path)
        saved["runs"]["alpha"].pop("planned_by", None)
        state.write_text(json.dumps(saved), encoding="utf-8")
        path = other_tasks(world)
        other = select_source(world, path)
        assert other.list()["copy_of"] == str(path)
        assert world.run(other, "alpha")["planned_by"] == str(world.tasks_path)

    keeper = select_source(world, world.tasks_path)
    keeper.tick()
    # An unused name rules out a name collision hiding a broken duplicate check.
    world.entries[0]["workstream"] = "beta"
    world.write_tasks()
    keeper.tick()

    assert world.driver.started_names() == ["alpha"]
    assert world.driver.resumed == []
    assert world.states(keeper) == {"alpha": "stopped"}
    assert world.run(keeper, "alpha")["planned_by"] == str(world.tasks_path)
    assert world.ready_ids() == ["t1"]
    assert world.events("start-refused") == []


@pytest.mark.parametrize("task_id", ["t1", "t2"])
def test_switching_sources_does_not_free_a_workstream_name(released, task_id):
    """The new source must see a collision instead of silence or a second alpha."""
    world = released
    path = other_tasks(world, task_id, workstream="alpha")
    keeper = select_source(world, path)
    keeper.tick()
    keeper.tick()

    refusals = world.events("start-refused")
    assert [(e["task"], e["workstream"], e["detail"]["reason"]) for e in refusals] == [
        (task_id, "alpha", "name-in-use"),
    ]
    assert world.driver.started_names() == ["alpha"]
    assert FileSource(path, clock=world.clock).holder(task_id) is None
    assert world.run(keeper, "alpha")["planned_by"] == str(world.tasks_path)


@pytest.mark.parametrize("pending_release", [False, True], ids=["live", "pending-release"])
def test_outstanding_work_refuses_the_switch(world, pending_release):
    """A refused switch must report another-source, exit 77 and leave A in charge."""
    path = other_tasks(world)
    keeper = world.keeper()
    if pending_release:
        offline = world.tasks_path.rename(world.root / "offline.json")
        with pytest.raises(ReleasePending):
            keeper.stop("alpha")
        offline.rename(world.tasks_path)
        assert world.states(keeper) == {"alpha": "stopped"}
        assert world.source().holder("t1") == world.worker

    with pytest.raises(Refused) as blocked:
        select_source(world, path)
    assert blocked.value.reason == "another-source"
    command = ["run", "--once", "--allow-temporary-home", "--tasks", str(path)]
    refused = factory_keeper(world, *command)
    assert refused.returncode == 77, refused.stderr
    assert "another-source" in refused.stderr
    assert listing(world)["copy_of"] == str(world.tasks_path)
    assert world.source().holder("t1") == world.worker
    assert FileSource(path, clock=world.clock).holder("t1") is None

    keeper.stop("alpha")
    assert world.source().holder("t1") is None
    keeper.pause()  # Exercise the successful CLI switch without launching real agents.
    switched = factory_keeper(world, *command)
    assert switched.returncode == 0, switched.stderr
    assert listing(world)["copy_of"] == str(path)
