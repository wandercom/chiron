"""Commit exact regular files in a trusted, idle checkout after checking all changes."""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
from pathlib import Path


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "--literal-pathspecs", *args])


def regular_mode(name: str) -> bytes | None:
    path = Path(name)
    try:
        if any(parent.is_symlink() for parent in path.parents):
            return None
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(mode):
        return None
    return b"100755" if mode & stat.S_IXUSR else b"100644"


def check_tree(root: Path = Path(".")) -> None:
    # Git silently omits FIFOs, sockets and devices. Never open these files.
    with os.scandir(root) as entries:
        for entry in entries:
            if entry.name == ".git":
                continue
            if entry.is_dir(follow_symlinks=False):
                check_tree(Path(entry.path))
            elif not entry.is_symlink() and not entry.is_file(follow_symlinks=False):
                name = str(Path(entry.path))
                ignored = subprocess.run(["git", "check-ignore", "-q", "--", "./" + name])
                if ignored.returncode != 0:
                    raise ValueError(f"refused path {name!r}")


def check_index() -> tuple[set[str], list[str]]:
    """Return nonregular paths and flag-hidden mismatches for a single refusal report."""
    # With core.symlinks=false, a Git symlink looks regular on disk.
    nonregular = set()
    refused = []
    for entry in git("ls-files", "-v", "--stage", "-z").split(b"\0"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        flag, mode, blob, _ = metadata.split()
        name = os.fsdecode(raw_name)
        if mode not in {b"100644", b"100755"}:
            nonregular.add(name)
        # Status can hide changes to assume-unchanged and skip-worktree files.
        if flag.islower() or flag == b"S":
            if regular_mode(name) != mode or git("hash-object", "--", name).strip() != blob:
                refused.append(repr(name))
    return nonregular, refused


def checked_status() -> bytes:
    # Keep stderr reserved for diagnostics without guessing which lines are warnings.
    env = os.environ.copy()
    if env.get("GIT_TRACE", "").lower() in {"1", "2", "true", "yes"}:
        del env["GIT_TRACE"]
    # Splitting renames into deletion + addition catches even an allowlisted move.
    result = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--no-renames", "-uall",
         "--ignore-submodules=none"],
        capture_output=True,
        env=env,
    )
    if result.returncode or result.stderr:
        raise ValueError("cannot verify status " + os.fsdecode(result.stderr).rstrip())
    return result.stdout


def changes(allowed: set[str]) -> list[str]:
    check_tree()
    status = checked_status()
    names = []
    nonregular, refused = check_index()
    for record in status.split(b"\0"):
        if not record:
            continue
        code, name = record[:2], os.fsdecode(record[3:])
        if (name not in allowed or code not in {b"??", b" M", b"M ", b"MM", b"A ", b"AM", b" A"}
                or name in nonregular or regular_mode(name) is None):
            refused.append(repr(name))
        else:
            names.append(name)
    if refused:
        raise ValueError("refused paths " + ", ".join(refused))
    if not names:
        raise ValueError("nothing to commit")
    return names


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-m", "--message", required=True)
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    try:
        if git("rev-parse", "--show-prefix") != b"\n":
            raise ValueError("run at the repository root")
        allowed = set(args.paths)
        names = changes(allowed)
        git("add", "--", *names)
        # Recheck after staging, including staged edits reverted in the worktree.
        names = changes(allowed)
        subprocess.run(
            ["git", "--literal-pathspecs", "commit", "--only", "-m", args.message, "--", *names],
            check=True,
        )
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
