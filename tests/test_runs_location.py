"""Normative: on macOS run trees live in a ``.noindex`` directory behind the configured path.

Falsifiers: leaving a new runs path where Spotlight indexes it, moving any run (its resolved
root is bound into its socket name, prompts and contracts), merging into or replacing an
existing ``.noindex`` directory, touching an operator's own link or a path already inside a
``.noindex`` directory, showing run files as untracked or editing a tracked ignore file to hide
them, touching the runs directory for a request ``create`` refuses, a keeper losing its claim on
a run behind the link, and ``run-checkout.sh clean`` refusing a run behind the link.
"""

import functools
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from factory_runtime import runs_location, storage
from factory_runtime.runs_location import planned_runs, prepare_runs
from harness import keeper_driver, keeper_prepare, keeper_settings, run_lifecycle, run_record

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


def untracked(repo: Path) -> str:
    return subprocess.run(["git", "-C", str(repo), "status", "--porcelain",
                           "--untracked-files=all"], check=True, text=True,
                          capture_output=True).stdout


@pytest.mark.parametrize("name", ["runs", "scratch [runs]"])
@pytest.mark.parametrize("ignore", [".gitignore", ".factory/.gitignore"])
def test_git_ignores_the_link_and_its_target_without_a_tracked_edit(tmp_path, name, ignore):
    """Chiron itself ignores `.factory/runs/` only in its root .gitignore."""
    factory = tmp_path / ".factory"
    factory.mkdir()
    (tmp_path / ignore).write_text("runs/\n.factory/runs/\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", ignore], check=True)
    exclude = tmp_path / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("mine")  # No final newline.

    prepare_runs(factory / name, platform="darwin")
    (factory / name / "kept").write_text("x")
    (factory / name).unlink()
    prepare_runs(factory / name, platform="darwin")  # Linked again: the lines are not repeated.

    assert untracked(tmp_path) == f"A  {ignore}\n"
    lines = exclude.read_text().splitlines()
    assert lines[0] == "mine" and len(lines) == 3


@pytest.mark.parametrize("linked", ["info", "info/exclude"])
def test_a_linked_exclude_file_is_not_followed(tmp_path, capsys, linked):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    theirs = tmp_path / "theirs" / "exclude"
    theirs.parent.mkdir()
    theirs.write_text("keep\n")
    info = tmp_path / ".git" / "info"
    shutil.rmtree(info, ignore_errors=True)
    if linked == "info":
        info.symlink_to(theirs.parent)
    else:
        info.mkdir()
        (info / "exclude").symlink_to(theirs)

    prepare_runs(tmp_path / "runs", platform="darwin")

    assert theirs.read_text() == "keep\n" and (tmp_path / "runs").is_symlink()
    assert "could not add /runs and /runs.noindex/" in capsys.readouterr().err


@pytest.mark.parametrize("runs", [".", ".."])
def test_a_runs_path_without_a_name_of_its_own_is_left_alone(tmp_path, monkeypatch, runs):
    inside = tmp_path / "outer" / "inner"
    inside.mkdir(parents=True)
    monkeypatch.chdir(inside)

    prepare_runs(Path(runs), platform="darwin")

    assert planned_runs(Path(runs), platform="darwin") == Path(runs).resolve()
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["inner", "outer"]


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "product"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=T",
                    "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    "commit", "-q", "--allow-empty", "-m", "base"], check=True)
    return repo


@pytest.fixture
def on_macos(monkeypatch):
    for function in (planned_runs, prepare_runs):
        monkeypatch.setattr(runs_location, function.__name__,
                            functools.partial(function, platform="darwin"))


@pytest.mark.parametrize("run, task, budget", [
    ("../escape", b"Work", None),
    ("refused", b"  ", None),
    ("refused", b"Work", -1.0),
])
def test_a_refused_create_leaves_the_runs_path_untouched(tmp_path, repo, on_macos,
                                                          run, task, budget):
    runs = tmp_path / "runs"

    with pytest.raises(ValueError):
        run_record.create(runs, run, repo, task, budget=budget)

    assert not os.path.lexists(runs) and not os.path.lexists(tmp_path / "runs.noindex")


@pytest.mark.parametrize("refusal", ["prepared", "exceptional", "subdirectory", "entrypoint",
                                     "dash"])
def test_a_late_refusal_leaves_the_runs_path_untouched(tmp_path, repo, monkeypatch, on_macos,
                                                       refusal):
    runs, arguments, target = tmp_path / "runs", {}, repo
    if refusal == "prepared":
        arguments["prepared"] = {"run_id": "another"}
    elif refusal == "exceptional":
        arguments["exceptional"] = " "
    elif refusal == "subdirectory":
        target = repo / "inner"
        target.mkdir()
    elif refusal == "entrypoint":
        inside = repo / "bin"
        inside.mkdir()
        (inside / "claude").write_text("#!/bin/sh\n")
        (inside / "claude").chmod(0o755)
        monkeypatch.setenv("FACTORY_AGENT_BIN", str(inside))
    else:
        monkeypatch.setenv("FACTORY_REQUIRE_DASH", "1")
        monkeypatch.setenv("FACTORY_DASH_CONTRACT", "relative")

    with pytest.raises(ValueError):
        run_record.create(runs, "refused", target, b"Work", **arguments)

    assert not os.path.lexists(runs) and not os.path.lexists(tmp_path / "runs.noindex")


def test_an_older_run_put_back_after_the_switch_still_loads_and_archives(tmp_path, repo,
                                                                         on_macos):
    if shutil.which("tmux") is None:
        pytest.skip("tmux unavailable")
    runs = tmp_path / "runs"
    a_run(runs, "other")  # Keeps the directory in place, as before this feature.
    old = run_record.create(runs, "old", repo, b"Made before the switch")
    shutil.move(old, tmp_path / "aside")
    shutil.rmtree(runs / "other")
    run_record.create(runs, "new", repo, b"Makes the link")
    assert runs.is_symlink()
    shutil.move(tmp_path / "aside", runs / "old")

    root, doc = run_record.load(runs, "old")

    assert root == old and doc["tmux_socket"] == run_record.socket_name(old)
    assert storage.archive_run(runs, "old", completed=True, apply=True)["applied"]
    # A run from some other directory is still refused.
    shutil.copytree(runs / "new", runs / "copy")
    record = json.loads((runs / "copy" / "harness.json").read_text())
    (runs / "copy" / "harness.json").write_text(json.dumps({**record, "run_id": "copy"}))
    with pytest.raises(ValueError, match="socket does not match"):
        run_record.load(runs, "copy")


def test_a_keeper_still_holds_and_counts_its_runs_behind_the_link(tmp_path, repo, monkeypatch,
                                                                  on_macos):
    home = tmp_path / "keeper"
    driver = keeper_driver.FactoryDriver(home)
    root = run_record.create(driver.runs, "one", repo, b"Claimed work")
    assert root.parent.name == "runs.noindex"
    hold = keeper_prepare.hold_path(root)
    hold.parent.mkdir()
    hold.write_text(json.dumps({"state": "held"}))
    keeper_prepare.set_stop_at(root, 100.0)

    assert keeper_prepare.hold_state(root) == "held"
    assert run_lifecycle.claimed(root)
    assert keeper_prepare.claim_ending(root, 100.0) and not keeper_prepare.claim_ending(root, 99.0)

    other = "factory-" + hashlib.sha256(b"elsewhere").hexdigest()[:20]
    sockets = tmp_path / "sockets"
    sockets.write_text("".join(f"/tmp/tmux-{os.getuid()}/{name}\n" for name in
                               (run_record.socket_name(root), other)))
    monkeypatch.setattr(keeper_settings, "LINUX_SOCKETS", sockets)
    assert driver.foreign() == 1


def test_a_new_run_beside_old_ones_is_created_in_place(tmp_path, repo, on_macos):
    runs = tmp_path / "runs"
    a_run(runs, "old")

    root = run_record.create(runs, "new", repo, b"Created beside an old run")

    assert root == runs.resolve() / "new" and not runs.is_symlink()
    assert run_record.load(runs, "new")[0] == root


def test_run_checkout_cleans_a_run_behind_the_link(tmp_path, repo, on_macos):
    tmux = shutil.which("tmux")
    if tmux is None:
        pytest.skip("tmux unavailable")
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
