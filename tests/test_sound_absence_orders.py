"""A head size gap cannot erase or manufacture evidence in a pinned base tree."""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_BRANCH = b"def wet(x):\n    if x:\n        return True\n    else:\n        return False\n"


def _run(repo, command, *, data=None, code=0):
    result = subprocess.run(
        command, cwd=repo, input=data, capture_output=True, timeout=10,
        env={
            "PATH": os.environ["PATH"], "HOME": str(repo),
            "GIT_CONFIG_NOSYSTEM": "1", "PYTHONPATH": str(_ROOT),
        },
    )
    assert result.returncode == code, result.stderr
    return result.stdout.decode().strip()


def _git(repo, *args, data=None):
    return _run(repo, ["git", "-c", "user.name=fixture", "-c", "user.email=f@invalid",
                       *args], data=data)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    return tmp_path


def _commit(repo):
    _git(repo, "commit", "--allow-empty", "-qm", "snapshot")
    return _git(repo, "rev-parse", "HEAD")


def _stage(repo, path, content):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    _git(repo, "add", "--", path)


def _scan(repo, base, head, paths, code=0):
    selectors = [arg for path in paths for arg in ("--path", path)]
    return _run(repo, [
        sys.executable, "-B", "-m", "factory_runtime.cli", "advisory-scan",
        "--repo", str(repo), "--base", base, "--head", head, *selectors,
    ], code=code)


def _proof(path, component, tree):
    return dict(path=path, status="absent", component=component, parent_tree=tree)


def _check_large(scope, path, blob):
    assert scope["unknowns"] == [dict(path=path, blob=blob, reason="too-large")]


@pytest.mark.parametrize("size", [131071, 131072, 131073])
def test_added_file_at_size_boundary(repo, size):
    base = _commit(repo)
    _stage(repo, "rain.py", b"#" * size)
    head = _commit(repo)
    report = json.loads(_scan(repo, base, head, ["rain.py"]))
    assert report["patch_candidates"] == []
    current = report["snapshots"]["head"]["scope"]
    if size > 131072:
        assert current["status"] == "unknown"
        _check_large(current, "rain.py", _git(repo, "rev-parse", head + ":rain.py"))
        assert current["files_scanned"] == 0
        assert current["source_bytes"] == 0
    else:
        assert current["unknowns"] == []
        assert current["files_scanned"] == 1
        assert current["source_bytes"] == size
    prior = report["snapshots"]["base"]["scope"]
    tree = _git(repo, "rev-parse", base + "^{tree}")
    assert prior.get("proven_absent", []) == [_proof("rain.py", "rain.py", tree)]
    assert prior["unmatched_paths"] == []
    assert prior["status"] == "bounded-static-only"


@pytest.mark.parametrize("seed", range(10))
def test_rename_and_repeated_stage_preserve_path_local_evidence(repo, seed):
    rng = random.Random(seed)
    large = _BRANCH.ljust(131073, b"#")
    _stage(repo, "old.py", large)
    _stage(repo, "sky/keep.py", b"#")
    base = _commit(repo)
    moved = "sky/cloud/rain.py"
    small = "sky/haze/mist.py"
    paths = [moved, small, "sky/keep.py"]
    rng.shuffle(paths)
    for path in paths:
        if path == moved:
            (repo / "sky/cloud").mkdir()
            _git(repo, "mv", "old.py", moved)
        elif path == small:
            _stage(repo, small, large)
            _stage(repo, small, _BRANCH)
        else:
            _stage(repo, path, b"# changed")
    head = _commit(repo)
    _stage(repo, moved, _BRANCH)
    rng.shuffle(paths)
    report = json.loads(_scan(repo, base, head, paths))
    prior = report["snapshots"]["base"]["scope"]
    current = report["snapshots"]["head"]["scope"]
    assert current["status"] == "partial"
    _check_large(current, moved, _git(repo, "rev-parse", base + ":old.py"))
    assert current["files_scanned"] == 2
    assert current["source_bytes"] == len(_BRANCH) + len(b"# changed")
    assert [patch["path"] for patch in report["patch_candidates"]] == [small]
    tree = _git(repo, "rev-parse", base + ":sky")
    assert sorted(prior.get("proven_absent", []), key=lambda row: row["path"]) == [
        _proof(moved, "sky/cloud", tree), _proof(small, "sky/haze", tree),
    ]
    assert prior["unmatched_paths"] == []
    assert prior["status"] == "bounded-static-only"
    assert prior["unknowns"] == []
    assert prior["files_scanned"] == 1


@pytest.mark.parametrize("kind", ["file", "symlink", "gitlink", "missing-tree"])
def test_ancestor_cannot_supply_absence(repo, kind):
    blob = _git(repo, "hash-object", "-w", "--stdin", data=b"other")
    missing = "9" * len(blob)
    entry = {
        "file": f"100644 blob {blob}",
        "symlink": f"120000 blob {blob}",
        "gitlink": f"160000 commit {missing}",
        "missing-tree": f"040000 tree {missing}",
    }[kind]
    tree = _git(repo, "mktree", "--missing", data=f"{entry}\tsky\n".encode())
    base = _git(repo, "commit-tree", tree, "-m", "base")
    path = "sky/rain.py"
    _stage(repo, path, _BRANCH)
    head = _git(repo, "commit-tree", _git(repo, "write-tree"), "-p", base, "-m", "head")
    if kind == "missing-tree":
        assert _scan(repo, base, head, [path], code=2) == ""
        return
    report = json.loads(_scan(repo, base, head, [path]))
    prior = report["snapshots"]["base"]["scope"]
    assert prior["status"] == "unknown"
    mode, _, oid = entry.split()
    assert prior["unknowns"] == [
        dict(path=path, component="sky", parent_tree=tree, mode=mode, object=oid,
             reason="blocked-ancestor", status="unknown")
    ]
    assert prior.get("proven_absent", []) == []
    assert report["patch_candidates"] == []
