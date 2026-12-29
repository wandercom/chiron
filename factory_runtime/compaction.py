"""Reclaim only validation workspaces declared disposable before execution."""
from __future__ import annotations

import ctypes
import errno
import filecmp
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

from factory_runtime.host_git import HostGitError, materialize_commit
from factory_runtime.storage import _active, _json_record, _name, _xattrs, run_storage_lock

#: Never removed, whoever wrote them.
_PROTECTED = frozenset({".git", ".kindex", "preserved-kindex"})
#: Targets commit these, so only what the validated commit does not hold is protected.
_COMMITTABLE = frozenset({".kin", ".factory"})
#: Labels the operating system puts on a file for where or by what it was written.
_SYSTEM_XATTRS = frozenset({"com.apple.provenance", "security.selinux"})


def _directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or os.path.ismount(path):
        raise ValueError("workspace is not an ordinary directory")
    return info


def _check_mounts(root: Path) -> None:
    if sys.platform == "linux":
        # A same-device bind mount is not detected by os.path.ismount.
        def decode(field: str) -> str:
            return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), field)

        with Path("/proc/self/mountinfo").open(encoding="utf-8", errors="surrogateescape") as rows:
            for row in rows:
                mount = Path(decode(row.split(" ")[4]))
                if mount.is_relative_to(root):
                    raise ValueError("workspace contains a mount")


def _measure(root: Path, device: int, committable: list[Path]) -> int:
    """Reject mounts and protected state; links are unlinked, not read.

    Each outermost ``.kin`` or ``.factory`` is added to ``committable`` for the caller to judge.
    """
    total = 0
    with os.scandir(root) as children:
        for entry in children:
            info = entry.stat(follow_symlinks=False)
            path = Path(entry.path)
            if entry.name in _PROTECTED:
                raise ValueError(f"workspace contains protected state: {path}")
            if info.st_dev != device:
                raise ValueError(f"workspace crosses a filesystem: {path}")
            inside = committable
            if entry.name in _COMMITTABLE:
                committable.append(path)
                inside = []  # judged whole, with everything beneath it
            if stat.S_ISDIR(info.st_mode):
                if os.path.ismount(path):
                    raise ValueError(f"workspace contains a mount: {path}")
                total += _measure(path, device, inside)
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
            elif not stat.S_ISLNK(info.st_mode):
                raise ValueError(f"workspace contains a special file: {path}")
    return total


def _has_own_acl(path: Path) -> bool:
    """Whether someone gave ``path`` a macOS ACL entry, rather than its folder passing one down.

    Linux keeps its ACLs in extended attributes, which are compared as such.
    """
    if sys.platform != "darwin":
        return False
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    library.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
    library.acl_get_link_np.restype = ctypes.c_void_p
    library.acl_to_text.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    library.acl_to_text.restype = ctypes.c_void_p
    library.acl_free.argtypes = [ctypes.c_void_p]
    extended = 0x100  # ACL_TYPE_EXTENDED, the only type macOS supports
    acl = library.acl_get_link_np(os.fsencode(path), extended)
    if not acl:
        code = ctypes.get_errno()
        if code in {errno.ENOENT, errno.ENOTSUP, errno.EOPNOTSUPP}:
            return False  # the path was just read, so this means it has no ACL
        raise OSError(code, os.strerror(code), str(path))
    try:
        text = library.acl_to_text(acl, None)
        if not text:
            raise ValueError(f"cannot read the ACL of {path}")
        try:
            _, *entries = ctypes.string_at(text).decode(errors="replace").splitlines()
        finally:
            library.acl_free(text)
    finally:
        library.acl_free(acl)
    # An entry reads kind:uuid:name:id:allow[,inherited...]:permissions.
    return any("inherited" not in entry.split(":")[-2].split(",") for entry in entries)


def _uncommitted(path: Path, committed: Path) -> Path | None:
    """The first path that is not what the commit holds there, or None.

    A path the commit has and the workspace lacks is not reported: nothing would be lost, and
    an interrupted removal leaves exactly that. File modes, extended attributes and ACLs count.
    """
    if not os.path.lexists(committed):
        return path
    here, there = path.lstat(), committed.lstat()
    if stat.S_IFMT(here.st_mode) != stat.S_IFMT(there.st_mode):
        return path
    # Git records no extended attributes, so only those a fresh copy also gets can be lost.
    reproduced = _xattrs(committed)
    if any(reproduced.get(name) != value for name, value in _xattrs(path).items()
           if name not in _SYSTEM_XATTRS) or _has_own_acl(path):
        return path
    if stat.S_ISLNK(here.st_mode):
        return None if os.readlink(path) == os.readlink(committed) else path
    if stat.S_ISDIR(here.st_mode):
        found = (_uncommitted(child, committed / child.name) for child in sorted(path.iterdir()))
        return next((child for child in found if child is not None), None)
    # Both were written with an exact mode, so any difference was made afterwards.
    same = here.st_mode == there.st_mode and filecmp.cmp(path, committed, shallow=False)
    return None if same else path


def _require_committed(workspace: Path, paths: list[Path], result: dict[str, Any]) -> None:
    """Refuse unless Git can still reproduce everything at ``paths`` from the validated commit.

    The commit is written out again as validation wrote it, LFS content included, and compared.
    """
    candidate, lfs = result.get("candidate"), result.get("lfs")
    repository = result.get("repository")
    commit = candidate.get("commit") if isinstance(candidate, dict) else None
    objects = lfs.get("objects") if isinstance(lfs, dict) else None
    if not isinstance(commit, str) or not isinstance(repository, str):
        raise ValueError(f"no validated commit is recorded to compare {paths[0]} with")
    with tempfile.TemporaryDirectory(prefix="factory-compact-") as scratch:
        committed = Path(scratch) / "commit"
        try:
            materialize_commit(
                repository, commit, committed,
                admit_symlinks=True, max_files=1000000, max_total_bytes=16 * 1024**3,
                lfs_objects=objects, max_lfs_bytes=16 * 1024**3,
                select=lambda path: not _COMMITTABLE.isdisjoint(path.parts),
            )
        except HostGitError as exc:
            raise ValueError(f"cannot compare {paths[0]} with the validated commit: {exc}") from exc
        for path in paths:
            changed = _uncommitted(path, committed / path.relative_to(workspace))
            if changed is not None:
                raise ValueError(
                    f"workspace contains state the validated commit does not hold: {changed}")


def _validation(root: Path, result_dir: Path, *, apply: bool) -> dict[str, Any]:
    item: dict[str, Any] = {"validation": result_dir.name, "bytes": 0}
    try:
        _directory(result_dir)
        result = _json_record(result_dir / "result.json")
        ownership = result.get("disposable_candidate")
        if (result.get("run") != root.name or not result.get("finished_at")
                or not isinstance(ownership, dict) or ownership.get("schema") != 1):
            raise ValueError("no completed, explicitly disposable validation receipt")
        if not stat.S_ISREG((result_dir / "output.log").lstat().st_mode):
            raise ValueError("validation output evidence is not a regular file")
        candidate, staged = result_dir / "candidate", result_dir / ".candidate-compacting"
        expected = (ownership.get("device"), ownership.get("inode"))
        if str(candidate) != result.get("candidate_path"):
            raise ValueError("external or mismatched validation workspace")
        paths = [path for path in (candidate, staged) if os.path.lexists(path)]
        if not paths:
            return {**item, "status": "already_absent"}
        if len(paths) != 1:
            raise ValueError("candidate and interrupted compaction both exist")
        selected, = paths
        info = _directory(selected)
        if (info.st_dev, info.st_ino) != expected or info.st_dev != result_dir.stat().st_dev:
            raise ValueError("workspace identity changed")
        _check_mounts(selected)
        committable: list[Path] = []
        item["bytes"] = _measure(selected, info.st_dev, committable)
        if committable:
            _require_committed(selected, committable, result)
        if not apply:
            return {**item, "status": "eligible"}
        if not shutil.rmtree.avoids_symlink_attacks:
            raise ValueError("safe directory removal is unavailable")
        # Retain the same identity across interruption. A later invocation will only
        # resume an interrupted removal of this inode, never a replacement candidate.
        if selected == candidate:
            candidate.rename(staged)
        info = _directory(staged)
        if (info.st_dev, info.st_ino) != expected:
            raise ValueError("staged workspace identity changed")
        _check_mounts(staged)
        shutil.rmtree(staged)
        return {**item, "status": "removed"}
    except (ValueError, OSError) as exc:
        return {**item, "status": "retained", "reason": str(exc)}


def compact_run(runs: Path, run: str, *, completed: bool, apply: bool) -> dict[str, Any]:
    """Never infer disposability from old path names.

    The repository a validation names may be an agent's: it is read only through host Git.
    """
    root = runs.expanduser().resolve(strict=True) / _name(run)
    _directory(root)
    if not completed:
        raise ValueError("--completed is required: confirm all run work is finished and stopped")
    with run_storage_lock(root):
        _active(root)
        terminal = root / "lifecycle-terminal.json"
        if os.path.lexists(terminal) and _json_record(terminal).get("teardown") != "stopped":
            raise ValueError("run teardown is not yet verified")
        validation = root / "validation"
        rows = []
        if os.path.lexists(validation):
            _directory(validation)
            for trial in sorted(validation.iterdir()):
                if re.fullmatch(r"[a-f0-9]{32}", trial.name):
                    rows.append(_validation(root, trial, apply=apply))
        return {
            "run": run,
            "applied": apply,
            "validation_workspaces": rows,
            "apparent_bytes": sum(row["bytes"] for row in rows
                                  if row["status"] in {"eligible", "removed"}),
        }
