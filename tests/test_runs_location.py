"""Normative: on macOS run trees live in a ``.noindex`` directory behind the configured path.

Falsifiers: leaving runs where Spotlight indexes them, moving runs while a run's tmux server is
live, merging into or replacing an existing ``.noindex`` directory, touching an operator's own
link or a path already inside a ``.noindex`` directory, editing an ignore file `factory init`
did not write, and breaking the identity check of a run created before the move.
"""

import json
import os
import socket
import subprocess
import tempfile
from pathlib import Path

import pytest

from factory_runtime import runs_location
from factory_runtime.runs_location import MIGRATED_FROM, prepare_runs, socket_matches, socket_name
from harness import run_record


def old_run(runs: Path, name: str, **extra) -> Path:
    root = runs / name
    root.mkdir(parents=True)
    doc = {"tmux_socket": socket_name(root.resolve()), **extra}
    (root / "harness.json").write_text(json.dumps(doc))
    return root


def test_elsewhere_nothing_changes(tmp_path):
    runs = tmp_path / "runs"
    old_run(runs, "r1")

    prepare_runs(runs, platform="linux")

    assert runs.is_dir() and not runs.is_symlink()
    assert not (tmp_path / "runs.noindex").exists()


def test_a_new_runs_path_is_a_link_to_a_noindex_directory(tmp_path):
    runs = tmp_path / ".factory" / "runs"

    prepare_runs(runs, platform="darwin")

    assert runs.is_symlink() and os.readlink(runs) == "runs.noindex"
    assert (tmp_path / ".factory" / "runs.noindex").is_dir()
    assert not (tmp_path / ".factory" / "runs.noindex" / MIGRATED_FROM).exists()


def test_existing_runs_move_once_and_keep_their_identity(tmp_path):
    runs = tmp_path / "factory-runs"
    before = old_run(runs, "r1").resolve()
    (runs / "r1.log").write_text("kept\n")

    prepare_runs(runs, platform="darwin")
    prepare_runs(runs, platform="darwin")  # Idempotent.

    target = tmp_path / "factory-runs.noindex"
    assert runs.is_symlink() and os.readlink(runs) == target.name
    assert (runs / "r1.log").read_text() == "kept\n"
    assert (target / MIGRATED_FROM).read_text() == f"{before.parent}\n"
    after = (runs / "r1").resolve()
    assert after != before
    recorded = json.loads((after / "harness.json").read_text())["tmux_socket"]
    assert socket_matches(after, recorded)
    assert not socket_matches(after, socket_name(tmp_path / "elsewhere" / "r1"))
    assert before.exists()  # Recorded absolute paths keep resolving through the link.


@pytest.fixture
def short_tmp():
    # AF_UNIX paths are limited to ~104 bytes; pytest's tmp_path can be longer.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        yield Path(directory)


def test_a_live_run_defers_the_move(tmp_path, short_tmp):
    server_dir = short_tmp / f"tmux-{os.getuid()}"
    server_dir.mkdir()
    runs = tmp_path / "runs"
    old_run(runs, "live", tmux_tmpdir=str(short_tmp))
    name = json.loads((runs / "live" / "harness.json").read_text())["tmux_socket"]
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(server_dir / name))
    server.listen(1)
    try:
        prepare_runs(runs, platform="darwin")
    finally:
        server.close()

    assert runs.is_dir() and not runs.is_symlink()
    assert not (tmp_path / "runs.noindex").exists()


def test_a_stale_socket_does_not_defer_the_move(tmp_path, short_tmp):
    server_dir = short_tmp / f"tmux-{os.getuid()}"
    server_dir.mkdir()
    runs = tmp_path / "runs"
    old_run(runs, "done", tmux_tmpdir=str(short_tmp))
    name = json.loads((runs / "done" / "harness.json").read_text())["tmux_socket"]
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(server_dir / name))
    stale.close()  # The socket file stays; nothing accepts on it.

    prepare_runs(runs, platform="darwin")

    assert runs.is_symlink()


def test_an_existing_noindex_directory_is_never_merged_or_replaced(tmp_path, capsys):
    runs = tmp_path / "runs"
    old_run(runs, "r1")
    target = tmp_path / "runs.noindex"
    target.mkdir()
    (target / "other").write_text("theirs\n")

    prepare_runs(runs, platform="darwin")

    assert runs.is_dir() and not runs.is_symlink()
    assert (target / "other").read_text() == "theirs\n"
    assert "already exists" in capsys.readouterr().err


def test_a_missing_link_to_an_existing_noindex_directory_is_restored(tmp_path):
    target = tmp_path / "runs.noindex"
    old_run(target, "r1")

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


def test_the_factory_ignore_file_covers_the_link_and_its_target(tmp_path):
    factory = tmp_path / ".factory"
    factory.mkdir()
    (factory / ".gitignore").write_text("# Local integrity records\nkeys/\nruns/\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    old_run(factory / "runs", "r1")

    prepare_runs(factory / "runs", platform="darwin")

    lines = (factory / ".gitignore").read_text().splitlines()
    assert lines[-2:] == list(runs_location.IGNORE_LINES)
    status = subprocess.run(["git", "-C", str(tmp_path), "status", "--porcelain",
                             "--untracked-files=all"], check=True, text=True,
                            capture_output=True).stdout
    assert ".factory/runs" not in status


def test_an_operator_owned_ignore_file_is_not_edited(tmp_path):
    factory = tmp_path / ".factory"
    factory.mkdir()
    (factory / ".gitignore").write_text("*\n")

    prepare_runs(factory / "runs", platform="darwin")

    assert (factory / ".gitignore").read_text() == "*\n"


def test_a_run_created_before_the_move_still_loads(tmp_path, monkeypatch):
    repo = tmp_path / "product"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=T",
                    "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    runs = tmp_path / "runs"
    monkeypatch.setattr(run_record, "prepare_runs", lambda runs: None)  # The old layout.
    root = run_record.create(runs, "before", repo, b"Created at the old location")
    assert not runs.is_symlink()

    prepare_runs(runs, platform="darwin")

    moved, doc = run_record.load(runs, "before")
    assert moved != root and moved.parent.name == "runs.noindex"
    assert doc["run_id"] == "before"
