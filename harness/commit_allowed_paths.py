"""Commit exact regular files in a trusted, idle checkout after checking all changes."""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
from pathlib import Path


def git_env(*, status: bool = False) -> dict[str, str]:
    env = os.environ.copy()
    trace = env.get("GIT_TRACE", "").lower()
    if status and trace in {"1", "2", "true", "yes"}:
        # Reserve status stderr for diagnostics, including warnings on success.
        del env["GIT_TRACE"]
    elif trace == "yes":
        # Some Git versions only accept 1 or true for stderr tracing.
        env["GIT_TRACE"] = "1"
    return env


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "--literal-pathspecs", *args], env=git_env())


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
                ignored = subprocess.run(
                    ["git", "check-ignore", "-q", "--", "./" + name], env=git_env()
                )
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
                refused.append(name)
    return nonregular, refused


def checked_status() -> bytes:
    # Splitting renames into deletion + addition catches even an allowlisted move.
    result = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--no-renames", "-uall",
         "--ignore-submodules=none"],
        capture_output=True,
        env=git_env(status=True),
    )
    if result.returncode or result.stderr:
        raise ValueError("cannot verify status " + os.fsdecode(result.stderr).rstrip())
    return result.stdout


def parse_status(status: bytes) -> dict[str, bytes]:
    records = {}
    for record in status.split(b"\0"):
        if not record:
            continue
        if len(record) < 4 or record[2:3] != b" ":
            raise ValueError("cannot verify malformed Git status")
        records[os.fsdecode(record[3:])] = record[:2]
    return records


def inspect_paths(records: dict[str, bytes]) -> dict[str, tuple[bytes, bool]]:
    return {name: (code, regular_mode(name) is not None) for name, code in records.items()}


def authorize(
    allowed: set[str], records: dict[str, tuple[bytes, bool]],
    index: tuple[set[str], list[str]],
) -> list[str]:
    """Only additions and edits to listed regular files may proceed."""
    nonregular, hidden = index
    eligible = allowed - nonregular
    accepted_codes = {b"??", b" M", b"M ", b"MM", b"A ", b"AM", b" A"}
    refused = hidden + [
        name for name, (code, regular) in records.items()
        if name not in eligible or not regular or code not in accepted_codes
    ]
    if refused:
        raise ValueError("refused paths " + ", ".join(map(repr, refused)))
    if not records:
        raise ValueError("nothing to commit")
    return list(records)


def changes(allowed: set[str]) -> list[str]:
    check_tree()
    return authorize(allowed, inspect_paths(parse_status(checked_status())), check_index())


def parse_args(argv: list[str]) -> tuple[str, set[str]]:
    parser = argparse.ArgumentParser(
        description=__doc__, usage="%(prog)s -m MESSAGE -- PATH [PATH ...]", allow_abbrev=False
    )
    parser.add_argument("-m", "--message", required=True)
    # Parse options alone so a name before the separator is always an error.
    separator = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:separator])
    paths = argv[separator + 1:]
    if not paths:
        parser.error("expected -- followed by at least one path")
    return args.message, set(paths)


def main() -> int:
    message, allowed = parse_args(sys.argv[1:])
    try:
        if git("rev-parse", "--show-prefix") != b"\n":
            raise ValueError("run at the repository root")
        names = changes(allowed)
        git("add", "--", *names)
        # Recheck after staging, including staged edits reverted in the worktree.
        names = changes(allowed)
        subprocess.run(
            ["git", "--literal-pathspecs", "commit", "--only", "-m", message, "--", *names],
            env=git_env(),
            check=True,
        )
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
