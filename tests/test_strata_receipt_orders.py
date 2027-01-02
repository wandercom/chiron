"""Regression for U-chiron-1310-1. A move counts as deletion plus addition
(REVIEW-SCAN), even when Git recognizes a rename. BASE-RECEIPT binds the
distinct sorted names, each terminated by NUL, to the receipt.
"""

import hashlib
import json
import os
import random
import subprocess
from pathlib import Path

import pytest

RECEIPT = Path(__file__).resolve().parents[1] / "harness" / "receipt.sh"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env={"PATH": os.environ["PATH"], "HOME": str(repo.parent), "GIT_CONFIG_NOSYSTEM": "1"},
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=5,
    ).stdout.strip()


def start_repo(home: Path, files: dict[str, str], detect: bool) -> tuple[Path, str]:
    repo = home / "work"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "diff.renames", str(detect).lower())
    for name, content in files.items():
        (repo / name).write_text(content)
    git(repo, "add", ".")
    git(
        repo, "-c", "user.name=fixture", "-c", "user.email=rock@example.invalid",
        "commit", "-qm", "base",
    )
    return repo, git(repo, "rev-parse", "HEAD")


def check_receipts(repo: Path, base: str, changed: set[str], mapped: str) -> None:
    storage = repo.parent / "evidence"
    surface_map = repo.parent / "map.json"
    surface_map.write_text(json.dumps({mapped: "reef"}))
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(repo.parent),
        "GIT_CONFIG_NOSYSTEM": "1",
        "HARNESS_DIR": str(storage),
        "HARNESS_BASE_SHA": base,
        "HARNESS_SURFACE_MAP": str(surface_map),
    }
    paths = sorted(changed)
    encoded = b"".join(name.encode("utf-8") + b"\0" for name in paths)
    expected = {
        "exit": 0,
        "base_sha": base,
        "changed_paths": paths,
        "changed_paths_digest": hashlib.sha256(encoded).hexdigest(),
        "disturbed_surface_ids": ["reef"],
        "unmapped_paths": sorted(changed - {mapped}),
    }
    # Each fresh process reopens the same worktree and must append without
    # rewriting the first observation or counting its own receipt files.
    chain = storage / "receipts" / "chain.jsonl"
    previous: list[str] = []
    for _ in range(2):
        subprocess.run(["bash", str(RECEIPT), "true"], cwd=repo, env=env, check=True, timeout=5)
        lines = chain.read_text().splitlines()
        assert len(lines) == len(previous) + 1
        assert lines[:-1] == previous
        row = json.loads(lines[-1])
        assert {key: row[key] for key in expected} == expected
        assert row["surface_map_digest"]
        if previous:
            assert row["surface_map_digest"] == json.loads(previous[0])["surface_map_digest"]
        previous = lines


@pytest.mark.parametrize(("staged", "detect"), [(True, True), (False, True), (True, False)])
def test_move_keeps_unmapped_source(tmp_path: Path, staged: bool, detect: bool) -> None:
    """Dropping bed.txt from the paths, digest or unmapped evidence must fail."""
    repo, base = start_repo(tmp_path, {"bed.txt": "basalt"}, detect)
    (repo / "bed.txt").rename(repo / "reef.txt")
    if staged:
        git(repo, "add", "-A")
    check_receipts(repo, base, {"bed.txt", "reef.txt"}, "reef.txt")


@pytest.mark.parametrize("seed", range(10))
def test_edit_order_counts_each_path_once(tmp_path: Path, seed: int) -> None:
    """Reject duplicate staged edits, stale evidence and paths in operation order."""
    rng = random.Random(seed)
    edits = rng.sample(["ash.txt", "sand bar.txt", "tide\nline.txt", "wave.txt"], 2)
    source, target = rng.sample(["cliff.txt", "pool.txt", "stone.txt"], 2)
    files = {name: "dry" for name in edits}
    repo, base = start_repo(tmp_path, {**files, source: "basalt", "still.txt": "still"}, True)
    for name in edits:
        (repo / name).write_text("wet")
    (repo / source).rename(repo / target)
    staged = edits.copy()
    if seed % 2:
        staged.extend([source, target])
    rng.shuffle(staged)
    git(repo, "add", "--", *staged)
    rng.shuffle(edits)
    for name in edits:
        (repo / name).write_text("damp")
    check_receipts(repo, base, {source, target, *edits}, target)
