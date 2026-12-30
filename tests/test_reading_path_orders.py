"""Regression for U-chiron-2073-1. A diff separator makes the remaining names paths."""

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

READER = Path(__file__).resolve().parents[1] / "harness" / "git_read.py"
NOTES = "--output-notes.txt"
CONTROL = f"./{NOTES}"
NOTES_ROW = f"1\t1\t{NOTES}"
INDEX_ROW = "2\t0\tindex.txt"


def run(repo, *args):
    return subprocess.run(
        args, cwd=repo, capture_output=True, text=True, timeout=5,
        env={"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C"},
    )


@pytest.fixture
def repo(tmp_path):
    directory = tmp_path / "books"
    directory.mkdir()
    run(directory, "git", "init", "-q").check_returncode()
    (directory / NOTES).write_text("Dunes\nSand\n")
    (directory / "index.txt").write_text("Shelf\n")
    (directory / "atlas.txt").write_text("Ridges\n")
    run(directory, "git", "add", "--", NOTES, "index.txt", "atlas.txt").check_returncode()
    # One replacement, two additions, and no change to the atlas.
    (directory / NOTES).write_text("Dunes\nWind\n")
    (directory / "index.txt").write_text("Shelf\nReeds\nClay\n")
    return directory


def read(repo, *args):
    return run(repo, sys.executable, READER, "-C", repo, *args)


def diff(repo, *args):
    result = read(repo, "diff", *args)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout.splitlines()


@pytest.mark.parametrize("seed", range(10))
def test_diff_selection_survives_reordering_and_retries(repo, seed):
    """Refusing a literal, dropping the filter, or losing a row on retry breaks the counts."""
    description = ("Dunes", "", "Wind " * 2048)[seed % 3]
    (repo / ".git" / "description").write_text(description)
    rng = random.Random(seed)
    paths = [NOTES, CONTROL, "index.txt"]
    rng.shuffle(paths)
    assert sorted(diff(repo, "--numstat")) == [NOTES_ROW, INDEX_ROW]
    for path in paths + paths[::-1]:
        expected = INDEX_ROW if path == "index.txt" else NOTES_ROW
        assert diff(repo, "--numstat", "--", path) == [expected]
    assert diff(repo, "--numstat", "--", "atlas.txt") == []
    assert sorted(diff(repo, "--numstat", "--", *paths)) == [NOTES_ROW, INDEX_ROW]


@pytest.mark.parametrize("path", [CONTROL, NOTES])
def test_selected_patch_matches_complete_diff(repo, path):
    """A correct count cannot hide a wrong file, missing hunk or swapped edit."""
    full = diff(repo, "--patch")
    assert [line for line in full if line.startswith("diff --git ")] == [
        f"diff --git a/{NOTES} b/{NOTES}", "diff --git a/index.txt b/index.txt",
    ]
    selected = diff(repo, "--patch", "--", path)
    assert selected == full[:full.index("diff --git a/index.txt b/index.txt")]
    assert selected[-6:] == [
        f"--- a/{NOTES}", f"+++ b/{NOTES}", "@@ -1,2 +1,2 @@", " Dunes", "-Sand", "+Wind",
    ]


@pytest.mark.parametrize("option", ["--output=report", "--ext-diff", "--textconv"])
def test_separator_does_not_authorize_earlier_options(repo, option):
    """Passing a dangerous option to Git would allow a write or program execution."""
    result = read(repo, "diff", "--numstat", option, "--", CONTROL)
    assert result.returncode == 64
    assert result.stdout == ""
    assert "refused" in result.stderr
    assert not (repo / "report").exists()
    assert diff(repo, "--numstat", "--", CONTROL) == [NOTES_ROW]


def test_invalid_revision_preserves_git_failure_and_allows_retry(repo):
    """A failed read must not look like an empty diff or poison the next selection."""
    args = ("diff", "--numstat", "missing-revision", "--", CONTROL)
    expected = run(repo, "git", *args)
    assert expected.returncode != 0
    result = read(repo, *args)
    assert result.returncode == expected.returncode
    assert result.stdout == ""
    assert "missing-revision" in result.stderr
    assert diff(repo, "--numstat", "--", CONTROL) == [NOTES_ROW]
