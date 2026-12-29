"""Commit exact regular files in a trusted, idle checkout after checking all changes."""

import argparse
import os
import stat
import subprocess
import sys
from pathlib import Path


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "--literal-pathspecs", *args])


def regular(name: str) -> bool:
    path = Path(name)
    return all(not parent.is_symlink() for parent in path.parents) and stat.S_ISREG(
        path.lstat().st_mode
    )


def changes(allowed: set[str]) -> list[str]:
    # Splitting renames into deletion + addition catches even an allowlisted move.
    status = git("status", "--porcelain=v1", "-z", "--no-renames", "-uall",
                 "--ignore-submodules=none")
    names = []
    refused = []
    # Status can omit deletions of assume-unchanged (lowercase) or
    # skip-worktree (S) entries. Check those paths without changing the index.
    for entry in git("ls-files", "-v", "-z").split(b"\0"):
        if entry[:1].islower() or entry.startswith(b"S "):
            name = os.fsdecode(entry[2:])
            try:
                os.lstat(name)
            except (FileNotFoundError, NotADirectoryError):
                refused.append(repr(name))
    for record in status.split(b"\0"):
        if not record:
            continue
        code, name = record[:2], os.fsdecode(record[3:])
        if (name not in allowed or code not in {b"??", b" M", b"M ", b"MM", b"A ", b"AM", b" A"}
                or not regular(name)):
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
