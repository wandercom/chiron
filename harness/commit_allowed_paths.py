"""Commit exact regular files in a trusted, idle checkout after checking all changes."""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Iterable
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


def is_git_metadata(entry: os.DirEntry[str]) -> bool:
    """Only let Git inspect directories and regular gitfiles, never pipes or links."""
    if not (entry.is_dir(follow_symlinks=False) or entry.is_file(follow_symlinks=False)):
        return False
    result = subprocess.run(
        ["git", "rev-parse", "--resolve-git-dir", entry.path],
        capture_output=True,
        env=git_env(),
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def scan_worktree(root: Path) -> tuple[set[str], list[str]]:
    names: set[str] = set()
    special: list[str] = []
    # Match the names Git can hide from status in this checkout.
    setting = git("config", "--bool", "--default", "false", "--get", "core.ignorecase")
    ignore_case = setting.strip() == b"true"
    # Git silently omits FIFOs, sockets and devices. Never open these files.
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                path = str(Path(entry.path))
                names.add(path)
                name = entry.name.lower() if ignore_case else entry.name
                if name == ".git":
                    if is_git_metadata(entry):
                        continue
                    # Status also hides ordinary files and directories with this name.
                    special.append(path)
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif not entry.is_symlink() and not entry.is_file(follow_symlinks=False):
                    special.append(path)
    return names, special


def ignore_status(name: str) -> tuple[str, int]:
    result = subprocess.run(["git", "check-ignore", "-q", "--", "./" + name], env=git_env())
    return name, result.returncode


def require_ignored(results: Iterable[tuple[str, int]]) -> None:
    for name, returncode in results:
        if returncode != 0:
            raise ValueError(f"refused path {name!r}")


def git_records(data: bytes, source: str) -> list[bytes]:
    records = data.split(b"\0")
    if records.pop():
        raise ValueError(f"cannot verify truncated Git {source}")
    return records


def missing_after_precomposition(missing: set[str], disk: set[str]) -> set[str]:
    # Git can compose accents while the filesystem lists decomposed names.
    composed = {unicodedata.normalize("NFC", name) for name in disk}
    return {name for name in missing if unicodedata.normalize("NFC", name) not in composed}


def observe_spellings(
    missing: set[str], disk: set[str],
) -> tuple[dict[str, os.stat_result], dict[str, os.stat_result]]:
    originals = {}
    for name in missing:
        try:
            originals[name] = os.lstat(name)
        except (FileNotFoundError, NotADirectoryError):
            # On a case-sensitive volume the old name really is gone.
            continue
    # Ask Git for non-ignored additions with their literal disk spellings.
    listing = git(
        "-c", "core.ignorecase=false", "-c", "core.precomposeunicode=false",
        "ls-files", "--others", "--exclude-standard", "-z",
    )
    names = {os.fsdecode(raw) for raw in git_records(listing, "untracked files")}
    return originals, {path: os.lstat(path) for path in names & disk}


def refuse_case_moves(
    deleted: set[str],
    originals: dict[str, os.stat_result],
    additions: dict[str, os.stat_result],
    precompose: bool,
) -> None:
    """Only disk identity establishes an alias. A deletion can also hide an addition."""
    refused = set(originals)
    # Matching spelling narrows the diagnostic only. Never infer identity from case.
    for name in originals.keys() | deleted:
        spelling = unicodedata.normalize("NFC", name) if precompose else name
        pattern = re.compile(re.escape(spelling), re.IGNORECASE)
        for path, entry in additions.items():
            candidate = unicodedata.normalize("NFC", path) if precompose else path
            if not pattern.fullmatch(candidate):
                continue
            if name in originals and not os.path.samestat(entry, originals[name]):
                continue
            refused.update((name, path))
    if refused:
        raise ValueError("refused paths " + ", ".join(map(repr, sorted(refused))))


def check_spellings(index: set[str], disk: set[str], deleted: set[str]) -> None:
    missing = index - disk
    if not missing:
        return
    setting = git("config", "--bool", "--default", "false", "--get", "core.precomposeunicode")
    precompose = setting.strip() == b"true"
    if precompose:
        missing = missing_after_precomposition(missing, disk)
    if missing:
        refuse_case_moves(missing & deleted, *observe_spellings(missing, disk), precompose)


def parse_index(data: bytes) -> tuple[set[str], set[str], list[tuple[str, bytes, bytes]]]:
    # With core.symlinks=false, a Git symlink looks regular on disk.
    tracked = set()
    nonregular = set()
    hidden = []
    for entry in git_records(data, "index"):
        metadata, raw_name = entry.split(b"\t", 1)
        flag, mode, blob, _ = metadata.split()
        name = os.fsdecode(raw_name)
        tracked.add(name)
        if mode not in {b"100644", b"100755"}:
            nonregular.add(name)
        # Status can hide changes to assume-unchanged and skip-worktree files.
        if flag.islower() or flag == b"S":
            hidden.append((name, mode, blob))
    return tracked, nonregular, hidden


def worktree_entry(name: str) -> tuple[bytes, bytes] | None:
    mode = regular_mode(name)
    if mode is None:
        return None
    return mode, git("hash-object", "--", name).strip()


def compare_index(
    nonregular: set[str],
    hidden: list[tuple[str, bytes, bytes]],
    observed: dict[str, tuple[bytes, bytes] | None],
) -> tuple[set[str], list[str]]:
    refused = [name for name, mode, blob in hidden if observed[name] != (mode, blob)]
    return nonregular, refused


def read_hidden_files(
    hidden: list[tuple[str, bytes, bytes]],
) -> dict[str, tuple[bytes, bytes] | None]:
    return {name: worktree_entry(name) for name, _, _ in hidden}


def inspect_index(
    disk: set[str], deleted: set[str], tracked: set[str],
    nonregular: set[str], hidden: list[tuple[str, bytes, bytes]],
) -> tuple[set[str], list[str]]:
    check_spellings(tracked, disk, deleted)
    return compare_index(nonregular, hidden, read_hidden_files(hidden))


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
    for record in git_records(status, "status"):
        if len(record) < 4 or record[2:3] != b" ":
            raise ValueError("cannot verify malformed Git status")
        name = os.fsdecode(record[3:])
        # A staged deletion and an untracked replacement share a name.
        if name in records:
            raise ValueError(f"refused path {name!r}: multiple Git status records")
        records[name] = record[:2]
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
    disk, special = scan_worktree(Path("."))
    require_ignored(map(ignore_status, special))
    status = parse_status(checked_status())
    deleted = {name for name, code in status.items() if b"D" in code}
    index = parse_index(git("ls-files", "-v", "--stage", "-z"))
    return authorize(allowed, inspect_paths(status), inspect_index(disk, deleted, *index))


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


def require_root(prefix: bytes) -> None:
    if prefix != b"\n":
        raise ValueError("run at the repository root")


def commit_files(message: str, names: list[str]) -> None:
    subprocess.run(
        ["git", "--literal-pathspecs", "commit", "--only", "-m", message, "--", *names],
        env=git_env(),
        check=True,
    )


def commit_allowed_paths(message: str, allowed: set[str]) -> None:
    require_root(git("rev-parse", "--show-prefix"))
    git("add", "--", *changes(allowed))
    # Recheck after staging, including staged edits reverted in the worktree.
    commit_files(message, changes(allowed))


def main() -> int:
    try:
        commit_allowed_paths(*parse_args(sys.argv[1:]))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
