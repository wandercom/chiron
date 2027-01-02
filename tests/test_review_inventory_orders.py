"""U-chiron-1283-1. Only catalog or selection changes may alter inventory evidence."""

import json
import random
from hashlib import sha1

import pytest

from factory_runtime.review_objects import Catalog
from factory_runtime.review_scope import ReviewScope

PEAS = "bed/peas.md"
BEANS = "bed/beans.md"
SPRING = b"# Spring\n"


def catalog(files):
    result = Catalog("a" * 40, "b" * 40, trees={"": "b" * 40, "bed": "c" * 40})
    for path, data in files.items():
        oid = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        result.objects[path] = oid
        result.modes[path] = "100644"
        result.contents[oid] = data
    return result


def test_annotation_cannot_change_source_digest():
    def reopen():
        return ReviewScope.read((PEAS,), catalog({PEAS: SPRING}), catalog({PEAS: SPRING}))

    scope = reopen()
    report = scope.inventory()
    control = json.loads(json.dumps(report))
    report["sources"]["items"][0]["base"]["note"] = "rotate"
    later = scope.inventory()
    assert reopen().inventory() == control
    assert later["requested"] == control["requested"]
    assert later["sources"]["digest"] == control["sources"]["digest"]
    assert later == control


def test_later_edit_cannot_repair_missing_blob_in_earlier_report():
    head = catalog({PEAS: SPRING})
    head.contents.clear()
    scope = ReviewScope.read((PEAS,), catalog({PEAS: SPRING}), head)
    earlier = scope.inventory()
    scope.inventory()["sources"]["items"][0]["head"]["status"] = "present"
    for report in (earlier, scope.inventory()):
        assert report["sources"]["items"][0]["head"]["status"] == "missing-object"
        assert report["missing"]["count"] == 1


@pytest.mark.parametrize("seed", range(10))
def test_edits_cannot_leak_across_reads_or_hide_real_changes(seed):
    rng = random.Random(seed)
    base = {PEAS: SPRING, BEANS: b"# Summer\n"}
    head = base.copy()
    path = PEAS
    root = path

    def reopen():
        return ReviewScope.read((root,), catalog(base), catalog(head))

    scope = reopen()
    actions = ["sibling", "move", "heading", "reopen", "read", "edit"] * 8 + ["edit", "read"]
    rng.shuffle(actions)
    for step, action in enumerate(actions):
        previous = scope.inventory()["sources"]["digest"]
        if action == "sibling":
            root = BEANS if root == path else path
        elif action == "move":
            destination = "bed/mint.md" if path == PEAS else PEAS
            head[destination] = head.pop(path)
            path = root = destination
        elif action == "heading":
            head[root] = f"# Harvest {step}\n".encode()
        elif action == "edit":
            report = scope.inventory()
            side = rng.choice(("base", "head"))
            report["sources"]["items"][0][side].clear()
            report["requested"][0][side]["note"] = "rotate"
        if action in ("sibling", "move", "heading", "reopen"):
            scope = reopen()
        result = scope.inventory()
        assert result == reopen().inventory(), (seed, step, action)
        assert [row["path"] for row in result["sources"]["items"]] == [root]
        changed = action in ("sibling", "move", "heading")
        assert (previous != result["sources"]["digest"]) == changed
