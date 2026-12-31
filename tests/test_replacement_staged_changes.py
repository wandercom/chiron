"""#99 and round-three regressions. Replacement must preserve the Tester's uncommitted work."""

import json
import os
import re
import shlex
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from harness import role_inputs

IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")
# The temporary path itself can contain "-staged-" or ".git/index".
STAGED_DIAGNOSTIC = re.compile(r"(?<![\w./-])(?:staged|staging area|index)\b", re.IGNORECASE)
INDEX_DIAGNOSTIC = re.compile(r"\b(?:index|sharedindex|staging area)\b", re.IGNORECASE)
SYMLINK_DIAGNOSTIC = re.compile(r"\b(?:symlink(?:ed)?|symbolic link)\b", re.IGNORECASE)


def _git(repo, *args):
    # Background maintenance after a fixture commit can remove maintenance.lock
    # between snapshots, independently of verification.
    return subprocess.run(
        ["git", "-c", "maintenance.auto=false", *args],
        cwd=repo,
        env={"PATH": os.environ["PATH"], "HOME": str(repo.parent), "GIT_CONFIG_NOSYSTEM": "1"},
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout


def _commit(repo, message):
    _git(repo, *IDENTITY, "commit", "-qm", message)


def _harness(runs, repo, module, action, *options):
    # Run creation reads operator settings, so give it the same private home as verification.
    home = str(runs.parent)
    command = [sys.executable, "-B", "-P", "-m", module, action]
    return subprocess.run(
        [*command, "--runs", str(runs), "--run", "task", "--repo", str(repo), *options],
        cwd=home,
        env={
            "PATH": os.environ["PATH"],
            "HOME": home,
            "TMPDIR": home,
            "TMUX_TMPDIR": home,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.fixture
def staged_tester(tmp_path):
    source, runs, tester = tmp_path / "source", tmp_path / "runs", tmp_path / "tester"
    source.mkdir()
    _git(source, "init", "-q")
    (source / "api.txt").write_text("original\n")
    (source / ".gitignore").write_text("/build/\n")
    _git(source, "add", "api.txt", ".gitignore")
    _commit(source, "public interface")

    task = tmp_path / "task.txt"
    task.write_text("Test the public interface")
    created = _harness(runs, source, "harness.run_record", "create", "--task-file", str(task))
    assert created.returncode == 0, created.stderr
    root = runs / "task"
    receipt = role_inputs.prepare(runs, "task", "tester", tester, ["api.txt", ".gitignore"], [])
    assert role_inputs.verify(runs, "task", "tester", tester, replacing=False) == receipt
    lanes = root / "tmux-lanes"
    lanes.mkdir(exist_ok=True)
    launch = {
        "schema_version": "factory-tmux-lane/1",
        "run_id": "task",
        "role": "tester",
        "slot": "tester",
        "lane": "tester",
        "repository": str(tester),
        "status": "active",
    }
    (lanes / "tester-launch.jsonl").write_text(json.dumps(launch) + "\n")

    (tester / "api.txt").write_text("round one\n")
    _git(tester, "add", "api.txt")
    _commit(tester, "round one")

    (tester / "api.txt").write_text("round two\n")
    _git(tester, "add", "api.txt")
    assert _git(tester, "diff", "--cached", "--name-status", "HEAD") == b"M\tapi.txt\n"
    return runs, tester, receipt


def _files(root):
    """Include links, launch records and leftover temporary files or directories.

    Removing temporary copies may change the scratch directory's timestamp.
    """
    files = {}
    for path in root.rglob("*"):
        info = path.lstat()
        content = None
        if stat.S_ISREG(info.st_mode):
            content = path.read_bytes()
        elif stat.S_ISLNK(info.st_mode):
            content = os.readlink(path)
        mtime = None if stat.S_ISDIR(info.st_mode) else info.st_mtime_ns
        files[path.relative_to(root)] = (content, info.st_ino, info.st_mode, mtime)
    return files


@contextmanager
def _unchanged(root):
    before = _files(root)
    yield
    assert _files(root) == before


def _commit_with_ignored_output(tester):
    _commit(tester, "round two")
    (tester / "build").mkdir()
    (tester / "build/output.txt").write_text("generated\n")
    _git(tester, "check-ignore", "-q", "build/output.txt")


def _assert_staged_guidance(message):
    message = message.casefold()
    assert STAGED_DIAGNOSTIC.search(message), message
    assert re.search(r"\bcommit(?:ted|ting)?\b", message), message
    assert re.search(r"\bunstag(?:e|ed|ing)\b", message), message


def test_replacement_refuses_staged_work_until_committed(tmp_path, staged_tester):
    """Accepting a staged edit, losing it on refusal or blocking the retry breaks #99."""
    runs, tester, receipt = staged_tester
    staged = _git(tester, "diff", "--cached", "HEAD")
    with _unchanged(tmp_path), pytest.raises(ValueError) as refusal:
        role_inputs.verify(runs, "task", "tester", tester, replacing=True)
    _assert_staged_guidance(str(refusal.value))
    assert _git(tester, "diff", "--cached", "HEAD") == staged

    _commit_with_ignored_output(tester)
    with _unchanged(tmp_path):
        assert role_inputs.verify(runs, "task", "tester", tester, replacing=True) == receipt


def test_unstaging_the_edit_is_sufficient_for_replacement(tmp_path, staged_tester):
    """The CLI's second remedy must work even with the edit still in the worktree."""
    runs, tester, receipt = staged_tester
    _git(tester, "restore", "--staged", "api.txt")
    assert _git(tester, "diff", "--cached", "HEAD") == b""
    assert _git(tester, "diff", "--name-status") == b"M\tapi.txt\n"
    with _unchanged(tmp_path):
        assert role_inputs.verify(runs, "task", "tester", tester, replacing=True) == receipt


def test_launch_and_ancestry_checks_take_precedence_over_staged_edits(tmp_path, staged_tester):
    """A premature index refusal would hide which prerequisite failed."""
    runs, tester, _ = staged_tester
    with _unchanged(tmp_path), pytest.raises(ValueError, match="before first launch"):
        role_inputs.verify(runs, "task", "tester", tester, replacing=False)

    launch = runs / "task/tmux-lanes/tester-launch.jsonl"
    saved = launch.rename(launch.with_suffix(".saved"))
    with _unchanged(tmp_path), pytest.raises(ValueError, match="no recorded launch"):
        role_inputs.verify(runs, "task", "tester", tester, replacing=True)
    saved.rename(launch)

    # Give HEAD the same tree with no parent, preserving the staged delta.
    root = _git(tester, *IDENTITY, "commit-tree", "HEAD^{tree}", "-m", "unrelated root")
    _git(tester, "update-ref", "HEAD", root.decode().strip())
    assert _git(tester, "diff", "--cached", "--name-status", "HEAD") == b"M\tapi.txt\n"
    with _unchanged(tmp_path), pytest.raises(ValueError, match="not descended"):
        role_inputs.verify(runs, "task", "tester", tester, replacing=True)


def test_replacement_compares_against_the_verified_head(tmp_path, staged_tester):
    """Honoring the clone's replacement object would make the staged edit disappear."""
    runs, tester, _ = staged_tester
    tree = _git(tester, "write-tree").decode().strip()
    alternate = _git(tester, *IDENTITY, "commit-tree", tree, "-p", "HEAD^", "-m", "alternate")
    _git(tester, "replace", "HEAD", alternate.decode().strip())
    assert _git(tester, "diff", "--cached", "HEAD") == b""
    assert _git(tester, "--no-replace-objects", "diff", "--cached", "--name-only") == b"api.txt\n"
    with _unchanged(tmp_path), pytest.raises(ValueError, match=STAGED_DIAGNOSTIC):
        role_inputs.verify(runs, "task", "tester", tester, replacing=True)


def test_replacement_does_not_run_the_clones_file_monitor(tmp_path, staged_tester):
    """A normal Git status runs this monitor. Host verification must leave it idle."""
    runs, tester, receipt = staged_tester
    _commit_with_ignored_output(tester)
    monitor = tmp_path / "monitor"
    monitor.write_text('#!/bin/sh\n: > "$0.ran"\n')
    monitor.chmod(0o700)
    _git(tester, "config", "core.fsmonitor", shlex.quote(str(monitor)))
    _git(tester, "status", "--porcelain")
    marker = tmp_path / "monitor.ran"
    assert marker.is_file()
    marker.unlink()
    with _unchanged(tmp_path):
        assert role_inputs.verify(runs, "task", "tester", tester, replacing=True) == receipt


def _verify_command(runs, tester):
    # The child's TMPDIR is here too, so a leaked copy fails on either exit path.
    with _unchanged(runs.parent):
        return _harness(
            runs, tester, "harness.role_inputs", "verify", "--role", "tester", "--replacing"
        )


def _cli_refusal(runs, tester):
    refused = _verify_command(runs, tester)
    assert refused.returncode == 70, (refused.stdout, refused.stderr)
    assert refused.stdout == ""
    assert "Traceback" not in refused.stderr
    return refused.stderr.casefold()


def _assert_cli_receipt(runs, tester, receipt):
    accepted = _verify_command(runs, tester)
    assert accepted.returncode == 0, accepted.stderr
    assert json.loads(accepted.stdout) == receipt


def _zero_checksum(tester, *options):
    # Ask Git to write its supported all-zero trailer, using this repository's hash width.
    _git(tester, "-c", "index.skipHash=true", "update-index", "--force-write-index", *options)
    size = len(bytes.fromhex(_git(tester, "rev-parse", "HEAD").decode()))
    assert (tester / ".git/index").read_bytes().endswith(bytes(size))
    return size


def _intent_to_add(tester):
    (tester / "pending.txt").write_text("work in progress\n")
    _git(tester, "add", "--intent-to-add", "pending.txt")


@pytest.mark.parametrize(
    "state", ["staged-only", "worktree-at-head", "zero-checksum", "with-intent-to-add"]
)
def test_replacement_cli_refuses_staged_edits(staged_tester, state):
    runs, tester, _ = staged_tester
    if state == "worktree-at-head":
        # A worktree comparison against HEAD alone would now miss the staged version.
        (tester / "api.txt").write_bytes(_git(tester, "show", "HEAD:api.txt"))
    if state == "zero-checksum":
        _zero_checksum(tester)
    if state == "with-intent-to-add":
        _intent_to_add(tester)
        assert _git(tester, "diff", "--cached", "--name-status", "HEAD") == b"M\tapi.txt\n"
    _assert_staged_guidance(_cli_refusal(runs, tester))


@pytest.mark.parametrize(
    ("option", "status"),
    [("--chmod=+x", b"M"), ("--force-remove", b"D")],
    ids=["mode-only", "deletion"],
)
def test_replacement_refuses_index_changes_without_editing_the_file(staged_tester, option, status):
    """A content-only comparison misses a changed mode or a path removed from the index."""
    runs, tester, _ = staged_tester
    _commit(tester, "round two")
    _git(tester, "update-index", option, "api.txt")
    assert (tester / "api.txt").read_bytes() == _git(tester, "show", "HEAD:api.txt")
    assert _git(tester, "diff", "--cached", "--name-status", "HEAD") == status + b"\tapi.txt\n"
    _assert_staged_guidance(_cli_refusal(runs, tester))


def test_staging_an_empty_file_changes_replacement_eligibility(staged_tester):
    """An intent and a real empty addition share a blob ID but only one changes the tree."""
    runs, tester, receipt = staged_tester
    _commit(tester, "round two")
    (tester / "pending.txt").touch()
    _git(tester, "add", "--intent-to-add", "pending.txt")
    assert _git(tester, "diff", "--cached", "HEAD") == b""
    _assert_cli_receipt(runs, tester, receipt)

    _git(tester, "add", "pending.txt")
    assert _git(tester, "diff", "--cached", "--name-status", "HEAD") == b"A\tpending.txt\n"
    _assert_staged_guidance(_cli_refusal(runs, tester))


@pytest.mark.parametrize("state", ["ordinary", "zero-checksum", "split"])
def test_replacement_cli_returns_the_receipt_despite_ignored_output(staged_tester, state):
    runs, tester, receipt = staged_tester
    _commit_with_ignored_output(tester)
    if state == "zero-checksum":
        _zero_checksum(tester)
    if state == "split":
        _split_index(tester)
    _assert_cli_receipt(runs, tester, receipt)


@pytest.fixture
def sparse_tester(staged_tester):
    # Root files remain visible. A whole directory must collapse to one sparse entry.
    _, tester, _ = staged_tester
    (tester / "outside").mkdir()
    (tester / "outside/hidden.txt").write_text("outside the cone\n")
    _git(tester, "add", "outside")
    _commit(tester, "round two with a subdirectory")
    _git(tester, "sparse-checkout", "set", "--cone", "--sparse-index")
    assert not (tester / "outside").exists()
    return staged_tester


def _backdate_tree(tester, tree):
    # Rewriting an existing tree can refresh its timestamp without changing any bytes.
    oid = tree.decode().strip()
    os.utime(tester / ".git/objects" / oid[:2] / oid[2:], (1, 1))


@pytest.mark.parametrize("existing", [False, True], ids=["new-tree", "existing-tree"])
def test_sparse_refusal_neither_creates_nor_refreshes_git_objects(sparse_tester, existing):
    """Round three, C1. Even a correct refusal must leave the object store untouched."""
    runs, tester, _ = sparse_tester
    (tester / "api.txt").write_text("round three\n")
    _git(tester, "add", "api.txt")
    if existing:
        tree = _git(tester, "write-tree")
        # Restaging invalidates Git's cached tree without removing the loose object.
        _git(tester, "restore", "--staged", "api.txt")
        _git(tester, "add", "api.txt")
        _backdate_tree(tester, tree)
    assert b"S outside/" in _git(tester, "ls-files", "--sparse", "-t").splitlines()
    assert _git(tester, "diff", "--cached", "--name-status", "HEAD") == b"M\tapi.txt\n"
    staged = _git(tester, "diff", "--cached", "HEAD")
    _assert_staged_guidance(_cli_refusal(runs, tester))
    assert _git(tester, "diff", "--cached", "HEAD") == staged


def test_sparse_replacement_preserves_the_committed_tree_timestamp(sparse_tester):
    """Unstaging makes replacement eligible even when Git must recompute the sparse tree."""
    runs, tester, receipt = sparse_tester
    (tester / "api.txt").write_text("unstaged\n")
    _git(tester, "add", "api.txt")
    _git(tester, "restore", "--staged", "api.txt")
    assert b"S outside/" in _git(tester, "ls-files", "--sparse", "-t").splitlines()
    assert _git(tester, "diff", "--cached", "HEAD") == b""
    _backdate_tree(tester, _git(tester, "rev-parse", "HEAD^{tree}"))
    _assert_cli_receipt(runs, tester, receipt)


def _split_index(tester):
    _git(tester, "update-index", "--split-index")
    shared = tester / os.fsdecode(_git(tester, "rev-parse", "--shared-index-path").strip())
    assert shared.is_file()
    # Make a timestamp refresh observable even on a coarse filesystem clock.
    os.utime(shared, (1, 1))
    return shared


def test_replacement_leaves_the_shared_index_untouched(tmp_path, staged_tester):
    """#99 requires a read-only refusal even when Git stores the index in two files."""
    runs, tester, _ = staged_tester
    _split_index(tester)
    with _unchanged(tmp_path), pytest.raises(ValueError, match=STAGED_DIAGNOSTIC):
        role_inputs.verify(runs, "task", "tester", tester, replacing=True)


@pytest.mark.parametrize("staged", [False, True], ids=["committed", "staged"])
def test_replacement_reads_a_split_index_in_a_lookup_only_git_directory(
    tmp_path, staged_tester, staged
):
    """Round three. Requiring directory enumeration loses a readable shared index."""
    runs, tester, receipt = staged_tester
    if not staged:
        _commit_with_ignored_output(tester)
    shared = _split_index(tester)
    git_dir = tester / ".git"
    original = stat.S_IMODE(git_dir.stat().st_mode)
    before = _files(tmp_path)
    try:
        git_dir.chmod(0o100)
        if os.access(git_dir, os.R_OK):
            pytest.skip("This account can bypass directory read permissions")
        with pytest.raises(PermissionError):
            os.listdir(git_dir)
        assert (git_dir / "index").read_bytes() and shared.read_bytes()
        if staged:
            with pytest.raises(ValueError, match=r"(?i)(?<![\w./-])staged\b"):
                role_inputs.verify(runs, "task", "tester", tester, replacing=True)
        else:
            assert role_inputs.verify(runs, "task", "tester", tester, replacing=True) == receipt
        assert stat.S_IMODE(git_dir.stat().st_mode) == 0o100
    finally:
        git_dir.chmod(original)
    assert _files(tmp_path) == before


def test_replacement_explains_how_to_recover_a_symlinked_index(tmp_path, staged_tester):
    """Round three. Following the link or reporting only ELOOP could cost staged work."""
    runs, tester, _ = staged_tester
    index = tester / ".git/index"
    target = index.rename(tmp_path / "alternate")
    index.symlink_to(target)
    with _unchanged(tmp_path), pytest.raises(ValueError, match=SYMLINK_DIAGNOSTIC):
        role_inputs.verify(runs, "task", "tester", tester, replacing=True)

    message = _cli_refusal(runs, tester)
    assert INDEX_DIAGNOSTIC.search(message), message
    assert SYMLINK_DIAGNOSTIC.search(message), message
    assert re.search(r"\bregular\b", message), message
    assert re.search(r"(?<![\w./-])staged\b", message), message
    safeguard = r"\b(?:preserv\w*|sav\w*|keep|protect|back[ -]?up|retain|copy|without losing)\b"
    assert re.search(safeguard, message), message


@pytest.fixture(params=["ordinary", "shared"])
def committed_index(request, tmp_path, staged_tester):
    """Establish a valid, unchanged replacement before damaging just one index file."""
    runs, tester, receipt = staged_tester
    _commit(tester, "round two")
    index = _split_index(tester) if request.param == "shared" else tester / ".git/index"
    with _unchanged(tmp_path):
        assert role_inputs.verify(runs, "task", "tester", tester, replacing=True) == receipt
    return index


def test_replacement_rejects_every_truncated_index(tmp_path, staged_tester, committed_index):
    """T13. Generate every proper prefix of Git's bytes, including the lost final byte."""
    runs, tester, receipt = staged_tester
    valid = committed_index.read_bytes()
    accepted = []
    for length in reversed(range(len(valid))):
        committed_index.write_bytes(valid[:length])
        before = _files(tmp_path)
        case = f"{committed_index.name} truncated to {length} of {len(valid)} bytes"
        try:
            role_inputs.verify(runs, "task", "tester", tester, replacing=True)
        except ValueError as error:
            assert INDEX_DIAGNOSTIC.search(str(error)), (case, str(error))
        else:
            accepted.append(length)
        assert _files(tmp_path) == before, case

    committed_index.write_bytes(valid)
    with _unchanged(tmp_path):
        assert role_inputs.verify(runs, "task", "tester", tester, replacing=True) == receipt
    if accepted:
        pytest.fail(
            f"Accepted {len(accepted)} truncated versions of {committed_index.name}, "
            f"including {accepted[0]} of {len(valid)} bytes"
        )


@pytest.mark.parametrize("damage", ["missing-last-byte", "invalid-checksum"])
def test_replacement_cli_refuses_damaged_indexes(staged_tester, committed_index, damage):
    """A plausible clean tree cannot vouch for the integrity of either index file."""
    runs, tester, _ = staged_tester
    data = bytearray(committed_index.read_bytes())
    if damage == "missing-last-byte":
        data.pop()
    else:
        # The first entry's stat data follows Git's 12-byte header. Changing it keeps
        # the tree and the shared index's name intact while invalidating the checksum.
        data[12] ^= 1
    committed_index.write_bytes(data)
    _assert_damaged_index_refused(runs, tester)


def _assert_damaged_index_refused(runs, tester):
    message = _cli_refusal(runs, tester)
    assert INDEX_DIAGNOSTIC.search(message), message
    with _unchanged(runs.parent), pytest.raises(ValueError, match=INDEX_DIAGNOSTIC):
        role_inputs.verify(runs, "task", "tester", tester, replacing=True)


@pytest.mark.parametrize(
    "option",
    [
        pytest.param("--index-version=2", id="entry-padding"),
        pytest.param("--index-version=4", id="path-terminator"),
        pytest.param("--untracked-cache", id="extension-payload"),
    ],
)
def test_zero_checksum_cannot_hide_a_short_entry_or_extension(staged_tester, option):
    """W9/A31/T13. A truncated index can still have a full hash width of trailing zeros."""
    runs, tester, receipt = staged_tester
    _commit(tester, "round two")
    # Rebuild from the two committed files so no cached tree follows the final entry.
    (tester / ".git/index").unlink()
    _git(tester, "add", ".gitignore", "api.txt")
    width = _zero_checksum(tester, option)
    if option == "--untracked-cache":
        assert b"UNTR" in (tester / ".git/index").read_bytes()
    _check_zero_checksum_truncation(runs, tester, receipt, width)


def test_zero_checksum_cannot_complete_a_short_sparse_extension_header(sparse_tester):
    """The last byte of the empty sparse-directory extension's length is also zero."""
    runs, tester, receipt = sparse_tester
    width = _zero_checksum(tester)
    assert (tester / ".git/index").read_bytes().endswith(b"sdir" + bytes(4 + width))
    _check_zero_checksum_truncation(runs, tester, receipt, width)


def _check_zero_checksum_truncation(runs, tester, receipt, width):
    assert _git(tester, "diff", "--cached", "HEAD") == b""
    _assert_cli_receipt(runs, tester, receipt)
    index = tester / ".git/index"
    truncated = index.read_bytes()[:-1]
    assert truncated.endswith(bytes(width))
    index.write_bytes(truncated)
    _assert_damaged_index_refused(runs, tester)


def test_replacement_does_not_mistake_intent_to_add_for_staged_work(tmp_path, staged_tester):
    """#99 concerns staged changes. An intent alone contributes nothing to the next commit."""
    runs, tester, receipt = staged_tester
    _commit(tester, "round two")
    _intent_to_add(tester)
    assert _git(tester, "diff", "--cached", "HEAD") == b""
    assert _git(tester, "write-tree") == _git(tester, "rev-parse", "HEAD^{tree}")
    with _unchanged(tmp_path):
        assert role_inputs.verify(runs, "task", "tester", tester, replacing=True) == receipt
