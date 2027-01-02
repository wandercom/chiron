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
from typing import NamedTuple

Records = dict[str, list[bytes]]
REGULAR_MODES = (b"100644", b"100755")


class Status(NamedTuple):
    records: Records
    staged_removals: set[str]
    # Deleted regular path -> (name before any staged rename, last blob).
    deletions: dict[str, tuple[str, bytes]]


class Index(NamedTuple):
    tracked: set[str]
    nonregular: set[str]
    hidden: list[tuple[str, bytes, bytes]]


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


def worktree_stat(name: str) -> os.stat_result | None:
    """Never look up a child through a symlink, even for a missing index spelling."""
    path = Path(name)
    try:
        if any(parent.is_symlink() for parent in reversed(path.parents)):
            return None
        return path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None


def regular_mode(name: str) -> bytes | None:
    entry = worktree_stat(name)
    if entry is None or not stat.S_ISREG(entry.st_mode):
        return None
    return b"100755" if entry.st_mode & stat.S_IXUSR else b"100644"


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


def require_safe_git_inputs(special: list[str]) -> None:
    # Git opens these files during check-ignore and status. A FIFO there
    # would wait for a writer. Check ancestors first, since even an ignore
    # query about a subdirectory can read its parent's .gitignore.
    for name in sorted(special, key=lambda path: path.count("/")):
        parent, _, leaf = name.rpartition("/")
        if leaf.lower() not in {".gitignore", ".gitattributes"}:
            continue
        if leaf != leaf.lower():
            canonical = worktree_stat(str(Path(name).with_name(leaf.lower())))
            if canonical is None or not os.path.samestat(canonical, os.lstat(name)):
                continue
        if parent and parent in ignored_paths([parent]):
            continue
        raise ValueError(f"cannot verify checkout with special Git input {name!r}")


def refusal_message(names: set[str]) -> str:
    label = "refused path " if len(names) == 1 else "refused paths "
    return label + ", ".join(map(repr, sorted(names)))


def git_records(data: bytes, source: str) -> list[bytes]:
    records = data.split(b"\0")
    if records.pop():
        raise ValueError(f"cannot verify truncated Git {source}")
    return records


def folded_name(name: str, precompose: bool) -> str:
    if not precompose:
        return name.casefold()
    # Decompose before folding Greek iota subscripts into separate letters.
    # Otherwise a following mark can attach to the iota instead of the base.
    decomposed = unicodedata.normalize("NFD", name)
    return unicodedata.normalize("NFC", decomposed.casefold())


def case_variants(
    sources: set[str],
    disk: set[str],
    precompose: bool,
) -> dict[str, set[str]]:
    """Pair missing HEAD and index names with possible spellings on disk."""
    if sources <= disk:
        return {}

    def spelling(name: str) -> str:
        # Git can compose accents while the filesystem lists decomposed names.
        return unicodedata.normalize("NFC", name) if precompose else name

    original = {name: spelling(name) for name in sources}
    listed = {path: spelling(path) for path in disk}
    # A path with its own index entry cannot be another entry's replacement.
    exact = set(original.values()) & set(listed.values())
    # Regex ignore-case also equates i and dotless ı, which can be distinct hard links.
    available: dict[str, set[str]] = {}
    for path, value in listed.items():
        if value not in exact:
            available.setdefault(folded_name(path, precompose), set()).add(path)
    return {
        name: available.get(folded_name(name, precompose), set())
        for name, value in original.items()
        if value not in exact
    }


def observe_spellings(variants: dict[str, set[str]]) -> dict[str, os.stat_result]:
    entries: dict[str, os.stat_result] = {}
    for name, paths in variants.items():
        entries.update((path, os.lstat(path)) for path in paths)
        entry = worktree_stat(name)
        if entry is not None:
            entries[name] = entry
    return entries


def deleted_spellings(
    records: Records,
    variants: dict[str, set[str]],
    entries: dict[str, os.stat_result],
) -> dict[str, set[str]]:
    """Only a missing file with a Git deletion can have a hidden addition."""
    return {
        name: {path for path in paths if not stat.S_ISDIR(entries[path].st_mode)}
        for name, paths in variants.items()
        if paths and name not in entries and any(b"D" in code for code in records.get(name, ()))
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
        # The source is still deleted if the other spelling is ignored. Do
        # not pair it with an independently indexed hard link by content.
        refused.add(name)
        refused.update(paths - ignored)
    return refused


def parse_index(data: bytes) -> Index:
    # With core.symlinks=false, a Git symlink looks regular on disk.
    tracked = set()
    nonregular = set()
    hidden = []
    for entry in git_records(data, "index"):
        metadata, raw_name = entry.split(b"\t", 1)
        flag, mode, blob, _ = metadata.split()
        name = os.fsdecode(raw_name)
        tracked.add(name)
        if mode not in REGULAR_MODES:
            nonregular.add(name)
        # Status can hide changes to assume-unchanged and skip-worktree files.
        if flag.islower() or flag == b"S":
            hidden.append((name, mode, blob))
    return Index(tracked, nonregular, hidden)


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


def added_case_variants(status: Status, precompose: bool) -> set[str]:
    # An edit can put a staged move below Git's similarity threshold. Only
    # newly added names can be destinations, never unchanged tracked siblings.
    removed = {folded_name(name, precompose) for name in status.staged_removals}
    return {
        name
        for name, codes in status.records.items()
        if any(b"A" in code for code in codes) and folded_name(name, precompose) in removed
    }


def inspect_case_moves(
    disk: set[str],
    status: Status,
    tracked: set[str],
    precompose: bool,
) -> set[str]:
    variants = case_variants(tracked | status.staged_removals, disk, precompose)
    entries = observe_spellings(variants)
    deleted = deleted_spellings(status.records, variants, entries)
    # A case-insensitive index can hide a different disk entry from ls-files --others.
    ignored = ignored_paths(set().union(*deleted.values()), no_index=True)
    return case_move_paths(variants, entries, deleted, ignored)


def possible_aliases(records: Records, tracked: set[str], precompose: bool) -> set[str]:
    """A configuration change can make Git rewrite a previously literal argument."""
    if not precompose:
        return set()
    names = set()
    for name in tracked:
        composed = unicodedata.normalize("NFC", name)
        if name != composed and (name in records or composed in records):
            names.add(name)
    return names


def literal_index_matches(names: set[str]) -> set[str]:
    # Use the same literal argv handling as add and commit. Some Git builds
    # compose these arguments even though the index still contains the old bytes.
    if not names:
        return set()
    listing = git("ls-files", "--cached", "-z", "--", *names)
    return {os.fsdecode(raw) for raw in git_records(listing, "index")}


def move_candidates(
    status: Status, disk_nonregular: set[str], case_moves: set[str], refused: set[str]
) -> tuple[set[bytes], list[str]]:
    """Only pair missing files that neither end of a case move accounts for."""
    deleted = {
        blob
        for name, (source, blob) in status.deletions.items()
        if name in disk_nonregular and name not in case_moves and source not in case_moves
    }
    if not deleted:
        return set(), []
    staged = {
        name
        for name, codes in status.records.items()
        if name not in refused and codes[0] in {b".A", b"A.", b"AM"}
    }
    untracked = {
        name
        for name, codes in status.records.items()
        if codes == [b"?"] and name not in disk_nonregular and name not in case_moves
    }
    # An unlisted destination is already refused, but its content can still
    # distinguish a move from an independently staged copy.
    if not staged:
        untracked -= refused
    return deleted, sorted(staged | untracked)


def worktree_blobs(names: list[str]) -> dict[str, bytes]:
    if not names:
        return {}
    blobs = git("hash-object", "--", *names).splitlines()
    return dict(zip(names, blobs, strict=True))


def exact_destinations(
    deleted: set[bytes], observed: dict[str, bytes], records: Records
) -> set[str]:
    # Prefer a new worktree name to a separate, already indexed copy.
    untracked = {blob for name, blob in observed.items() if records[name] == [b"?"]}
    return {
        name
        for name, blob in observed.items()
        if blob in deleted and (blob not in untracked or records[name] == [b"?"])
    }


def checked_status() -> bytes:
    # Porcelain v2 supplies both rename endpoints and the pre-deletion blob IDs.
    result = subprocess.run(
        ["git", "status", "--porcelain=v2", "-z", "--renames", "-uall", "--ignore-submodules=none"],
        capture_output=True,
        env=git_env(status=True),
    )
    if result.returncode or result.stderr:
        raise ValueError("cannot verify status " + os.fsdecode(result.stderr).rstrip())
    return result.stdout


def status_fields(record: bytes) -> list[bytes]:
    # Split only the fixed metadata. Even leading spaces in the path are significant.
    columns = {b"1": 8, b"2": 9, b"u": 10, b"?": 1}.get(record[:1])
    if columns is None or record[1:2] != b" ":
        raise ValueError("cannot verify malformed Git status")
    fields = record.split(b" ", columns)
    if len(fields) != columns + 1 or not all(fields):
        raise ValueError("cannot verify malformed Git status")
    return fields


def deleted_blob(fields: list[bytes]) -> bytes | None:
    if fields[0] not in {b"1", b"2"}:
        return None
    _, code, _, head_mode, index_mode, _, head_blob, index_blob, *_ = fields
    if code[:1] == b"D" and head_mode in REGULAR_MODES:
        return head_blob
    if code[1:] == b"D" and index_mode in REGULAR_MODES:
        return index_blob
    return None


def parse_status(status: bytes) -> Status:
    records: Records = {}
    removed = set()
    missing = {}
    listing = iter(git_records(status, "status"))
    for record in listing:
        fields = status_fields(record)
        code = b"?" if fields[0] == b"?" else fields[1]
        name = source = os.fsdecode(fields[-1])
        # Keep every record, including a recreated source listed as untracked.
        records.setdefault(name, []).append(code)
        if fields[0] == b"2":
            # Porcelain -z puts the source after the destination, without a status prefix.
            source = os.fsdecode(next(listing, b""))
            if not source:
                raise ValueError("cannot verify malformed Git rename")
            records.setdefault(source, []).append(code)
        if code[:1] in {b"D", b"R"}:
            removed.add(source)
        if blob := deleted_blob(fields):
            missing[name] = (source, blob)
    return Status(records, removed, missing)


def nonregular_paths(names: Collection[str]) -> set[str]:
    return {name for name in names if regular_mode(name) is None}


def status_refusals(
    allowed: set[str],
    records: Records,
    index_nonregular: set[str],
    disk_nonregular: set[str],
) -> set[str]:
    """Only additions and edits to listed regular files may proceed."""
    eligible = allowed - index_nonregular - disk_nonregular
    accepted_codes = {b"?", b".M", b"M.", b"MM", b"A.", b"AM", b".A"}
    return {
        name
        for name, codes in records.items()
        if name not in eligible or len(codes) != 1 or codes[0] not in accepted_codes
    }


def diagnostic_names(
    refused: set[str],
    records: Records,
    disk: set[str],
    precompose: bool,
) -> set[str]:
    # Git can report a decomposed move destination as a precomposed untracked
    # name. Prefer its actual spelling, preserving distinct entries and rename records.
    if not precompose:
        return refused
    aliases = {name for name in refused - disk if records.get(name) == [b"?"]}
    actual = {name for name in disk if unicodedata.normalize("NFC", name) in aliases}
    return (refused - {unicodedata.normalize("NFC", name) for name in actual}) | actual


def authorize(
    records: Records,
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
    require_safe_git_inputs(special)
    refused = set(special) - ignored_paths(special)
    status = parse_status(checked_status())
    index = parse_index(git("ls-files", "-v", "--stage", "-z"))
    precompose = git_bool("core.precomposeunicode")
    records = status.records
    disk_nonregular = nonregular_paths(records)
    aliases = possible_aliases(records, index.tracked, precompose)
    refused |= aliases.symmetric_difference(literal_index_matches(aliases))
    refused |= status_refusals(allowed, records, index.nonregular, disk_nonregular)
    case_moves = inspect_case_moves(disk, status, index.tracked, precompose)
    refused |= case_moves | added_case_variants(status, precompose)
    refused |= hidden_changes(index.hidden, read_hidden_files(index.hidden))
    deleted, candidates = move_candidates(status, disk_nonregular, case_moves, refused)
    refused |= exact_destinations(deleted, worktree_blobs(candidates), records)
    return authorize(records, refused, disk, precompose)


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
