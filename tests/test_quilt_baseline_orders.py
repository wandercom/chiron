"""Regression for U-chiron-2287-1. A Git file can have siblings but never children."""

import os
import random
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_core.manifest import digest_bytes, digest_obj
from factory_runtime.candidate_diff import (
    BASELINE_EMBEDDED,
    CandidateDiffError,
    build_candidate_review_context,
    verify_candidate_review_context,
)
from factory_runtime.snapshot import tree_digest

EDGE, FOLD, TRIM = "edge/block.txt", "fold/block.txt", "trim/block.txt"
Evidence = tuple[dict[str, Any], dict[str, Any]]


def _write(root: Path, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(0o644)


def _history(root: Path, files: dict[str, bytes]) -> dict[str, str]:
    _write(root, files)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=root,
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(root),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z",
                "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
            },
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    git("add", *files)
    git("-c", "user.name=loom", "-c", "user.email=loom@example.test", "commit", "-qm", "base")
    return {
        "object_store": str(root / ".git"),
        "resolved_commit": git("rev-parse", "HEAD"),
        "resolved_tree": git("rev-parse", "HEAD^{tree}"),
        "subpath": "",
    }


def _review(
    state: dict[str, str], root: Path, base: dict[str, bytes], edits: dict[str, bytes]
) -> Evidence:
    actual = tree_digest(root)
    snapshot, changes = build_candidate_review_context(
        target_state=state,
        candidate_root=root,
        candidate_digest=actual,
        construction_mode="regenerate",
        baseline_storage=BASELINE_EMBEDDED,
    )
    assert snapshot["resolved_tree"] == state["resolved_tree"]
    assert sorted(entry["path"] for entry in snapshot["files"]) == sorted(base)
    assert changes["candidate_digest"] == actual
    assert [row["path"] for row in changes["changes"]] == sorted(edits)
    assert changes["changed_path_digest"] == digest_obj(sorted(edits))
    for row in changes["changes"]:
        name = row["path"]
        assert row["kind"] == "modified"
        assert row["old_digest"] == digest_bytes(base[name])
        assert row["new_digest"] == digest_bytes(edits[name])
    assert verify_candidate_review_context(snapshot, changes) is None
    return snapshot, changes


def _add_impossible_deletion(
    snapshot: dict[str, Any], changes: dict[str, Any], reverse: bool
) -> None:
    parent = snapshot["files"][-1]
    assert parent["path"] == TRIM
    child = TRIM + "/patch"
    snapshot["files"].append({**parent, "path": child})
    if reverse:
        snapshot["files"].reverse()
    changes["changes"].append({
        "path": child,
        "kind": "deleted",
        "old_type": "file",
        "old_digest": parent["content_digest"],
        "old_mode": parent["mode"],
        "new_type": None,
        "new_digest": None,
        "new_mode": None,
    })
    # Bind the fabricated row while keeping both real tree identities fixed.
    del snapshot["snapshot_digest"]
    snapshot["snapshot_digest"] = digest_obj(snapshot)
    changes["baseline_snapshot_digest"] = snapshot["snapshot_digest"]
    changes["changed_path_digest"] = digest_obj([row["path"] for row in changes["changes"]])
    del changes["change_set_digest"]
    changes["change_set_digest"] = digest_obj(changes)


@pytest.fixture(params=range(10), ids=lambda seed: f"seed-{seed}")
def quilt(request: pytest.FixtureRequest) -> tuple[dict[str, bytes], dict[str, bytes]]:
    rng = random.Random(request.param)
    base = {name: f"block-{rng.getrandbits(32)}\n".encode() for name in (EDGE, FOLD, TRIM)}
    edits = {name: f"patch-{rng.getrandbits(32)}\n".encode() for name in (EDGE, FOLD)}
    return base, edits


@pytest.mark.parametrize("reverse", [False, True], ids=["parent-first", "child-first"])
@pytest.mark.parametrize("edited", [False, True], ids=["zero-edits", "two-edits"])
def test_reject_descendant(
    tmp_path: Path, quilt: tuple[dict[str, bytes], dict[str, bytes]], edited: bool, reverse: bool
) -> None:
    """Accepting a deletion under a regular file in either order violates the Git tree."""
    base, patches = quilt
    edits = patches if edited else {}
    state = _history(tmp_path / "source", base)
    root = tmp_path / "candidate"
    _write(root, base | edits)
    snapshot, changes = _review(state, root, base, edits)
    _add_impossible_deletion(snapshot, changes, reverse)
    with pytest.raises(CandidateDiffError):
        verify_candidate_review_context(snapshot, changes)


def test_siblings_and_edit_orders(
    tmp_path: Path, quilt: tuple[dict[str, bytes], dict[str, bytes]]
) -> None:
    """Real siblings including 'path' must verify and edit order must leave evidence identical."""
    blocks, edits = quilt
    base = blocks | {
        "trim/block.txt.patch": b"scrap\n",
        "trim/path": b"binding\n",
        "trim/thread": b"cotton\n",
    }
    state = _history(tmp_path / "source", base)
    batch = tmp_path / "batch"
    _write(batch, base | edits)
    expected = _review(state, batch, base, edits)
    for first, second in ((EDGE, FOLD), (FOLD, EDGE)):
        root = tmp_path / Path(first).parent
        _write(root, base)
        _review(state, root, base, {})
        _write(root, {first: edits[first]})
        _review(state, root, base, {first: edits[first]})
        _write(root, {second: edits[second]})
        assert _review(state, root, base, edits) == expected
