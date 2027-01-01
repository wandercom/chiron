"""U-chiron-2534-1 requires nonempty string paths even in rehashed review evidence."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from factory_core.manifest import digest_obj
from factory_runtime.candidate_diff import (
    BASELINE_EMBEDDED,
    CandidateDiffError,
    build_candidate_review_context,
    embedded_baseline_files,
    verify_candidate_review_context,
)
from factory_runtime.snapshot import tree_digest

LEAVES = ("12", "83", "0", "1", "13", "99", "100", "2048", "65535", "9007199254740993")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        env={
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
        },
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture(params=range(10), ids="seed-{}".format)
def trees(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[str, Path, dict[str, str]]:
    leaf = LEAVES[request.param]
    source = tmp_path / "source"
    candidate = tmp_path / "candidate"
    paths = [leaf, f"ridge/{leaf}", f"vale/{leaf}"]
    for path in paths:
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        (source / path).write_bytes(f"old {path}\n".encode())
    _git(source, "init", "-q")
    _git(source, "add", ".")
    tree = _git(source, "write-tree")
    commit = _git(
        source,
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=test@example.invalid",
        "commit-tree",
        tree,
        "-m",
        "baseline",
    )
    state = {
        "object_store": str(source / ".git"),
        "resolved_commit": commit,
        "resolved_tree": tree,
        "subpath": "",
    }
    for path in paths:
        (candidate / path).parent.mkdir(parents=True, exist_ok=True)
        (candidate / path).write_bytes((source / path).read_bytes())
    return leaf, candidate, state


@pytest.fixture
def evidence(trees: tuple[str, Path, dict[str, str]], tmp_path: Path) -> tuple[str, Path]:
    leaf, candidate, state = trees
    for path in [leaf, f"ridge/{leaf}"]:
        (candidate / path).write_bytes(f"new {path}\n".encode())
    review = build_candidate_review_context(
        target_state=state,
        candidate_root=candidate,
        candidate_digest=tree_digest(candidate),
        construction_mode="regenerate",
        baseline_storage=BASELINE_EMBEDDED,
    )
    file = tmp_path / "review.json"
    file.write_text(json.dumps(review), encoding="utf-8")
    return leaf, file


def test_numeric_filenames_survive_repeated_verification_and_reopening(
    evidence: tuple[str, Path],
) -> None:
    leaf, file = evidence
    expected = [leaf, f"ridge/{leaf}"]
    original = file.read_bytes()
    baseline, changes = json.loads(original)
    assert sorted(row["path"] for row in embedded_baseline_files(baseline)) == [
        *expected,
        f"vale/{leaf}",
    ]
    assert [(row["path"], row["kind"]) for row in changes["changes"]] == [
        (path, "modified") for path in expected
    ]
    assert changes["changed_path_digest"] == digest_obj(expected)
    for _ in range(2):
        verify_candidate_review_context(baseline, changes)
        assert [baseline, changes] == json.loads(original)
    verify_candidate_review_context(*json.loads(file.read_bytes()))


def test_rehashed_number_cannot_stand_in_for_string_path(evidence: tuple[str, Path]) -> None:
    leaf, file = evidence
    baseline, changes = json.loads(file.read_bytes())
    verify_candidate_review_context(baseline, changes)
    rows = changes["changes"]
    assert rows[0]["path"] == leaf
    rows[0]["path"] = int(leaf)
    del changes["change_set_digest"]
    changes["change_set_digest"] = digest_obj(changes)
    altered = file.with_name("altered.json")
    altered.write_text(json.dumps([baseline, changes]), encoding="utf-8")
    reopened, updated = json.loads(altered.read_bytes())
    assert updated["changed_path_digest"] == digest_obj([leaf, f"ridge/{leaf}"])
    assert updated["changed_path_digest"] != digest_obj([r["path"] for r in updated["changes"]])
    with pytest.raises(CandidateDiffError):
        verify_candidate_review_context(reopened, updated)
    verify_candidate_review_context(*json.loads(file.read_bytes()))


@pytest.mark.parametrize("prefix", ["", "ridge/"])
def test_isolated_edit_only_changes_the_selected_path(
    trees: tuple[str, Path, dict[str, str]], prefix: str
) -> None:
    leaf, candidate, state = trees
    path = prefix + leaf
    (candidate / path).write_bytes(b"isolated edit\n")
    baseline, changes = build_candidate_review_context(
        target_state=state,
        candidate_root=candidate,
        candidate_digest=tree_digest(candidate),
        construction_mode="regenerate",
        baseline_storage=BASELINE_EMBEDDED,
    )
    assert [row["path"] for row in changes["changes"]] == [path]
    assert changes["changed_path_digest"] == digest_obj([path])
    verify_candidate_review_context(baseline, changes)
    assert (candidate / "vale" / leaf).read_bytes() == f"old vale/{leaf}\n".encode()


@pytest.mark.parametrize("invalid", ["", None, False, 12.5, [], {}])
def test_other_invalid_paths_are_refused(evidence: tuple[str, Path], invalid: object) -> None:
    _, file = evidence
    baseline, changes = json.loads(file.read_bytes())
    changes["changes"][1]["path"] = invalid
    del changes["change_set_digest"]
    changes["change_set_digest"] = digest_obj(changes)
    with pytest.raises(CandidateDiffError):
        verify_candidate_review_context(baseline, changes)
