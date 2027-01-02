"""Offline review must describe actual edits, even after a caller rehashes a false row."""

import os
import random
import subprocess
from collections.abc import Iterator
from copy import deepcopy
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

EAST, NORTH, WEST = "east/crop.txt", "north/crop.txt", "west/crop.txt"
BASE = {EAST: b"rye\n", NORTH: b"oats\n", WEST: b"peas\n"}
EDITS = {EAST: b"beans\n", NORTH: b"corn\n"}
Evidence = tuple[dict[str, Any], dict[str, Any]]


def _write(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o644)


@pytest.fixture(scope="module")
def baseline(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, str, str]]:
    """Share only a local Git history that all candidate builds read unchanged."""
    root = tmp_path_factory.mktemp("crops")
    _write(root, BASE)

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
    git("add", *BASE)
    git("-c", "user.name=seed", "-c", "user.email=seed@example.test", "commit", "-qm", "sow")
    state = root / ".git", git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    directories = [root]
    for entry in root.rglob("*"):
        if entry.is_dir():
            directories.append(entry)
        else:
            entry.chmod(0o444)
    try:
        for directory in directories:
            directory.chmod(0o555)
        yield state
    finally:
        for directory in directories:
            directory.chmod(0o755)


def _build(baseline: tuple[Path, str, str], root: Path) -> Evidence:
    store, commit, tree = baseline
    return build_candidate_review_context(
        target_state={
            "object_store": str(store),
            "resolved_commit": commit,
            "resolved_tree": tree,
            "subpath": "",
        },
        candidate_root=root,
        candidate_digest=tree_digest(root),
        construction_mode="regenerate",
        baseline_storage=BASELINE_EMBEDDED,
    )


def _rehash(changes: dict[str, Any]) -> None:
    changes["changed_path_digest"] = digest_obj([row["path"] for row in changes["changes"]])
    del changes["change_set_digest"]
    changes["change_set_digest"] = digest_obj(changes)


@pytest.mark.parametrize("mode", ["420", 420], ids=["string-mode", "integer-no-change"])
def test_unchanged_west_cannot_enter_review(
    baseline: tuple[Path, str, str], tmp_path: Path, mode: str | int
) -> None:
    """A rehashed extra path must fail even when both modes reconstruct to 0644."""
    _write(tmp_path, BASE | EDITS)
    snapshot, changes = _build(baseline, tmp_path)
    verify_candidate_review_context(snapshot, changes)
    assert [row["path"] for row in changes["changes"]] == [EAST, NORTH]
    digest = digest_bytes(BASE[WEST])
    phantom = {
        "path": WEST,
        "kind": "mode-changed",
        "old_type": "file",
        "new_type": "file",
        "old_digest": digest,
        "new_digest": digest,
        "old_mode": 420,
        "new_mode": mode,
    }
    changes["changes"].append(phantom)
    _rehash(changes)
    with pytest.raises(CandidateDiffError) as error:
        verify_candidate_review_context(snapshot, changes)
    if isinstance(mode, str):
        assert WEST in str(error.value)


def test_genuine_mode_change(baseline: tuple[Path, str, str], tmp_path: Path) -> None:
    """Rejecting phantom rows must still allow a real mode-only edit at the upper bound."""
    _write(tmp_path, BASE)
    (tmp_path / WEST).chmod(0o777)
    snapshot, changes = _build(baseline, tmp_path)
    row, = changes["changes"]
    assert row["path"] == WEST
    assert row["kind"] == "mode-changed"
    assert row["old_mode"] == 0o644
    assert row["new_mode"] == 511
    assert row["old_digest"] == row["new_digest"] == digest_bytes(BASE[WEST])
    verify_candidate_review_context(snapshot, changes)


def _check_edits(evidence: Evidence, edits: dict[str, bytes]) -> None:
    _, changes = evidence
    rows = changes["changes"]
    assert [row["path"] for row in rows] == sorted(edits)
    assert changes["changed_path_digest"] == digest_obj(sorted(edits))
    for row in rows:
        path = row["path"]
        assert row["kind"] == "modified"
        assert row["old_mode"] == row["new_mode"] == 0o644
        assert row["old_digest"] == digest_bytes(BASE[path])
        assert row["new_digest"] == digest_bytes(edits[path])
    original = deepcopy(evidence)
    verify_candidate_review_context(*evidence)
    verify_candidate_review_context(*evidence)
    assert evidence == original


@pytest.mark.parametrize("side", ["old_mode", "new_mode"])
@pytest.mark.parametrize("value", ["420", 420.0, True, -1, 512])
def test_real_edit_requires_integer_modes(
    baseline: tuple[Path, str, str], tmp_path: Path, side: str, value: object
) -> None:
    """Reject malformed modes even when the content change itself is genuine."""
    _write(tmp_path, BASE | EDITS)
    snapshot, changes = _build(baseline, tmp_path)
    verify_candidate_review_context(snapshot, changes)
    changes["changes"][0][side] = value
    _rehash(changes)
    with pytest.raises(CandidateDiffError) as error:
        verify_candidate_review_context(snapshot, changes)
    assert EAST in str(error.value)


@pytest.mark.parametrize("seed", range(10))
def test_rotation_orders(baseline: tuple[Path, str, str], tmp_path: Path, seed: int) -> None:
    """Neither edit order nor repeated offline review may lose or invent edits."""
    rng = random.Random(seed)
    # Each rotation has five actions, one batch and two edits in each order.
    for rotation in range(10):
        edits = {path: f"crop-{rng.randrange(1000000)}\n".encode() for path in EDITS}
        batch = tmp_path / str(rotation) / "batch"
        _write(batch, BASE | edits)
        expected = _build(baseline, batch)
        _check_edits(expected, edits)
        for first, second in ((EAST, NORTH), (NORTH, EAST)):
            root = batch.parent / Path(first).parent
            _write(root, BASE)
            _write(root, {first: edits[first]})
            _check_edits(_build(baseline, root), {first: edits[first]})
            _write(root, {second: edits[second]})
            final = _build(baseline, root)
            _check_edits(final, edits)
            assert final == expected
