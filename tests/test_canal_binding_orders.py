"""U-chiron-2485-1. A digest cannot supply a field lost during evidence assembly."""

import random
from contextlib import chdir
from hashlib import sha1

import pytest

from factory_core.evidence import EvidenceIntegrity
from factory_core.manifest import digest_obj
from factory_runtime.review_objects import Catalog
from factory_runtime.review_scope import ReviewScope

OLD = "maps/bend.md"
NEW = "maps/reach.md"


def test_interrupted_rename_cannot_bind_missing_base(tmp_path):
    """Accepting the path alone would turn an interruption into an explicit null."""

    body = {"path": NEW}
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    assert evidence.verify() is True
    with chdir(tmp_path):
        result = evidence.verifies_binding({"path": NEW, "base": None})
    assert list(tmp_path.iterdir()) == []
    assert result is False


@pytest.mark.parametrize(
    ("body", "accepted"),
    [
        ({"path": NEW, "base": None}, True),
        ({"path": NEW, "base": None, "note": "lock"}, True),
        ({"path": NEW, "base": OLD}, False),
        ({"path": OLD, "base": None}, False),
        ({"base": None}, False),
    ],
)
def test_binding_requires_matching_fields_but_allows_extras(body, accepted):
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    assert evidence.verify() is True
    assert evidence.verifies_binding({"path": NEW, "base": None}) is accepted


def test_extra_field_cannot_replace_another_required_null():
    body = {"path": NEW, "base": None, "note": None}
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    assert evidence.verify() is True
    assert evidence.verifies_binding({"path": NEW, "base": None, "marker": None}) is False


def test_matching_subject_cannot_override_stale_digest():
    expected = {"path": NEW, "base": None}
    body = {**expected, "note": "lock"}
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(expected))
    assert evidence.verify() is False
    assert evidence.verifies_binding(expected) is False


def catalog(path):
    data = b"# Canal\n"
    oid = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    result = Catalog("a" * 40, "b" * 40, trees={"": "b" * 40, "maps": "c" * 40})
    result.objects[path] = oid
    result.modes[path] = "100644"
    result.contents[oid] = data
    return result


def inventory(paths):
    report = ReviewScope.read(paths, catalog(OLD), catalog(NEW)).inventory()
    return report["changed"]["paths"]["items"]


@pytest.mark.parametrize("seed", range(10))
def test_staged_and_batch_rename_bindings_agree_after_repeated_actions(seed):
    """Neither assembly order nor retries may hide a missing base or head."""
    rng = random.Random(seed)
    paths = [OLD, NEW] * 3
    rng.shuffle(paths)
    batch = inventory((OLD, NEW))
    assert sorted(row["path"] for row in batch) == [OLD, NEW]
    rows = {row["path"]: row for row in batch}
    assert rows[NEW]["change"] == "added"
    assert rows[OLD]["change"] == "deleted"
    assert rows[NEW]["base"] is None
    assert rows[OLD]["head"] is None
    assert rows[NEW]["head"] == rows[OLD]["base"] is not None

    failures = []
    for step, path in enumerate(paths):
        [row] = [item for item in inventory((path,)) if item["path"] == path]
        assert row == rows[path]
        absent = "base" if path == NEW else "head"
        expected = {"path": path, absent: None}
        staged = {"path": path}
        actions = ["omit", "complete", "conflict"] * 2
        rng.shuffle(actions)
        for action in actions:
            if action == "omit":
                staged.pop(absent, None)
            elif action == "complete":
                staged[absent] = row[absent]
            else:
                staged[absent] = rows[OLD]["base"]
            evidence = EvidenceIntegrity(body=staged.copy(), claimed_digest=digest_obj(staged))
            assert evidence.verify() is True
            if evidence.verifies_binding(expected) is not (action == "complete"):
                failures.append((step, path, action))
        complete = EvidenceIntegrity(body=row, claimed_digest=digest_obj(row))
        assert complete.verifies_binding(expected) is True
    assert not failures, (seed, failures)
