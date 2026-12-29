"""A stopped keeper passes typed CI commit evidence and drafts it, never validates it.

Only an in-memory call double and scripted run observations; no network or worker.
"""
import json

import pytest

from harness import keeper_driver, keeper_synedrion, run_lifecycle
from harness.keeper_source import Refused
from tests.keeper_support import ORDER, World
from tests.test_keeper_synedrion import Service, offer

HEAD = "a" * 40
LINK = "https://github.com/fixture/orchard/pull/1"


def record(root, *, head=HEAD, track=HEAD, url=LINK, state="SUCCESS"):
    (root / run_lifecycle.TRACK).write_text(json.dumps({"url": LINK, "head": track}))
    (root / run_lifecycle.TERMINAL).write_text(json.dumps({
        "outcome": "ci-green",
        "evidence": {
            "pr": {"url": url, "head": head},
            "checks": [{"name": "test", "state": state}],
        },
    }))


def test_driver_reads_complete_commit_from_structured_evidence(tmp_path):
    record(tmp_path)
    found = keeper_driver.completion(tmp_path)
    assert found is not None
    assert found.commit == HEAD
    assert found.evidence == f"required checks green on {LINK} at {HEAD}"


@pytest.mark.parametrize("head,track,url", [
    ("a" * 7, HEAD, LINK),
    ("b" * 40, HEAD, LINK),
    (HEAD, HEAD, "https://github.com/fixture/orchard/pull/2"),
    (None, HEAD, LINK),
])
def test_driver_does_not_forge_a_commit_from_incomplete_or_mismatched_metadata(
    tmp_path, head, track, url,
):
    record(tmp_path, head=head, track=track, url=url)
    found = keeper_driver.completion(tmp_path)
    assert found is not None
    assert (found.evidence, found.commit, found.issue) == (
        None, None, "completion-evidence-invalid",
    )


@pytest.mark.parametrize("commit", [None, "a" * 7, HEAD.upper()])
def test_remote_source_rejects_missing_or_noncanonical_commit_before_call(commit):
    calls = []
    source = keeper_synedrion.SynedrionSource(
        lambda path, body: calls.append((path, body)), engineer="fixture",
        model="fixture", repos={}, handover_order=ORDER,
    )
    with pytest.raises(Refused, match="commit-needed"):
        source.done("task", "worker", evidence=f"checks green at {HEAD}", commit=commit)
    assert calls == []


@pytest.fixture
def mocked(tmp_path):
    world = World(tmp_path, worker="mac-1")
    service = Service()
    state = {"deny": None}

    def call(path, body):
        service.calls.append((path, body, None))
        if path == "done" and state["deny"]:
            return {"ok": False, "reason": state["deny"]}
        return service.answer(path, body)[1]

    source = keeper_synedrion.SynedrionSource(
        call, engineer="ada", model="fixture", repos={"shop": world.repo},
        handover_order=ORDER,
    )
    offer(world, service, "one")
    keeper = world.keeper(source=source)
    world.start_working(keeper, "one")
    return world, service, state, keeper


@pytest.mark.parametrize("reason", [
    "no-draft", "wrong-commit", "not-validated", "commit-needed", "contract-not-landed",
    "coding-waits",
])
def test_what_the_ledger_still_lacks_holds_the_stopped_run_until_accepted(mocked, reason):
    world, service, state, keeper = mocked
    state["deny"] = reason
    world.driver.finish("one")
    world.driver.runs["one"].completed_commit = HEAD
    keeper.tick()
    [sent] = service.bodies("done")
    assert sent["commit"] == HEAD
    assert sent["stopped"] == service.claims["one"]["keep"]
    held = world.run(keeper, "one")
    assert (held["state"], held["reason"]) == ("undecided", reason)
    assert world.events("finished") == []
    assert service.bodies("release") == []
    assert {path for path, _, _ in service.calls if path.startswith("receipt")} == {
        "receipt/draft"}

    # Only the mock ledger's decision changes. Chiron did not record validation.
    state["deny"] = None
    world.pass_time(keeper, 400)
    assert world.run(keeper, "one")["state"] == "finished"
    assert service.claims == {}
    assert len(world.events("finished")) == 1
    assert service.bodies("done")[-1]["commit"] == HEAD


def test_free_text_does_not_supply_a_commit_even_with_a_hash_in_the_prose(mocked):
    world, service, _, keeper = mocked
    world.driver.finish("one")
    world.driver.runs["one"].completed = f"checks green at {HEAD}"
    keeper.tick()
    held = world.run(keeper, "one")
    assert (held["state"], held["reason"]) == ("undecided", "commit-needed")
    assert service.bodies("done") == []
    assert service.bodies("release") == []
    assert service.claims
    assert world.events("finished") == []


def test_existing_pull_completion_carries_the_same_commit(mocked):
    from harness.keeper_pull import PullRequest

    world, service, _, keeper = mocked
    world.driver.close("one")
    world.driver.pulls["one"] = PullRequest(
        LINK, HEAD, "OPEN", False, completed="green", completed_commit=HEAD,
    )
    keeper.tick()
    [sent] = service.bodies("done")
    assert sent["commit"] == HEAD
    assert world.run(keeper, "one")["state"] == "finished"
    assert service.bodies("release") == []


def test_failed_required_check_is_not_complete_commit_evidence(tmp_path):
    record(tmp_path, state="FAILURE")
    found = keeper_driver.completion(tmp_path)
    assert found is not None
    assert (found.evidence, found.commit, found.issue) == (
        None, None, "completion-evidence-invalid",
    )


def test_contradictory_structured_evidence_holds_local_file_source(tmp_path):
    world = World(tmp_path)
    world.add_task("one", "one")
    world.add_task("two", "two", after=("one",))
    keeper = world.keeper(slots=1)
    world.start_working(keeper, "one")
    # The real driver reads the fixture terminal/track record. Running the
    # keeper is otherwise scripted; it cannot start a real seat or contact GitHub.
    name = world.driver.started_names()[0]
    root = world.home / "runs" / name
    record(root, state="FAILURE")
    seen = keeper_driver.FactoryDriver(world.home).observe(name)
    assert (seen.final, seen.completed, seen.completion_issue) == (
        True, None, "completion-evidence-invalid",
    )
    world.driver.close(name)
    world.driver.runs[name].completion_issue = seen.completion_issue
    keeper.tick()
    held = world.run(keeper, name)
    assert (held["state"], held["reason"]) == (
        "undecided", "completion-evidence-invalid",
    )
    assert world.events("finished") == []
    assert world.holder("one") == world.worker
    assert world.driver.started_names() == [name]


def test_absent_legacy_typed_evidence_keeps_descriptive_file_source_compatibility(tmp_path):
    (tmp_path / run_lifecycle.TERMINAL).write_text(json.dumps({
        "outcome": "ci-green",
        "evidence": {"pr": {"url": "https://fixture.example/pull/1", "head": "abc"}},
    }))
    found = keeper_driver.completion(tmp_path)
    assert found is not None
    assert (found.evidence, found.commit, found.issue) == (
        "required checks green on https://fixture.example/pull/1 at abc", None, None,
    )


def test_pull_readback_with_contradictory_evidence_reports_hold(tmp_path, monkeypatch):
    from harness import keeper_pull

    root = tmp_path / "runs" / "one"
    root.mkdir(parents=True)
    record(root, state="FAILURE")
    monkeypatch.setattr(
        keeper_pull, "recorded", lambda root: keeper_pull.PullRequest(LINK, HEAD, "OPEN", False),
    )
    with pytest.raises(keeper_pull.Undecided, match="completion-evidence-invalid"):
        keeper_driver.FactoryDriver(tmp_path).pull_request("one")
