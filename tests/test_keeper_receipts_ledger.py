"""One request, from its claim to the task that waited for it, through the real ledger.

Real: the ledger's own service over loopback on a throwaway store, the keeper, its driver, the
run record and its ``pr`` command, the Validator's ``validate_candidate``, git and teardown.
Doubles: ``gh``, the seats (scripted here) and the keeper's clock.

The independent validation comes from a second Validator: a separate process with its own token,
clone and run. It checks the drafted commit with ``validate_candidate`` and sends what the result
file of that check says. It reads nothing of the first run, and the keeper is not given its token.
Still simulated: both work on this machine's one account, so this shows the path and not a real
separation, and a script stands where an agent would judge the work.

Set FACTORY_TEST_SYNEDRION to a Synedrion checkout to run it.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from harness import keeper_synedrion
from tests.keeper_github import RealRuns
from tests.test_keeper_receipts import BAD, GOOD, REPO_ROOT
from tests.test_keeper_two_machines import ledger  # noqa: F401 - the shared service fixture

CHECKER = """
import json, pathlib, shlex, subprocess, sys, urllib.error, urllib.request
harness, settings, home, remote, task, job = sys.argv[1:]
sys.path.insert(0, harness)
from harness import run_record
home = pathlib.Path(home)
clone, runs = home / "clone", home / "runs"
settings = json.loads(pathlib.Path(settings).read_text())

def ask(path, **body):
    token = pathlib.Path(settings["token_file"]).read_text().strip()
    request = urllib.request.Request(
        settings["url"] + "/v1/" + path, json.dumps(body).encode(),
        {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(request))
    except urllib.error.HTTPError as refusal:
        return json.load(refusal)

commit = [r for r in ask("task/show", task=task)["task"]["receipts"]
          if r["kind"] == "draft"][-1]["commit"]
subprocess.run(["git", "clone", "--quiet", remote, clone], check=True)
runs.mkdir()
run_record.create(runs, "second", clone, b"Check the drafted commit.")
subprocess.run([sys.executable, harness + "/harness/validate_candidate.py", "second", commit,
                "--runs", runs, "--repo", clone, "--", "sh", "-c", job], stdout=sys.stderr)
[path] = runs.glob("second/validation/*/result.json")
result = json.loads(path.read_text())
jobs = [{"name": shlex.join(result["command"]),
         "result": "passed" if result["status"] == "tests-passed" else result["status"]}]
print(json.dumps(ask("receipt/validated", task=task, commit=result["candidate"]["commit"],
                     jobs=json.dumps(jobs))))
"""


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch, ledger):  # noqa: F811
    synedrion, settings, _ = ledger
    world = RealRuns(tmp_path, monkeypatch)
    world.worker, world.synedrion = "mac-1", synedrion
    world.mine, world.checker = settings(world, "mac-1"), settings(world, "mac-2")
    synedrion("task", "add", "beta", "--repo", "shop", "--title", "Totals", "--paths", "src",
              "--contribution", "c", "--item", "1", "--after", "alpha")
    yield world
    world.crash()


def keeper_for(world):
    return world.keeper(source=keeper_synedrion.load(world.mine)[0])


def offered(world):
    return [row["task"]["id"] for row in world.synedrion("view", "offers")["offers"]]


def receipts(world, name="alpha"):
    task = world.synedrion("task", "show", name)["task"]
    return [(row["kind"], row["by"], row["commit"]) for row in task.get("receipts", [])]


def built(world, command, name="alpha"):
    """Claimed, accepted, built, checked by its Validator, and opened as a ready change."""
    assert offered(world) == [name]
    keeper = keeper_for(world)
    world.start_working(keeper, name)
    commit = world.build(name)
    checked = subprocess.run(
        [sys.executable, str(REPO_ROOT / "harness" / "validate_candidate.py"), name, commit,
         "--runs", str(world.home / "runs"), "--repo", str(world.home / "repos" / name),
         "--", "sh", "-c", command], capture_output=True, text=True, timeout=60)
    print(checked.stdout.splitlines()[0:2])
    assert world.publish(name, commit).returncode == 0
    world.github.change(1, draft=False, checks="SUCCESS")
    world.close(name)
    world.pass_time(keeper, 200)
    return keeper, commit


def independently(world, command, name="alpha"):
    home = world.root / "second-validator"
    home.mkdir()
    done = subprocess.run(
        [sys.executable, "-I", "-c", CHECKER, str(REPO_ROOT), str(world.checker), str(home),
         str(world.home / "repos" / name), name, command],
        capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def show(world, keeper, label):
    listed = world.run(keeper, "alpha")
    print(json.dumps(dict(
        at=label, run=listed["state"], reason=listed["reason"], receipts=receipts(world),
        task=world.synedrion("task", "show", "alpha")["task"]["state"], offered=offered(world))))


def test_a_request_goes_through_to_the_task_that_waits_for_it(world):
    keeper, commit = built(world, GOOD)
    show(world, keeper, "built, and the run's own Validator passed it")
    assert receipts(world) == [("draft", "mac-1", commit)]
    assert world.run(keeper, "alpha")["reason"] == "needs-independent-validation"

    answer = independently(world, GOOD)
    print(json.dumps(answer))
    [job] = answer["receipt"]["jobs"]
    [file] = world.root.glob("second-validator/runs/second/validation/*/result.json")
    written = json.loads(file.read_text())
    assert (written["status"], written["candidate"]["commit"]) == ("tests-passed", commit)
    assert job == {"name": "sh -c 'grep -q built app.py'", "result": "passed"}
    show(world, keeper, "validated by somebody else")
    world.pass_time(keeper, 200)
    show(world, keeper, "after the keeper's next look")
    assert world.run(keeper, "alpha")["state"] == "finished"
    assert offered(world) == [], "beta waits for the merge"

    merged = world.synedrion("receipt", "merged", "alpha", "--by", "ada", "--commit", commit,
                             "--merge-commit", "e" * 40)
    assert merged["ok"]
    show(world, keeper, "merged")
    assert offered(world) == ["beta"]
    assert receipts(world) == [("draft", "mac-1", commit), ("validated", "mac-2", commit),
                               ("merged", "ada", commit)]


def test_a_failed_validation_goes_nowhere(world):
    """Catches a build that finishes although its checks failed, for the run or for anybody."""
    keeper, commit = built(world, BAD)
    show(world, keeper, "built, and the run's own Validator failed it")
    assert world.run(keeper, "alpha")["reason"] == "validation-failed"
    refused = independently(world, BAD)
    print(json.dumps(refused))
    assert refused["reason"] == "job-not-passed"
    world.pass_time(keeper, 400)
    show(world, keeper, "after the keeper's next looks")
    assert receipts(world) == [("draft", "mac-1", commit)]
    assert world.run(keeper, "alpha")["state"] == "undecided" and offered(world) == []


def test_the_keeper_cannot_validate_its_own_claim(world):
    keeper, commit = built(world, GOOD)
    world.checker = world.mine
    assert independently(world, GOOD)["reason"] == "validator-is-builder"


def test_a_lost_answer_to_done_still_finishes_once(world, monkeypatch):
    keeper, _ = built(world, GOOD)
    independently(world, GOOD)
    source = keeper.source
    real = source.call

    def cut(path, body=None):
        answer = real(path, body)
        if path == "done":
            source.call = real
            raise keeper_synedrion.SourceUnavailable(cause="service-unreachable")
        return answer

    source.call = cut
    world.pass_time(keeper, 300)
    assert world.run(keeper, "alpha")["state"] == "finished"
    assert len(world.events("finished")) == 1
    kinds = [e["kind"] for e in world.synedrion("events", "--task", "alpha")["events"]]
    assert kinds.count("done") == 1 and "release" not in kinds
    assert [kind for kind, _, _ in receipts(world)] == ["draft", "validated"]


CONTRACT = """
provider = "ada"
owner = "ada"
users = ["checkout"]
[[promises]]
says = "A fee has a name."
source = "The planning talk"
why = "A fee without a name cannot be explained."
author = "ada"
strength = "should"
directive = "Does every fee have a name?"
judge = { level = "person" }
data = { use = "merged-result" }
match = { do = "tell" }
tests = [{ given = "bad", match = true }, { given = "good", match = false }]
"""


def test_a_build_that_changes_a_contract_is_held_until_the_contract_lands(world):
    """Catches a finished build handed back for want of its contract. The ledger lets only the
    task's holder land that, so without the claim nobody could finish this build any more."""
    for words in (
        ["claim", "alpha", "--worker", "somebody", "--engineer", "ada"],
        ["task", "add", "gamma", "--repo", "shop", "--title", "Agree the fee",
         "--changes", "fee", "--paths", "contracts", "--contribution", "c", "--item", "1"],
    ):
        assert world.synedrion(*words)["ok"], words
    keeper, _ = built(world, GOOD, "gamma")
    assert independently(world, GOOD, "gamma")["ok"]
    world.pass_time(keeper, 200)
    held = world.run(keeper, "gamma")
    assert (held["state"], held["reason"]) == ("undecided", "contract-not-landed")
    assert offered(world) == [], "nobody builds it again"

    folder = world.root / "agreed" / "contracts" / "fee"
    folder.mkdir(parents=True)
    (folder / "fee.toml").write_text(CONTRACT)
    for case in ("good", "bad"):
        (folder / case).write_text(case)
    landed = world.synedrion(
        "contract", "land", "fee", "--revision", "1", "--task", "gamma", "--worker", "mac-1",
        "--root", str(world.root / "agreed"), "--file", "contracts/fee/fee.toml",
        "--agreed-by", "ada")
    assert landed["ok"], landed
    world.pass_time(keeper, 200)
    assert world.run(keeper, "gamma")["state"] == "finished"
    kinds = [e["kind"] for e in world.synedrion("events", "--task", "gamma")["events"]]
    assert "release" not in kinds and kinds.count("done") == 1


def test_a_question_asked_again_hands_the_work_on_and_no_keeper_builds_it_twice(world):
    """The ledger takes work begun on an answer that was taken back only from a later claim, so
    holding it would hold it for good. Catches the commit lost on the way, and a second build."""
    ask = ["decision", "answer", "go", "--person", "ada", "--answer", "yes", "--start", "yes",
           "--revision"]
    assert world.synedrion("decision", "add", "go", "--person", "ada", "--question", "Go?",
                           "--holds", "alpha")["ok"]
    assert world.synedrion(*ask, "1")["ok"]
    keeper, commit = built(world, GOOD)
    assert world.synedrion("decision", "change", "go", "--revision", "1",
                           "--why", "New facts")["ok"]
    world.pass_time(keeper, 200)
    assert world.run(keeper, "alpha")["state"] == "lost"
    assert world.events("claim-lost")[0]["detail"] == {"holder": "decision-changed"}
    assert offered(world) == [], "the question is open"

    assert world.synedrion(*ask, "2")["ok"]
    assert offered(world) == ["alpha"]
    second = world.sibling("keeper-home-b", "mac-2")
    rival = second.keeper(source=keeper_synedrion.load(world.checker)[0])
    world.pass_time(keeper, 200)
    second.pass_time(rival, 200)
    assert world.launches == ["alpha"], "one build, on either machine"
    [refused] = second.events("start-refused")
    url = world.github.prs[0]["url"]
    assert refused["detail"] == {"reason": "pull-request-exists", "pull_request": url}
    handover = world.synedrion("claim", "alpha", "--worker", "cy", "--engineer", "ada")["handover"]
    assert (handover["commit"], handover["link"]) == (commit, url)
