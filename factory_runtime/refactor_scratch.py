"""Only a fresh private directory can receive the measured one-file substitution."""

import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from factory_core.advisory import Source
from factory_core.refactor_policy import Refusal
from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.host_git import HostGitError, materialize_commit
from factory_runtime.refactor_objects import MAX_BYTES, MAX_FILES, address, read_head, tree_address
from factory_runtime.refactor_plan import Candidate, result_bytes
from factory_runtime.state_admission import read_stable_regular_bytes


@contextmanager
def scratch(repo: Path) -> Iterator[Path]:
    # Never let ambient TMPDIR (or a CLI argument) point into the checkout.
    parent = Path("/tmp").resolve(strict=True)
    if parent.is_relative_to(repo):
        raise Refusal("isolation-unavailable")
    owned = tempfile.TemporaryDirectory(prefix="factory-refactor-", dir=parent, delete=False)
    root = Path(owned.name)
    initial = root.lstat()
    try:
        if (
            not stat.S_ISDIR(initial.st_mode)
            or initial.st_uid != os.geteuid()
            or stat.S_IMODE(initial.st_mode) != 0o700
        ):
            raise Refusal("isolation-unavailable")
        yield root
    finally:
        # If the name has been replaced, leave it alone. Never redirect cleanup.
        try:
            if not os.path.samestat(initial, root.lstat()):
                raise Refusal("cleanup-failed")
            owned.cleanup()
        except OSError as exc:
            raise Refusal("cleanup-failed") from exc


def materialize(root: Path, candidate: Candidate) -> None:
    try:
        actual = materialize_commit(
            candidate.repo,
            candidate.plan["head"],
            root / "source",
            admit_symlinks=False,
            max_files=MAX_FILES,
            max_total_bytes=MAX_BYTES,
        )
    except HostGitError as exc:
        raise Refusal("source-mismatch") from exc
    if (
        actual.tree != candidate.head.tree
        or actual.lfs_pointers_left
        or actual.lfs_hydrated
        or actual.file_count != len(candidate.head.objects)
    ):
        raise Refusal("source-mismatch")
    measure(root, candidate.head)


def measure(root: Path, expected: ObjectSnapshot) -> ObjectSnapshot:
    """Check occupancy, modes, every byte and the whole re-derived Git tree, including aliases."""
    source = root / "source"
    if not stat.S_ISDIR(source.lstat().st_mode):
        raise Refusal("patch-out-of-scope")
    directories = {p for path in expected.objects for p in (source / path).parents}
    objects = {}
    contents = {}
    modes = {}

    def unreadable(error: OSError) -> None:
        raise Refusal("patch-out-of-scope") from error

    for current, dirs, files in os.walk(source, followlinks=False, onerror=unreadable):
        for name in dirs:
            directory = Path(current) / name
            if directory not in directories or not stat.S_ISDIR(directory.lstat().st_mode):
                raise Refusal("patch-out-of-scope")
        for name in files:
            path = Path(current) / name
            relative = str(path.relative_to(source))
            st = path.lstat()
            if (
                relative not in expected.objects
                or not stat.S_ISREG(st.st_mode)
                or st.st_nlink != 1
                or st.st_uid != os.geteuid()
                or oct(st.st_mode)[2:] != expected.modes[relative]
            ):
                raise Refusal("patch-out-of-scope")
            original = expected.contents[expected.objects[relative]]
            data = read_stable_regular_bytes(path, label="scratch source", max_bytes=len(original))
            if data != original:
                raise Refusal("source-mismatch")
            oid = address(expected.tree, data)
            objects[relative] = oid
            modes[relative] = expected.modes[relative]
            contents[oid] = data
    tree = tree_address(expected.tree, modes, objects)
    if objects != expected.objects or tree != expected.tree:
        raise Refusal("patch-out-of-scope")
    return ObjectSnapshot(expected.commit, tree, modes, objects, contents)


def apply_edit(root: Path, candidate: Candidate) -> dict[str, Any]:
    """Replace one occupied entry, never follow a symlink or write through a hard link."""
    patch = candidate.patch
    path = patch["path"]
    target = root / "source" / path
    staged = root / "replacement"
    promised = candidate.result.contents[candidate.result.objects[path]]
    measure(root, candidate.head)
    with ExitStack() as stack:
        # Anchor the rename at open directories. A replaced path component must
        # never redirect the edit into an existing checkout.
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = directory = os.open(root, flags)
        stack.callback(os.close, directory)
        for part in target.parent.relative_to(root).parts:
            parent = os.open(part, flags, dir_fd=parent)
            stack.callback(os.close, parent)
        before = os.stat(target.name, dir_fd=parent, follow_symlinks=False)
        mode = int(candidate.head.modes[path], 8)
        if before.st_nlink != 1 or before.st_mode != mode:
            raise Refusal("source-mismatch")
        fd = os.open(staged.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as handle:
            handle.write(promised)
            handle.flush()
            os.fchmod(handle.fileno(), mode & 0o777)
            ready = os.fstat(handle.fileno())
        head = read_head(candidate.repo, candidate.plan)
        data = read_stable_regular_bytes(target, label="selected source", max_bytes=131072)
        source = Source(path, address(candidate.head.tree, data), data)
        if (
            result_bytes(source, patch, candidate.replacement) != promised
            or not os.path.samestat(before, target.lstat())
            or not os.path.samestat(ready, staged.lstat())
            or read_stable_regular_bytes(staged, label="replacement", max_bytes=len(promised))
            != promised
        ):
            raise Refusal("source-mismatch")
        os.replace(staged.name, target.name, src_dir_fd=directory, dst_dir_fd=parent)
    measure(root, candidate.result)
    return head
