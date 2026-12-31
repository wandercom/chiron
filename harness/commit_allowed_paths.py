"""Commit exact regular files in a trusted, idle checkout after checking all changes."""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Collection
from pathlib import Path

Status = dict[str, list[bytes]]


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


def git_bool(key: str) -> bool:
    return git("config", "--bool", "--default", "false", "--get", key).strip() == b"true"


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
    ignore_case = git_bool("core.ignorecase")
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


def ignored_paths(names: Collection[str], *, no_index: bool = False) -> set[str]:
    """Ask Git about literal disk names without changing the checkout's ignore rules."""
    if not names:
        return set()
    command = ["git", "check-ignore", "-z", "--stdin"]
    if no_index:
        command.append("--no-index")
    # check-ignore rejects --literal-pathspecs. Prefix names to protect a leading colon.
    result = subprocess.run(
        command,
        input=b"".join(os.fsencode("./" + name) + b"\0" for name in names),
        stdout=subprocess.PIPE,
        env=git_env(),
    )
    if result.returncode == 1:  # No paths matched.
        return set()
    result.check_returncode()
    return {
        os.fsdecode(raw).removeprefix("./") for raw in git_records(result.stdout, "ignored paths")
    }


def refusal_message(names: set[str]) -> str:
    label = "refused path " if len(names) == 1 else "refused paths "
    return label + ", ".join(map(repr, sorted(names)))


def require_ignored(names: list[str], ignored: set[str]) -> None:
    if refused := set(names) - ignored:
        raise ValueError(refusal_message(refused))


def git_records(data: bytes, source: str) -> list[bytes]:
    records = data.split(b"\0")
    if records.pop():
        raise ValueError(f"cannot verify truncated Git {source}")
    return records


def case_variants(
    index: set[str],
    disk: set[str],
    precompose: bool,
) -> dict[str, set[str]]:
    """Pair missing index names with possible disk spellings, preserving both for errors."""
    if index <= disk:
        return {}

    def spelling(name: str) -> str:
        # Git can compose accents while the filesystem lists decomposed names.
        return unicodedata.normalize("NFC", name) if precompose else name

    def folded(value: str) -> str:
        # Case folding can decompose accents again, as in Greek ΐ.
        return spelling(value.casefold())

    indexed = {name: spelling(name) for name in index}
    listed = {path: spelling(path) for path in disk}
    # A path with its own index entry cannot be another entry's replacement.
    exact = set(indexed.values()) & set(listed.values())
    # Regex ignore-case also equates i and dotless ı, which can be distinct hard links.
    available: dict[str, set[str]] = {}
    for path, value in listed.items():
        if value not in exact:
            available.setdefault(folded(value), set()).add(path)
    return {
        name: available.get(folded(value), set())
        for name, value in indexed.items()
        if value not in exact
    }


def observe_spellings(variants: dict[str, set[str]]) -> dict[str, os.stat_result]:
    entries: dict[str, os.stat_result] = {}
    for name, paths in variants.items():
        entries.update((path, os.lstat(path)) for path in paths)
        try:
            entries[name] = os.lstat(name)
        except (FileNotFoundError, NotADirectoryError):
            # On a case-sensitive volume the old name really is gone.
            continue
    return entries


def deleted_spellings(
    status: Status,
    variants: dict[str, set[str]],
    entries: dict[str, os.stat_result],
) -> dict[str, set[str]]:
    """Only a missing file with a Git deletion can have a hidden addition."""
    return {
        name: {path for path in paths if not stat.S_ISDIR(entries[path].st_mode)}
        for name, paths in variants.items()
        if paths and name not in entries and any(b"D" in code for code in status.get(name, ()))
    }


def case_move_paths(
    variants: dict[str, set[str]],
    entries: dict[str, os.stat_result],
    deleted: dict[str, set[str]],
    ignored: set[str],
) -> set[str]:
    """Ignore rules can hide a tracked alias, so use disk identity whenever it is available."""
    refused = set()
    for name, paths in variants.items():
        if name in entries:
            refused.add(name)
            refused.update(path for path in paths if os.path.samestat(entries[name], entries[path]))
    for name, paths in deleted.items():
        if matches := paths - ignored:
            refused.add(name)
            refused.update(matches)
    return refused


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


def hidden_changes(
    hidden: list[tuple[str, bytes, bytes]],
    observed: dict[str, tuple[bytes, bytes] | None],
) -> set[str]:
    return {name for name, mode, blob in hidden if observed[name] != (mode, blob)}


def read_hidden_files(
    hidden: list[tuple[str, bytes, bytes]],
) -> dict[str, tuple[bytes, bytes] | None]:
    return {name: worktree_entry(name) for name, _, _ in hidden}


def inspect_case_moves(
    disk: set[str],
    status: Status,
    tracked: set[str],
    precompose: bool,
) -> set[str]:
    variants = case_variants(tracked, disk, precompose)
    entries = observe_spellings(variants)
    deleted = deleted_spellings(status, variants, entries)
    # A case-insensitive index can hide a different disk entry from ls-files --others.
    ignored = ignored_paths(set().union(*deleted.values()), no_index=True)
    return case_move_paths(variants, entries, deleted, ignored)


def checked_status() -> bytes:
    # The index contains only the destination of a staged rename. Ask Git for both names.
    result = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--renames", "-uall", "--ignore-submodules=none"],
        capture_output=True,
        env=git_env(status=True),
    )
    if result.returncode or result.stderr:
        raise ValueError("cannot verify status " + os.fsdecode(result.stderr).rstrip())
    return result.stdout


def parse_status(status: bytes) -> Status:
    records: Status = {}
    listing = iter(git_records(status, "status"))
    for record in listing:
        if len(record) < 4 or record[2:3] != b" ":
            raise ValueError("cannot verify malformed Git status")
        code = record[:2]
        names = [record[3:]]
        if b"R" in code:
            # Porcelain -z puts the source after the destination, without a status prefix.
            source = next(listing, b"")
            if not source:
                raise ValueError("cannot verify malformed Git rename")
            names.append(source)
        for raw in names:
            # A recreated source can also be untracked. Keep both records and
            # finish reading the listing so neither end of a rename is lost.
            records.setdefault(os.fsdecode(raw), []).append(code)
    return records


def nonregular_paths(names: Collection[str]) -> set[str]:
    return {name for name in names if regular_mode(name) is None}


def status_refusals(
    allowed: set[str],
    records: Status,
    index_nonregular: set[str],
    disk_nonregular: set[str],
) -> set[str]:
    """Only additions and edits to listed regular files may proceed."""
    eligible = allowed - index_nonregular - disk_nonregular
    accepted_codes = {b"??", b" M", b"M ", b"MM", b"A ", b"AM", b" A"}
    return {
        name
        for name, codes in records.items()
        if name not in eligible or len(codes) != 1 or codes[0] not in accepted_codes
    }


def diagnostic_names(
    refused: set[str],
    records: Status,
    disk: set[str],
    precompose: bool,
) -> set[str]:
    # Git can report a decomposed move destination as a precomposed untracked
    # name. Prefer its actual spelling, preserving distinct entries and rename records.
    if not precompose:
        return refused
    composed = {unicodedata.normalize("NFC", name) for name in refused & disk}
    aliases = {name for name in composed - disk if records.get(name) == [b"??"]}
    return refused - aliases


def authorize(
    records: Status,
    refused: set[str],
    disk: set[str],
    precompose: bool,
) -> list[str]:
    if refused:
        names = diagnostic_names(refused, records, disk, precompose)
        raise ValueError(refusal_message(names))
    if not records:
        raise ValueError("nothing to commit")
    return list(records)


def changes(allowed: set[str]) -> list[str]:
    disk, special = scan_worktree(Path("."))
    require_ignored(special, ignored_paths(special))
    status = parse_status(checked_status())
    tracked, nonregular, hidden = parse_index(git("ls-files", "-v", "--stage", "-z"))
    precompose = git_bool("core.precomposeunicode")
    moves = inspect_case_moves(disk, status, tracked, precompose)
    hidden_edits = hidden_changes(hidden, read_hidden_files(hidden))
    refused = status_refusals(allowed, status, nonregular, nonregular_paths(status))
    return authorize(status, moves | hidden_edits | refused, disk, precompose)


def parse_args(argv: list[str]) -> tuple[str, set[str]]:
    parser = argparse.ArgumentParser(
        description=__doc__, usage="%(prog)s -m MESSAGE -- PATH [PATH ...]", allow_abbrev=False
    )
    parser.add_argument("-m", "--message", required=True)
    # Parse options alone so a name before the separator is always an error.
    separator = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:separator])
    paths = argv[separator + 1 :]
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
