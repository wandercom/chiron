"""Regression for U-chiron-1454-1, docs/HARNESS.md § Keeping local runs active.

The whole offer includes after. Compare opaque revisions through real file reads
and claims, keeping the lease clock fixed so expiry cannot explain a refusal.
"""

import json
import random
from datetime import UTC, datetime

import pytest

from harness.keeper_source import FileSource, Refused

WORKER = "oven:keeper"
BRANCH = "keeper/soup"


def open_source(path):
    return FileSource(path, clock=lambda: datetime(2030, 1, 1, tzinfo=UTC))


def task(root, name):
    return {
        "id": name,
        "workstream": name,
        "title": f"Prepare {name}",
        "repo": str(root),
        "goal": f"Make {name}",
        "after": [],
        "approval": {"by": "queue", "at": "2030-01-01T00:00:00Z", "source": "menu"},
        "specification": {"file": "recipe.md", "sha256": "a" * 64},
        "handover": {"dir": str(root), "order": ["conversation.md", "recipe.md"]},
    }


def menu(root, *names):
    path = root / "tasks.json"
    tasks = [task(root, name) for name in ("soup", *names)]
    path.write_text(json.dumps({"schema": "factory-keeper-tasks/1", "tasks": tasks}))
    return path


def change_after(path, after):
    data = json.loads(path.read_text())
    data["tasks"][0]["after"] = after
    path.write_text(json.dumps(data))


def revision(source, name="soup"):
    (offer,) = [item for item in source.ready() if item.id == name]
    assert offer.revision
    return offer.revision


def finish(source, name):
    current = revision(source, name)
    source.claim(name, WORKER, branch=f"keeper/{name}", lease_seconds=600, revision=current)
    source.done(name, WORKER, evidence=f"{name} prepared")


def claim_soup(source, retained):
    source.claim("soup", WORKER, branch=BRANCH, lease_seconds=600, revision=retained)
    assert source.holder("soup") == WORKER


def reject_stale(source, path, retained):
    assert source.holder("soup") is None
    with pytest.raises(Refused) as caught:
        source.claim("soup", WORKER, branch=BRANCH, lease_seconds=600, revision=retained)
    assert caught.value.reason == "offer-changed"
    assert source.holder("soup") is None
    assert open_source(path).holder("soup") is None


def test_finished_prerequisite_invalidates_only_the_old_offer(tmp_path):
    """An eligible task must not accept a revision issued before adding jam."""
    path = menu(tmp_path, "jam")
    source = open_source(path)
    finish(source, "jam")
    retained = revision(source)
    change_after(path, ["jam"])

    reject_stale(source, path, retained)
    fresh = revision(source)
    assert fresh != retained
    claim_soup(source, fresh)
    assert open_source(path).holder("soup") == WORKER


def test_unchanged_offer_survives_reads_notes_and_reopening(tmp_path):
    """Unrelated progress must not invalidate a retained revision."""
    path = menu(tmp_path, "bread")
    source = open_source(path)
    source.claim("bread", "rack", branch="keeper/bread", lease_seconds=600)
    retained = revision(source)
    source.beat("bread", "rack", note="follow-up on dough")
    assert revision(source) == retained
    reopened = open_source(path)
    assert revision(reopened) == retained
    claim_soup(reopened, retained)


def test_unfinished_prerequisite_blocks_listing_and_claim(tmp_path):
    """A revisionless claim must still enforce dependency readiness."""
    path = menu(tmp_path, "jam")
    source = open_source(path)
    change_after(path, ["jam"])
    assert [item.id for item in source.ready()] == ["jam"]
    with pytest.raises(Refused) as caught:
        source.claim("soup", WORKER, branch=BRANCH, lease_seconds=600)
    assert caught.value.reason == "waits-on-dependency"
    assert open_source(path).holder("soup") is None
    finish(source, "jam")
    claim_soup(source, revision(source))


@pytest.mark.parametrize("seed", range(10))
def test_offer_order(seed, tmp_path):
    """Catch stale reuse across 50 actions, including equal-size ID substitutions."""
    rng = random.Random(seed)
    path = menu(tmp_path, "jam", "rice", "tea", "bread")
    source = open_source(path)
    for name in ("jam", "rice", "tea"):
        finish(source, name)
    source.claim("bread", "rack", branch="keeper/bread", lease_seconds=600)

    # Five ten-action rounds. All prerequisites are finished throughout,
    # so only the edit can invalidate the offer, even on the second read.
    first, second, third = rng.sample(["jam", "rice", "tea"], 3)
    for after in ([first], [second], [second, first], [second, third], []):
        retained = revision(source)
        actions = ["edit", "read", "read", "note", "reopen"]
        rng.shuffle(actions)
        edited = False
        for action in actions:
            if action == "edit":
                change_after(path, after)
                edited = True
            elif action == "read":
                assert (revision(source) != retained) == edited, (after, actions)
            elif action == "note":
                source.beat("bread", "rack", note=f"follow-up for {after}")
            else:
                source = open_source(path)
            assert source.holder("soup") is None

        reject_stale(source, path, retained)
        fresh = revision(source)
        assert fresh != retained
        claim_soup(source, fresh)
        source.release("soup", WORKER, note="return to queue", branch=BRANCH)
        assert source.holder("soup") is None
