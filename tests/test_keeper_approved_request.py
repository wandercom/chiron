"""What gets built is what was approved: the named commit, and the document it was approved with.

A prepared request names the commit its work starts from, and a task document at an exact commit,
path and digest. Before a run starts, both have to come from the repository's own remote and be
exactly those. Whatever this machine's checkout holds never stands in for them.

Real: the keeper, its Synedrion source, its driver, the run record, git on both sides and the
producer of the request. Doubles: ``gh``, the seats, the clock, and ``Tickets``, a ledger with the
documented rules of a prepared request. The remote is a bare repository in the test's own folder.
``test_keeper_revisions_ledger`` builds from an approved request through the real ledger.
"""

from __future__ import annotations

import hashlib
import json
import subprocess

import pytest

from harness import keeper_request
from tests.keeper_support import git, prepared_request
from tests.test_keeper_revisions import FIRST, Ticket
from tests.test_keeper_synedrion import offer

DOCUMENT = "approved-request.json"


@pytest.fixture
def world(tmp_path, fixture_coordinator_env, monkeypatch):
    world = Ticket(tmp_path, monkeypatch)
    yield world
    world.crash()


def commit(repo, name, text="later work\n"):
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "--quiet", "-m", f"Add {name}")
    return git(repo, "rev-parse", "HEAD")


def receipt(world):
    return world.ledger.requests[1]["queue_receipt"]


def approved_text(world):
    words = receipt(world)["task_document_ref"]
    return git(world.repo, "show", f"{words['commit']}:{words['path']}")


def held(world, reason):
    """Nothing was claimed, cloned or started, and the event says once why."""
    keeper = world.keeper()
    keeper.tick()
    world.pass_time(keeper, 200)
    assert [e["detail"]["reason"] for e in world.events("start-refused")] == [reason]
    assert (world.launches, world.states(keeper)) == ([], {})
    assert world.ledger.bodies("claim") == [] and world.events("start") == []
    assert not (world.home / "repos" / FIRST).exists()
    assert str(world.remote) not in world.event_log_text()
    return keeper


def test_a_run_starts_from_the_commit_its_request_was_approved_for(world):
    """Catches a build on whatever this machine's checkout happened to be at."""
    world.approve()
    later = commit(world.repo, "landed-later.txt")
    git(world.repo, "push", "--quiet", "origin", "HEAD:main")
    commit(world.repo, "never-pushed.txt")
    world.keeper().tick()

    clone = world.home / "repos" / FIRST
    base = receipt(world)["commit"]
    assert git(clone, "rev-parse", "HEAD") == base
    assert git(clone, "branch", "--show-current") == f"keeper/{FIRST}"
    assert not (clone / "landed-later.txt").exists() and not (clone / "never-pushed.txt").exists()
    # The newer work is not dropped in silence: it is there to compare with, and it is counted.
    assert git(clone, "rev-parse", "origin/HEAD") == git(clone, "rev-parse", "origin/main") == later
    [started] = world.events("start")
    assert (started["detail"]["base"], started["detail"]["newer_on_default_branch"]) == (base, 2)
    record = json.loads((world.root_of(FIRST) / "harness.json").read_text())
    assert record["resolved_commit"] == base


def test_the_run_gets_exactly_the_document_that_was_approved(world):
    """Catches a run that is only told where the document is, and reads another version there."""
    world.approve()
    words = receipt(world)["task_document_ref"]
    commit(world.repo, words["path"], "{}")
    git(world.repo, "push", "--quiet", "origin", "HEAD:main")
    world.keeper().tick()

    given = world.home / "handover" / FIRST / DOCUMENT
    assert hashlib.sha256(given.read_bytes()).hexdigest() == words["sha256"]
    assert given.stat().st_mode & 0o777 == 0o600
    task = (world.root_of(FIRST) / "TASK.md").read_text()
    assert approved_text(world) in task and DOCUMENT in task.split("Repeat after")[0]
    assert json.loads((world.home / "keeper.json").read_text())["runs"][FIRST]["order"][-1] == (
        DOCUMENT)


def test_a_checkout_that_is_behind_its_remote_does_not_matter(world):
    """The request was prepared and pushed on another machine."""
    behind = git(world.repo, "rev-parse", "HEAD")
    commit(world.repo, "elsewhere.txt")
    world.approve()
    git(world.repo, "reset", "--quiet", "--hard", behind)
    git(world.repo, "reflog", "expire", "--expire=now", "--all")
    git(world.repo, "gc", "--quiet", "--prune=now")
    world.keeper().tick()
    assert git(world.home / "repos" / FIRST, "rev-parse", "HEAD") == receipt(world)["commit"]
    assert git(world.repo, "rev-parse", "HEAD") == behind
    assert git(world.repo, "for-each-ref", "refs/keeper") == "", "the checkout is only read"


def _digest(world):
    receipt(world)["task_document_ref"]["sha256"] = "d" * 64


def _another_ticket(world):
    """The digest is right, but the file describes another ticket's request."""
    other = prepared_request(world.repo, "two", 1)["queue_receipt"]
    receipt(world)["task_document_ref"] = other["task_document_ref"]


def _path(value):
    def change(world):
        receipt(world)["task_document_ref"]["path"] = value
    return change


def _link(world):
    """A tracked link would make the file it points at on this machine the approved one."""
    words = receipt(world)["task_document_ref"]
    (world.repo / "link.json").symlink_to(world.repo / words["path"])
    git(world.repo, "add", "link.json")
    git(world.repo, "commit", "--quiet", "-m", "Add a link")
    git(world.repo, "push", "--quiet", "origin", "HEAD:main")
    words.update(path="link.json", commit=git(world.repo, "rev-parse", "HEAD"))


def _only_here(key):
    """The commit exists in this machine's checkout, but nobody else can have seen it."""
    def change(world):
        here = commit(world.repo, "never-pushed.txt")
        (receipt(world) if key == "commit" else receipt(world)[key])["commit"] = here
    return change


def _option(world):
    receipt(world)["commit"] = "--upload-pack=touch${IFS}planted"


def _unreachable(world):
    world.remote.rename(world.remote.with_name("gone.git"))


def _no_remote(world):
    git(world.repo, "remote", "remove", "origin")


def _no_default(world):
    git(world.remote, "symbolic-ref", "HEAD", "refs/heads/unborn")


@pytest.mark.parametrize(("reason", "spoil"), [
    ("document-mismatched", _digest),
    ("document-mismatched", _another_ticket),
    ("document-missing", _path("requests/none.json")),
    ("document-missing", _path("requests")),
    ("document-missing", _link),
    ("document-mismatched", _path("../../handover-sources/one/2-spec.md")),
    ("document-mismatched", _path("requests/../../origin/requests/one-1.json")),
    ("document-mismatched", _path("/etc/hostname")),
    ("document-mismatched", _path(":(top)requests/one-1.json")),
    ("commit-not-on-remote", _only_here("commit")),
    ("commit-not-on-remote", _only_here("task_document_ref")),
    ("commit-not-on-remote", _option),
    ("remote-unreachable", _unreachable),
    ("no-remote", _no_remote),
    ("no-default-branch", _no_default),
])
def test_what_cannot_be_shown_to_be_approved_is_held(world, reason, spoil):
    """Catches a fall back to the local checkout, and a path that leads out of the repository."""
    world.approve()
    spoil(world)
    held(world, reason)
    assert not list(world.root.rglob("planted"))


def test_a_request_starts_once_its_remote_answers_again(world):
    world.approve()
    _unreachable(world)
    keeper = held(world, "remote-unreachable")
    world.remote.with_name("gone.git").rename(world.remote)
    keeper.tick()
    assert world.launches == [FIRST]


def test_a_fetch_that_was_cut_off_is_done_again(world):
    """Catches a commit that arrived without its files, and is taken for the whole of it."""
    world.approve()
    # The document is on a branch of its own, so the default branch does not bring it along.
    git(world.remote, "branch", "requests")
    git(world.remote, "update-ref", "refs/heads/main", receipt(world)["commit"])
    _unreachable(world)
    keeper = held(world, "remote-unreachable")
    [kept] = (world.home / "origins").iterdir()
    raw = subprocess.run(
        ["git", "-C", world.repo, "cat-file", "commit",
         receipt(world)["task_document_ref"]["commit"]], check=True, capture_output=True).stdout
    subprocess.run(["git", "-C", kept, "hash-object", "-t", "commit", "-w", "--stdin"],
                   input=raw, check=True, capture_output=True)
    world.remote.with_name("gone.git").rename(world.remote)
    keeper.tick()
    assert world.launches == [FIRST]


def test_a_failed_fetch_leaves_no_partial_pack(world):
    """Catches a disk that fills up while a fetch keeps failing."""
    world.approve()
    _only_here("commit")(world)
    keeper = held(world, "commit-not-on-remote")
    [kept] = (world.home / "origins").iterdir()
    partial = kept / ".git" / "objects" / "pack" / "tmp_pack_cut"
    partial.write_bytes(b"cut off")
    keeper.tick()
    assert not partial.exists()


def test_a_remote_that_does_not_answer_is_asked_once_in_a_pass(world, monkeypatch):
    """Catches several offers that each wait for it, until other runs lose their claims."""
    world.approve()
    offer(world, world.ledger, "two")
    world.ledger.offers[1]["prepared_receipt"] = prepared_request(
        world.repo, "two", 1)["queue_receipt"]
    _unreachable(world)
    asked = []
    remote = keeper_request._remote
    monkeypatch.setattr(keeper_request, "_remote", lambda *words, **options: (
        asked.append(words[1]), remote(*words, **options))[1])
    world.keeper().tick()
    assert [e["task"] for e in world.events("start-refused")] == ["one", "two"]
    assert {e["detail"]["reason"] for e in world.events("start-refused")} == {"remote-unreachable"}
    assert asked == ["ls-remote"]


def test_a_renamed_default_branch_does_not_hold_a_request(world):
    world.approve()
    receipt(world)["commit"], right = "f" * 40, receipt(world)["commit"]
    keeper = held(world, "commit-not-on-remote")
    git(world.remote, "branch", "-m", "main", "other")
    git(world.remote, "branch", "-m", "other", "main/v2")
    receipt(world)["commit"] = right
    keeper.tick()
    assert world.launches == [FIRST]
    clone = world.home / "repos" / FIRST
    assert git(clone, "for-each-ref", "--format=%(refname)", "refs/remotes").split() == [
        "refs/remotes/origin/HEAD", "refs/remotes/origin/main/v2"]


def test_files_that_git_would_convert_do_not_hold_a_request(world):
    """Catches a clone that has the default branch's files in the way of the approved commit."""
    def store(text):
        blob = subprocess.run(["git", "-C", world.repo, "hash-object", "-w", "--stdin"],
                              input=text, check=True, capture_output=True).stdout.decode().strip()
        git(world.repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},notes.txt")
        git(world.repo, "commit", "--quiet", "-m", "Change the notes")

    commit(world.repo, ".gitattributes", "*.txt text\n")
    store(b"first\r\n")
    world.approve()
    store(b"second\r\n")
    git(world.repo, "push", "--quiet", "origin", "HEAD:main")
    world.keeper().tick()
    assert world.launches == [FIRST]
    assert git(world.home / "repos" / FIRST, "rev-parse", "HEAD") == receipt(world)["commit"]


def test_an_answer_from_before_does_not_replace_the_remote(world):
    """Catches an old copy standing in for a remote that cannot be asked."""
    world.approve()
    keeper = world.keeper()
    world.signed_out = True
    keeper.tick()
    assert (world.home / "repos" / FIRST).is_dir()
    world.signed_out = False
    _unreachable(world)
    keeper.tick()
    assert world.launches == []
    assert world.events("start-refused")[-1]["detail"]["reason"] == "remote-unreachable"


def test_a_blocked_start_goes_on_from_the_same_commit_after_newer_work_landed(world):
    world.approve()
    keeper = world.keeper()
    world.signed_out = True
    keeper.tick()
    commit(world.repo, "landed-later.txt")
    git(world.repo, "push", "--quiet", "origin", "HEAD:main")
    world.signed_out = False
    keeper.tick()
    assert world.launches == [FIRST] and world.events("keeper-error") == []
    assert git(world.home / "repos" / FIRST, "rev-parse", "HEAD") == receipt(world)["commit"]


def test_a_leftover_clone_at_another_commit_is_not_built_on(world):
    """An older keeper cloned the checkout as it stood, and could not start the run."""
    world.approve()
    keeper = world.keeper()
    world.signed_out = True
    keeper.tick()
    clone = world.home / "repos" / FIRST
    moved = commit(clone, "other.txt")
    world.signed_out = False
    keeper.tick()
    assert world.launches == []
    assert world.events("start-refused")[-1]["detail"]["reason"] == "leftover-repo"
    assert git(clone, "rev-parse", "HEAD") == moved, "it is left as it was"


def test_a_claim_noted_by_an_older_keeper_is_asked_for_again(world):
    """Its note has no receipt, so it cannot show which commit was approved."""
    world.approve()
    world.ledger.cut = ("claim", "after")
    keeper = world.keeper()
    keeper.tick()
    path = world.home / "keeper.json"
    state = json.loads(path.read_text())
    del state["pending"]["one"]["task"]["prepared"]
    path.write_text(json.dumps(state))
    keeper = world.keeper()
    keeper.tick()
    assert world.launches == [] and world.ledger.claims == {}
    keeper.tick()
    assert world.launches == [FIRST]
    assert git(world.home / "repos" / FIRST, "rev-parse", "HEAD") == receipt(world)["commit"]


def test_a_handover_file_cannot_take_the_document_s_place(world):
    world.approve()
    keeper = world.keeper()
    keeper.source.order = (*keeper.source.order, DOCUMENT)
    (world.handover_source("one") / DOCUMENT).write_text("{}")
    keeper.tick()
    [refused] = world.events("start-refused")
    assert refused["detail"] == {"reason": "handover-incomplete", "reserved": DOCUMENT}


def test_a_request_without_a_document_still_starts_from_its_commit(world):
    """The first version of a receipt names a commit only."""
    world.approve()
    del receipt(world)["task_document_ref"]
    commit(world.repo, "landed-later.txt")
    world.keeper().tick()
    assert git(world.home / "repos" / FIRST, "rev-parse", "HEAD") == receipt(world)["commit"]
    assert not (world.home / "handover" / FIRST / DOCUMENT).exists()


def test_other_tasks_start_from_the_checkout_as_before(world):
    """They name no commit, so neither their base nor their need of a remote changes."""
    offer(world, world.ledger, "one")
    here = commit(world.repo, "never-pushed.txt")
    _unreachable(world)
    world.keeper().tick()
    assert world.launches == ["one"]
    assert git(world.home / "repos" / "one", "rev-parse", "HEAD") == here
    [started] = world.events("start")
    assert set(started["detail"]) == {"branch", "run_root"}
    assert sorted(p.name for p in (world.home / "handover" / "one").iterdir()) == sorted(
        json.loads((world.home / "keeper.json").read_text())["runs"]["one"]["order"])
