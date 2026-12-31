"""U-chiron-2073-1 regressions for literal paths, options and standard input in Git reads."""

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
REFUSAL = "options that write a file or run a diff program are refused"


def run(cwd, *args, stdin=""):
    return subprocess.run(
        args,
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=5,
        env={
            "PATH": os.environ["PATH"],
            # Apple Git may emit a sandbox warning when it has to discover a temp directory.
            "TMPDIR": str(cwd),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "LC_ALL": "C",
        },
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


def read(repo, *args, stdin=""):
    # Starting outside the fixture makes ignoring -C observable.
    result = run(repo.parent, sys.executable, READER, "-C", repo, *args, stdin=stdin)
    # Neither a literal path nor a refused option may create a report in either directory.
    assert not (repo / "report").exists(), args
    assert not (repo.parent / "report").exists(), args
    return result


def diff(repo, *args):
    result = read(repo, "diff", *args)
    assert result.returncode == 0, (args, result.stderr)
    assert result.stderr == ""
    return result.stdout.splitlines()


@pytest.mark.parametrize("seed", range(10))
def test_diff_selection_survives_reordering_and_retries(repo, seed):
    """Refusing a literal, dropping the filter, or losing a row on retry breaks the counts."""
    description = ("Dunes", "", "Wind " * 2048)[seed % 3]
    (repo / ".git" / "description").write_text(description)
    selections = {
        NOTES: [NOTES_ROW],
        CONTROL: [NOTES_ROW],
        "index.txt": [INDEX_ROW],
        "atlas.txt": [],
    }
    paths = list(selections)
    random.Random(seed).shuffle(paths)
    assert sorted(diff(repo, "--numstat")) == [NOTES_ROW, INDEX_ROW]
    for path in paths + paths[::-1]:
        assert diff(repo, "--numstat", "--", path) == selections[path]
    assert diff(repo, "--numstat", "--", NOTES, CONTROL, "atlas.txt") == [NOTES_ROW]
    assert sorted(diff(repo, "--numstat", "--", *paths)) == [NOTES_ROW, INDEX_ROW]


@pytest.mark.parametrize("path", [CONTROL, NOTES])
def test_selected_patch_matches_complete_diff(repo, path):
    """A correct count cannot hide a wrong file, missing hunk or swapped edit."""
    original = run(repo, "git", "diff", "--patch")
    original.check_returncode()
    # Either repository-supplied program would fail the read if the guard were lost.
    info = repo / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("*.txt diff=books\n")
    run(repo, "git", "config", "diff.external", "false").check_returncode()
    run(repo, "git", "config", "diff.books.textconv", "false").check_returncode()
    full = diff(repo, "--patch")
    assert full == original.stdout.splitlines()
    assert [line for line in full if line.startswith("diff --git ")] == [
        f"diff --git a/{NOTES} b/{NOTES}",
        "diff --git a/index.txt b/index.txt",
    ]
    selected = diff(repo, "--patch", "--", path)
    assert selected == full[: full.index("diff --git a/index.txt b/index.txt")]
    assert selected[-6:] == [
        f"--- a/{NOTES}",
        f"+++ b/{NOTES}",
        "@@ -1,2 +1,2 @@",
        " Dunes",
        "-Sand",
        "+Wind",
    ]


def test_rev_parse_only_qualifies_names_with_refused_prefixes(repo):
    """rev-parse echoes paths, exposing both dropped operands and extra ./ prefixes."""
    unchanged = ("index.txt", "-x.txt", "--no-index", "--", "-")
    others = ("./-x.txt", "shelf/-leaf.txt")
    paths = (*unchanged, NOTES, CONTROL, *others, "--ext-diff", "--textconv")
    result = read(repo, "rev-parse", "--", *paths)
    assert result.returncode == 0, result.stderr
    expected = ("--", *unchanged, CONTROL, CONTROL, *others, "./--ext-diff", "./--textconv")
    assert result.stdout == "\n".join(expected) + "\n"
    assert result.stderr == ""


def test_rev_parse_parseopt_preserves_the_supplied_flag(repo):
    """Qualifying -v as ./-v turns the requested flag into a positional argument."""
    spec = "books [options]\n--\nv,verbose show titles\n"
    result = read(repo, "rev-parse", "--parseopt", "--", "-v", stdin=spec)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "set -- -v --\n"
    assert result.stderr == ""


def no_index(repo, left, right, *, stdin=""):
    # Git reports operand spellings in the row, so each pair needs its own reference.
    args = ("diff", "--no-index", "--numstat", "--", left, right)
    expected = run(repo, "git", *args, stdin=stdin)
    result = read(repo, *args, stdin=stdin)
    assert result.returncode == expected.returncode, (args, result.stderr)
    assert result.stdout == expected.stdout
    assert result.stderr == expected.stderr == ""
    return result


def test_no_index_distinguishes_piped_input_from_a_file_named_dash(repo):
    """Reading ./- in place of stdin hides the Sand to Wind replacement entirely."""
    (repo / "-").write_text("Dunes\nWind\n")
    before = "Dunes\nSand\n"
    piped = no_index(repo, "-", CONTROL, stdin=before)
    assert piped.returncode == 1
    assert piped.stdout.startswith("1\t1\t")
    on_disk = no_index(repo, "./-", CONTROL, stdin=before)
    assert on_disk.returncode == 0
    assert on_disk.stdout == ""


@pytest.mark.parametrize(
    ("left", "right"),
    [
        pytest.param("-x.txt", "--no-index", id="option-like-filenames"),
        pytest.param("--", "-", id="separator-and-stdin"),
    ],
)
def test_no_index_preserves_git_operands_and_reports_a_difference(repo, left, right):
    """A bare '-' reads stdin. Other bare names can silently change the reported paths."""
    (repo / left).write_text("Shelf\nSand\n")
    (repo / right).write_text("Shelf\nWind\nClay\n")
    qualified = (f"./{left}", f"./{right}")
    for paths in (qualified, (left, right)):
        result = no_index(repo, *paths)
        # Empty stdin removes both lines. The file replaces Sand with Wind and Clay.
        counts = "0\t2\t" if paths[1] == "-" else "2\t1\t"
        assert result.returncode == 1, (paths, result.stderr)
        assert result.stdout.startswith(counts)


@pytest.mark.parametrize("path", [CONTROL, NOTES])
@pytest.mark.parametrize(
    ("subcommand", "expected"),
    [("ls-files", f"{NOTES}\n"), ("rev-parse", f"--\n{CONTROL}\n")],
    ids=["ls-files", "rev-parse"],
)
def test_bibliography_selection_outside_diff(repo, subcommand, expected, path):
    """A diff-only fix still refuses the same file when listing or resolving it."""
    result = read(repo, subcommand, "--", path)
    assert result.returncode == 0, (path, result.stderr)
    assert result.stdout == expected
    assert result.stderr == ""


@pytest.mark.parametrize("path", [CONTROL, NOTES])
def test_status_selects_notes_without_running_repository_programs(repo, path):
    """An unguarded status can run the configured file monitor or an index hook."""
    hook = repo / ".git" / "hooks" / "post-index-change"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\n: > .git/ran\n")
    hook.chmod(0o755)
    run(repo, "git", "config", "core.fsmonitor", hook.relative_to(repo)).check_returncode()
    marker = repo / ".git" / "ran"
    args = ("status", "--porcelain=v1", "--", path)
    result = read(repo, *args)
    assert result.returncode == 0, result.stderr
    # The index adds the notes and the worktree modifies them.
    assert result.stdout == f"AM {NOTES}\n"
    assert result.stderr == ""
    assert not marker.exists()
    # Prove the same repository can actually trigger the marker without the reader.
    run(repo, "git", *args).check_returncode()
    assert marker.exists()


def test_option_names_after_separator_select_only_the_staged_files(repo):
    """A second -- is a filename. Even an exact option spelling must select a file."""
    names = (
        "--",
        "--ext-diff",
        "--ext-diff-index",
        "--output",
        "--output-catalog.txt",
        "--output=report",
        "--textconv",
        "--textconv-entries",
    )
    for name in names:
        (repo / name).write_text("Grasses\n")
    run(repo, "git", "add", "--", *names).check_returncode()
    expected = [f"1\t0\t{name}" for name in names]
    for paths in (tuple(f"./{name}" for name in names), names):
        assert diff(repo, "--cached", "--numstat", "--", *paths) == expected


@pytest.mark.parametrize(
    "args",
    [
        ("diff", "--numstat", "--output=report", "--", CONTROL),
        ("diff", "--numstat", "--output", "report", "--", CONTROL),
        ("diff", "--numstat", "--ext-diff", "--", CONTROL),
        ("diff", "--numstat", "--textconv", "--", CONTROL),
        ("diff", "--numstat", "--output=report"),
        ("diff", "--numstat", "--output=report", "--", NOTES),
        ("log", "--output=report", "--", CONTROL),
        ("show", "--textconv", "--", CONTROL),
        ("status", "--output=report", "--", CONTROL),
        ("rev-parse", "--output=report", "--", CONTROL),
        ("ls-files", "--output=report", "--", CONTROL),
    ],
    ids=" ".join,
)
def test_separator_does_not_authorize_earlier_options(repo, args):
    """Passing a dangerous option to Git would allow a write or program execution."""
    result = read(repo, *args)
    assert result.returncode == 64, (args, result.stderr)
    assert result.stdout == ""
    assert REFUSAL in result.stderr
    assert diff(repo, "--numstat", "--", CONTROL) == [NOTES_ROW]


def test_separator_does_not_allow_staging(repo):
    """Passing through an index write would replace the staged Sand with Wind."""
    result = read(repo, "add", "--", CONTROL)
    assert result.returncode == 64
    assert result.stdout == ""
    assert result.stderr
    staged = run(repo, "git", "show", f":{NOTES}")
    staged.check_returncode()
    assert staged.stdout == "Dunes\nSand\n"


@pytest.mark.parametrize("subcommand", ["diff", "log", "show"])
@pytest.mark.parametrize("path", [CONTROL, NOTES])
def test_invalid_revision_preserves_git_failure_and_allows_retry(repo, path, subcommand):
    """A failed read must not look like an empty diff or poison the next selection."""
    args = (subcommand, "--numstat", "missing-revision", "--", path)
    expected = run(repo, "git", *args)
    assert expected.returncode != 0
    result = read(repo, *args)
    assert result.returncode == expected.returncode
    assert result.stdout == expected.stdout == ""
    assert result.stderr == expected.stderr
    assert "missing-revision" in result.stderr
    assert diff(repo, "--numstat", "--", path) == [NOTES_ROW]
