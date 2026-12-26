"""Normative: on macOS run trees live in a ``.noindex`` directory behind the configured path.

Falsifiers: leaving a new runs path where Spotlight indexes it, moving any run (its resolved
root is bound into its socket name, prompts and contracts), merging into or replacing an
existing ``.noindex`` directory, touching an operator's own link or a path already inside a
``.noindex`` directory, editing an ignore file `factory init` did not write, touching the runs
directory for a request ``create`` refuses, and ``run-checkout.sh clean`` refusing a run behind
the link.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from factory_runtime import runs_location
from factory_runtime.runs_location import prepare_runs
from harness import run_record

CHECKOUT = Path(run_record.__file__).parents[1] / "internal/setup/run-checkout.sh"


def a_run(runs: Path, name: str) -> Path:
    root = runs / name
    root.mkdir(parents=True)
    (root / "harness.json").write_text("{}")
    return root


def test_elsewhere_nothing_changes(tmp_path):
    runs = tmp_path / "runs"

    prepare_runs(runs, platform="linux")

    assert not runs.exists() and not (tmp_path / "runs.noindex").exists()


def test_a_new_runs_path_is_a_link_to_a_noindex_directory(tmp_path):
    runs = tmp_path / ".factory" / "runs"

    prepare_runs(runs, platform="darwin")
    prepare_runs(runs, platform="darwin")  # Idempotent.

    assert runs.is_symlink() and os.readlink(runs) == "runs.noindex"
    assert (tmp_path / ".factory" / "runs.noindex").is_dir()


def test_a_runs_directory_holding_a_run_stays_where_it_is(tmp_path, capsys):
    runs = tmp_path / "runs"
    before = a_run(runs, "r1").resolve()

    prepare_runs(runs, platform="darwin")

    assert runs.is_dir() and not runs.is_symlink()
    assert (runs / "r1").resolve() == before
    assert not (tmp_path / "runs.noindex").exists()
    assert "r1 is still there" in capsys.readouterr().err


def test_a_runs_directory_holding_a_link_stays_where_it_is(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / "elsewhere").symlink_to(tmp_path)

    prepare_runs(runs, platform="darwin")

    assert runs.is_dir() and not runs.is_symlink()


def test_the_runs_directory_moves_once_its_runs_are_gone(tmp_path):
    runs = tmp_path / "runs"
    a_run(runs, "r1")
    (runs / "lane-qualifications.jsonl").write_text('{"kept": true}\n')
    (runs / "r1.tar.gz").write_bytes(b"archive")
    prepare_runs(runs, platform="darwin")
    shutil.rmtree(runs / "r1")  # Cleaned up or archived.

    prepare_runs(runs, platform="darwin")

    assert runs.is_symlink() and os.readlink(runs) == "runs.noindex"
    assert (runs / "lane-qualifications.jsonl").read_text() == '{"kept": true}\n'
    assert (runs / "r1.tar.gz").read_bytes() == b"archive"


def test_an_existing_noindex_directory_is_never_merged_or_replaced(tmp_path, capsys):
    runs = tmp_path / "runs"
    runs.mkdir()
    target = tmp_path / "runs.noindex"
    target.mkdir()
    (target / "other").write_text("theirs\n")

    prepare_runs(runs, platform="darwin")

    assert runs.is_dir() and not runs.is_symlink()
    assert (target / "other").read_text() == "theirs\n"
    assert "already exists" in capsys.readouterr().err


def test_a_noindex_name_that_is_not_a_directory_is_left_alone(tmp_path, capsys):
    (tmp_path / "runs.noindex").write_text("not a directory\n")

    prepare_runs(tmp_path / "runs", platform="darwin")

    assert not os.path.lexists(tmp_path / "runs")
    assert "already exists" in capsys.readouterr().err


def test_a_missing_link_to_an_existing_noindex_directory_is_restored(tmp_path):
    a_run(tmp_path / "runs.noindex", "r1")

    prepare_runs(tmp_path / "runs", platform="darwin")

    assert (tmp_path / "runs" / "r1" / "harness.json").is_file()


def test_operator_links_and_noindex_ancestors_are_left_alone(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(elsewhere)
    inside = tmp_path / "cache.noindex" / "runs"
    inside.mkdir(parents=True)

    prepare_runs(linked, platform="darwin")
    prepare_runs(inside, platform="darwin")

    assert os.readlink(linked) == str(elsewhere)
    assert inside.is_dir() and not inside.is_symlink()
    assert not (tmp_path / "elsewhere.noindex").exists()
    assert not (tmp_path / "cache.noindex" / "runs.noindex").exists()


@pytest.mark.parametrize("name", ["runs", "scratch-runs"])
def test_the_factory_ignore_file_covers_the_link_and_its_target(tmp_path, name):
    factory = tmp_path / ".factory"
    factory.mkdir()
    (factory / ".gitignore").write_text(f"# Local integrity records\nkeys/\n{name}/\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    prepare_runs(factory / name, platform="darwin")
    (factory / name / "kept").write_text("x")

    lines = (factory / ".gitignore").read_text().splitlines()
    assert lines[-2:] == list(runs_location._ignore_lines(name))
    status = subprocess.run(["git", "-C", str(tmp_path), "status", "--porcelain",
                             "--untracked-files=all"], check=True, text=True,
                            capture_output=True).stdout
    assert f".factory/{name}" not in status


def test_an_operator_owned_ignore_file_is_not_edited(tmp_path):
    factory = tmp_path / ".factory"
    factory.mkdir()
    (factory / ".gitignore").write_text("*\n")

    prepare_runs(factory / "runs", platform="darwin")

    assert (factory / ".gitignore").read_text() == "*\n"


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "product"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=T",
                    "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    return repo


@pytest.mark.parametrize("run, task, budget", [
    ("../escape", b"Work", None),
    ("refused", b"  ", None),
    ("refused", b"Work", -1.0),
])
def test_a_refused_create_leaves_the_runs_path_untouched(tmp_path, repo, monkeypatch,
                                                          run, task, budget):
    monkeypatch.setattr(run_record, "prepare_runs",
                        lambda runs: prepare_runs(runs, platform="darwin"))
    runs = tmp_path / "runs"

    with pytest.raises(ValueError):
        run_record.create(runs, run, repo, task, budget=budget)

    assert not os.path.lexists(runs) and not os.path.lexists(tmp_path / "runs.noindex")


def test_a_new_run_beside_old_ones_is_created_in_place(tmp_path, repo, monkeypatch):
    monkeypatch.setattr(run_record, "prepare_runs",
                        lambda runs: prepare_runs(runs, platform="darwin"))
    runs = tmp_path / "runs"
    a_run(runs, "old")

    root = run_record.create(runs, "new", repo, b"Created beside an old run")

    assert root == runs.resolve() / "new" and not runs.is_symlink()
    assert run_record.load(runs, "new")[0] == root


def test_run_checkout_cleans_a_run_behind_the_link(tmp_path, repo, monkeypatch):
    tmux = shutil.which("tmux")
    if tmux is None:
        pytest.skip("tmux unavailable")
    monkeypatch.setattr(run_record, "prepare_runs",
                        lambda runs: prepare_runs(runs, platform="darwin"))
    root = run_record.create(repo / ".factory" / "runs", "done", repo, b"Finished work")
    assert (repo / ".factory" / "runs").is_symlink()
    (root / "validation").mkdir()
    (root / "validation" / "copy").write_text("rebuildable")
    (root / "evidence.json").write_text(json.dumps({"kept": True}))
    env = {**os.environ, "FACTORY_TMUX": tmux, "FACTORY_PYTHON": sys.executable,
           "TMUX_TMPDIR": str(tmp_path / "sockets")}

    listed = subprocess.run(["bash", str(CHECKOUT), "list", str(repo)], env=env,
                            capture_output=True, text=True)
    cleaned = subprocess.run(["bash", str(CHECKOUT), "clean", str(repo), "done"], env=env,
                             capture_output=True, text=True)

    assert "done" in listed.stdout, listed.stdout + listed.stderr
    assert cleaned.returncode == 0, cleaned.stderr
    assert not (root / "validation").exists()
    assert json.loads((root / "evidence.json").read_text()) == {"kept": True}
