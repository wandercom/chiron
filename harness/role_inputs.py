"""Prepare independent author inputs from a pinned tree, without its Git history.

The Validator chooses the public interface paths and withheld tests. This code
enforces that selection; it cannot judge whether a document leaks implementation.
Both authors also get the repository's own ``.kin`` as the pinned commit holds it, each in its
own copy and its own to change. Neither sees what the other makes of it while they work;
``lane_kin.py`` brings both together for the Validator afterwards.
The receipt records bytes, not permission or user approval.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import importlib
import json
import mmap
import os
import shutil
import stat
import struct
import sys
import tempfile
from pathlib import Path, PurePosixPath

# Direct invocations use the Factory package beside this script.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory_runtime.host_git import HostGitError, materialize_commit, run_host_git  # noqa: E402
from factory_runtime.kindex_workspace import NO_INDEX_MARKER, mark_no_index  # noqa: E402

record = (importlib.import_module("harness.run_record") if __package__
          else importlib.import_module("run_record"))


def paths(values: list[str]) -> list[PurePosixPath]:
    result = []
    for value in values:
        path = PurePosixPath(value)
        if (not value or path.is_absolute() or path == PurePosixPath(".")
                or ".." in path.parts or "\\" in value or path.as_posix() != value
                or ".git" in path.parts):
            raise ValueError(f"unsafe input path: {value!r}")
        result.append(path)
    return result


def within(path: PurePosixPath, selected: list[PurePosixPath]) -> bool:
    return any(path == item or item in path.parents for item in selected)


def encoded(value: object) -> str:
    """A knowledge record as Kindex writes it, which is also what its digest is taken of."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def record_digest(row: dict) -> str:
    return hashlib.sha256(encoded(row).encode()).hexdigest()


def knowledge_records(name: str, raw: bytes) -> list[dict]:
    """The records of a knowledge export. A JSONL record ends at LF and nowhere else."""
    text = raw.decode("utf-8")
    rows = ([json.loads(line) for line in text.split("\n") if line.strip()]
            if name.endswith(".jsonl") else list(json.loads(text)["records"].values()))
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("a record is not an object")
    return rows


def record_name(row: dict) -> str:
    """What a record is withheld by: its id, or its title where it was written without one."""
    return str(row.get("id") or row.get("title") or "")


def link_names(link: dict) -> set[str]:
    """What a link says it leads to. A link that says nothing cannot be judged."""
    if found := {str(link[key]) for key in ("target", "target_title") if link.get(key)}:
        return found
    raise ValueError("a link names no record")


def knowledge_bytes(name: str, rows: list[dict], like: bytes) -> bytes:
    """Those records as an export of the kind ``like`` is. A record ``like`` already holds
    keeps its line as it is there, so one added note changes one line."""
    if name.endswith(".jsonl"):
        lines = {record_digest(json.loads(line)): line
                 for line in like.decode("utf-8").split("\n") if line.strip()}
        return "".join(lines.get(record_digest(row), encoded(row)) + "\n"
                       for row in rows).encode()
    held = {record_digest(row): row for row in rows}
    return (json.dumps({**json.loads(like), "records": held}, indent=2, sort_keys=True,
                       ensure_ascii=False) + "\n").encode()


def visible(row: dict, withheld: list[str]) -> dict | None:
    """A record as an author gets it: not at all if it is withheld, and otherwise without its
    links to one that is, since a link carries the other's title."""
    if record_name(row) in withheld:
        return None
    links = row.get("connections") or []
    kept = [link for link in links if link_names(link).isdisjoint(withheld)]
    return row if len(kept) == len(links) else {**row, "connections": kept}


def without_records(name: str, raw: bytes, withheld: list[str]) -> bytes:
    """A knowledge export as an author gets it when the records of these names are withheld."""
    if not withheld or name not in KNOWLEDGE:
        return raw
    try:
        rows = [row for each in knowledge_records(name, raw)
                if (row := visible(each, withheld)) is not None]
        return knowledge_bytes(name, rows, raw)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"{name} cannot be read, so no record of it can be withheld") from error


def tree_digest(repository: Path) -> str:
    """Inspect actual inputs, including Git-ignored files and assume-unchanged paths."""
    tree = _tree(repository)
    if tree.problems():
        raise ValueError(f"role inputs contain {tree.problems()}")
    return tree.digest


class _Tree:
    """One read of an input tree: its digest, and what the digest cannot take."""

    def __init__(self) -> None:
        self.digest = ""
        self.links: list[str] = []
        self.irregular: list[str] = []
        self.unreadable: list[str] = []
        self.unlisted: list[str] = []

    def problems(self) -> str:
        """Every directory symlink, non-regular file, unreadable file or directory ("" if none)."""
        kinds = (("a directory symlink", self.links), ("a non-regular file", self.irregular),
                 ("a file that cannot be read", self.unreadable),
                 ("a directory that cannot be read", self.unlisted))
        return "; ".join(f"{kind}: {_named(sorted(found))}" for kind, found in kinds if found)


def _tree(repository: Path) -> _Tree:
    """The tree digest, read to the end: a refusal names every problem, not the first.

    Directory symlinks and non-regular files are neither followed nor digested; a file or
    directory (``dir/``) that cannot be read is named and the walk goes on. The digest of a tree
    with none of them is the digest this module has always computed.
    """
    tree, digest = _Tree(), hashlib.sha256()

    def unlisted(error: OSError) -> None:
        if error.filename is not None:
            name = Path(error.filename).relative_to(repository).as_posix()
            tree.unlisted.append(name + "/")

    for base, directories, files in os.walk(repository, onerror=unlisted, followlinks=False):
        directories[:] = sorted(name for name in directories
                                if not (Path(base) == repository and name == ".git"))
        tree.links += [(Path(base) / directory).relative_to(repository).as_posix()
                       for directory in directories if (Path(base) / directory).is_symlink()]
        for name in sorted(files):
            path = Path(base) / name
            relative = path.relative_to(repository).as_posix()
            try:
                mode = path.lstat().st_mode
                if not (stat.S_ISLNK(mode) or stat.S_ISREG(mode)):
                    tree.irregular.append(relative)
                    continue
                digest.update(relative.encode() + b"\0")
                digest.update(str(stat.S_IMODE(mode)).encode() + b"\0")
                if stat.S_ISLNK(mode):
                    digest.update(b"link\0" + os.readlink(path).encode())
                elif tree.links or tree.irregular or tree.unreadable or tree.unlisted:
                    with path.open("rb"):
                        pass  # refused anyway, so the digest is moot: an install isn't read
                else:
                    digest.update(b"file\0")
                    with path.open("rb") as stream:
                        while block := stream.read(1024 * 1024):
                            digest.update(block)
                digest.update(b"\0")
            except OSError:
                tree.unreadable.append(relative)  # refused below; the digest no longer matters
    tree.digest = digest.hexdigest()
    return tree


#: The repository's knowledge, which each author gets as it was at the pinned commit.
KIN = PurePosixPath(".kin")
#: A person's live graph. It is never part of a commit that an author should see.
KIN_LOCAL = KIN / "local"
#: The records in it, in either form Kindex writes.
KNOWLEDGE = (".kin/knowledge.jsonl", ".kin/knowledge.json")

#: How many paths of each kind a refusal names before it counts the rest.
NAMED_PATHS = 5


def _named(found: list[str]) -> str:
    more = f" and {len(found) - NAMED_PATHS} more" if len(found) > NAMED_PATHS else ""
    return ", ".join(found[:NAMED_PATHS]) + more


#: The mode ``prepare`` gives a regular file (materialize_commit's, kept by its copy).
_PREPARED_MODES = {"100644": 0o644, "100755": 0o755}
#: The no-index marker's mode as ``mark_no_index`` creates it.
_MARKER_MODE = 0o600


def _source_listing(receipt: dict, source: Path) -> tuple[dict[str, tuple[str, str]], str]:
    """The prepared files' modes and blob ids at the source commit, and its hash algorithm.

    ``prepare`` writes those blobs' raw bytes (``materialize_commit``: no attribute or filter
    applies), without the knowledge records it withheld, so they are exactly what an untouched
    clone holds. The source repository is the
    operator's, not the author clone, and ``ls-tree`` runs no filter or other program. Only the
    receipt's own files are kept: nothing the projection withheld is named.
    ValueError when the source commit cannot be read."""
    try:
        algorithm = run_host_git(source, ["rev-parse", "--show-object-format"]).decode().strip()
        listing = run_host_git(source, ["ls-tree", "-r", "-z", "--full-tree",
                                        str(receipt["source_commit"])])
    except (HostGitError, OSError, KeyError) as error:
        raise ValueError(str(error)) from error
    files = set(receipt["files"])
    entries: dict[str, tuple[str, str]] = {}
    for row in listing.split(b"\0"):
        meta, _, listed = row.partition(b"\t")
        name = os.fsdecode(listed)
        if name in files:
            mode, _, oid = meta.decode().split(" ")
            entries[name] = (mode, oid)
    if len(entries) != len(files):
        raise ValueError("the source commit does not hold every prepared file")
    for name in files.intersection(KNOWLEDGE) if receipt.get("excluded_records") else []:
        mode, oid = entries[name]
        raw = without_records(name, run_host_git(source, ["cat-file", "blob", oid]),
                              receipt["excluded_records"])
        hasher = hashlib.new("sha256" if algorithm == "sha256" else "sha1")
        hasher.update(b"blob %d\0" % len(raw) + raw)
        entries[name] = (mode, hasher.hexdigest())
    return entries, algorithm


def unrecorded_changes(receipt: dict, repository: Path, tree: _Tree,
                       source: Path) -> tuple[str, str]:
    """Name what was added, removed or changed since preparation, and what could not be.

    Nothing extra is kept at preparation: the receipt lists the prepared files, and the source
    commit (``_source_listing``) holds their modes and bytes, so they are compared only when a
    launch is refused. Every file is hashed here, as raw bytes: nothing in the author clone
    (its attributes, filters or config) is consulted or run. A file's mode is compared with the
    one ``prepare`` gave it. A directory the projection never had (an install's node_modules) is
    named once, as ``dir/``, and not read; one holding only empty folders is not named, as no
    input check sees it. A path that is now a directory symlink, another non-regular file or
    unreadable is named in ``tree.problems()`` only, and so is what was prepared under it; a
    file the walk could open but this comparison cannot read is added to those, beside
    everything else found. When the source commit cannot be read, what was added or removed is
    still named, and the second value says why the rest is not.
    """
    expected = set(receipt["files"])
    try:
        prepared, algorithm = _source_listing(receipt, source)
        unnamed = ""
    except ValueError as error:
        prepared, algorithm = {}, ""
        unnamed = f"the source commit could not be read ({error})"
    folders = {parent.as_posix() for name in expected for parent in PurePosixPath(name).parents}
    shown = set(tree.links) | set(tree.irregular) | set(tree.unreadable)
    hidden = shown | {name.rstrip("/") for name in tree.unlisted}
    added: list[str] = []
    changed: list[str] = []
    present: set[str] = set()
    for base, directories, files in os.walk(repository, followlinks=False):  # errors: in tree
        here = Path(base)
        kept = []
        for directory in sorted(directories):
            relative = (here / directory).relative_to(repository).as_posix()
            if (here == repository and directory == ".git") or (here / directory).is_symlink():
                continue
            if relative in folders:
                kept.append(directory)
            elif _holds_entries(here / directory, relative, tree.unlisted):
                added.append(relative + "/")  # never prepared: named once, not read
        directories[:] = kept
        for name in sorted(files):
            path = here / name
            relative = path.relative_to(repository).as_posix()
            if relative in shown:
                continue
            present.add(relative)
            try:
                info = path.lstat()
                if relative == NO_INDEX_MARKER:
                    if (not stat.S_ISREG(info.st_mode) or info.st_size
                            or stat.S_IMODE(info.st_mode) != _MARKER_MODE):
                        changed.append(relative)
                elif relative not in expected:
                    added.append(relative)
                elif relative not in prepared:
                    continue  # the source commit could not be read: said in ``unnamed``
                elif stat.S_ISLNK(info.st_mode) != (prepared[relative][0] == "120000"):
                    changed.append(relative)  # a file became a link, or a link a file
                elif (not stat.S_ISLNK(info.st_mode) and stat.S_IMODE(info.st_mode)
                      != _PREPARED_MODES.get(prepared[relative][0])):
                    changed.append(relative)
                elif _blob_id(path, algorithm) != prepared[relative][1]:
                    changed.append(relative)
            except OSError:
                tree.unreadable.append(relative)  # opened by the walk, but not readable here
    removed = [name for name in [*expected, NO_INDEX_MARKER]
               if name not in present and name not in hidden
               and not any(parent.as_posix() in hidden for parent in PurePosixPath(name).parents)]
    kinds = (("added", sorted(added)), ("removed", sorted(removed)), ("changed", sorted(changed)))
    return "; ".join(f"{kind} {_named(found)}" for kind, found in kinds if found), unnamed


def _holds_entries(directory: Path, relative: str, unlisted: list[str]) -> bool:
    """Whether a new directory holds anything but plain directories (a file, a link, or a
    directory that cannot be listed, which is named as unreadable as well).

    It stops at the first such entry, so an install's node_modules costs one listing. One that
    itself cannot be listed is named as unreadable only, not as added."""
    if any(name.startswith(relative + "/") and name != relative + "/" for name in unlisted):
        return True
    for base, directories, files in os.walk(directory, followlinks=False):
        if files or any((Path(base) / name).is_symlink() for name in directories):
            return True
    return False


def _blob_id(path: Path, algorithm: str) -> str:
    """A link's or file's Git blob id of its raw bytes, read in bounded blocks."""
    hasher = hashlib.new("sha256" if algorithm == "sha256" else "sha1")
    if path.is_symlink():
        target = os.fsencode(os.readlink(path))
        hasher.update(b"blob %d\0" % len(target) + target)
        return hasher.hexdigest()
    hasher.update(b"blob %d\0" % path.lstat().st_size)
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            hasher.update(block)
    return hasher.hexdigest()


def prepare(runs: Path, run: str, role: str, destination: Path,
            includes: list[str], excludes: list[str],
            exclude_records: list[str] | None = None) -> dict:
    if role not in {"coder", "tester"}:
        raise ValueError("role must be coder or tester")
    if role == "coder" and includes:
        raise ValueError("Coder receives the source minus --exclude paths")
    selected, withheld = paths(includes), paths(excludes)
    if role == "tester" and not all(within(path, [KIN]) for path in withheld):
        raise ValueError("Tester receives only --include interface/specification paths; "
                         "--exclude leaves something out of its .kin")
    records = exclude_records or []
    # The knowledge committed with the code is an input like the code itself: both authors start
    # from it, and it can hold nothing of this run. A live graph could, so it stays out.
    withheld.append(KIN_LOCAL)
    given = [*selected, KIN]
    withheld.append(PurePosixPath(NO_INDEX_MARKER))
    root, task = record.load(runs, run)
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise ValueError("input destination exists; never overwrite an author's work")
    destination = destination.parent.resolve(strict=True) / destination.name
    if (destination.is_relative_to(root) or root.is_relative_to(destination)
            or destination.is_relative_to(Path(task["repository"]))):
        raise ValueError("author inputs must be separate from control and source repositories")
    receipts = root / "inputs"
    if receipts.is_symlink():
        raise ValueError("input receipts directory is a symlink")
    receipts.mkdir(mode=0o700, exist_ok=True)
    receipt_path = receipts / f"{role}.json"
    if receipt_path.exists() or receipt_path.is_symlink():
        raise ValueError("role inputs already prepared; preserve the resident author's context")
    with tempfile.TemporaryDirectory(prefix="factory-inputs-") as temporary:
        mark_no_index(Path(temporary))
        source = Path(temporary).resolve() / "tree"
        listed: list[PurePosixPath] = []
        omitted: list[str] = []

        def select(path: PurePosixPath) -> bool:
            listed.append(path)
            return (NO_INDEX_MARKER not in path.parts and not within(path, withheld)
                    and (role == "coder" or within(path, given)))

        def directory_link(path: PurePosixPath) -> None:
            if within(path, selected):
                raise ValueError(f"selected input is a link to a directory: {path}")
            omitted.append(path.as_posix())

        # Withheld paths and in-tree directory links the role did not include are never
        # materialized; the real directory is still delivered when selected.
        materialize_commit(Path(task["repository"]), task["resolved_commit"], source,
                           admit_symlinks=True, contained_file_links=True, select=select,
                           directory_link=directory_link,
                           max_files=1000000, max_total_bytes=16 * 1024**3)
        for selection in selected + paths(excludes):
            if not any(within(path, [selection]) for path in listed):
                raise ValueError(f"selected input path is absent at the base commit: {selection}")
        files = [p for p in source.rglob("*") if p.is_file() or p.is_symlink()]
        kept = {p.relative_to(source).as_posix() for p in files
                if not within(PurePosixPath(p.relative_to(source)), withheld)
                and (role == "coder" or within(PurePosixPath(p.relative_to(source)), given))}
        # Nobody chose what .kin links to, so a link in it is left out rather than followed:
        # it could name the very file that was withheld from this author.
        kin_links = sorted(name for name in kept if (source / name).is_symlink()
                           and within(PurePosixPath(name), [KIN])
                           and not within(PurePosixPath(name), selected))
        kept -= set(kin_links)
        absent = set(records)
        for name in sorted(kept & set(KNOWLEDGE)) if records else []:
            raw = (source / name).read_bytes()
            (source / name).write_bytes(without_records(name, raw, records))
            absent -= {record_name(row) for row in knowledge_records(name, raw)}
        if absent:
            raise ValueError("no such record in this author's .kin at the base commit: "
                             + ", ".join(sorted(absent)))
        for name in kept:
            item = source / name
            # exists() follows the link as the author's OS will; resolve() alone is lexical
            # through missing directories.
            if item.is_symlink() and (not item.exists()
                                      or item.resolve().relative_to(source).as_posix() not in kept):
                raise ValueError(f"selected symlink refers to withheld input: {name}")
        destination.mkdir(mode=0o700)
        mark_no_index(destination)
        for name in sorted(kept):
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / name, target, follow_symlinks=False)
    # A fresh object database cannot reveal omitted paths through git show or git log.
    run_host_git(destination, ["init", "-q", "-b", f"lane/{role}"])
    # The marker is local runtime state, never part of an author's work product.
    with (destination / ".git/info/exclude").open("a", encoding="utf-8") as stream:
        stream.write(f"\n/{NO_INDEX_MARKER}\n/{KIN_LOCAL}/\n")
    run_host_git(destination, ["add", "-f", "--", ".", f":(top,exclude){NO_INDEX_MARKER}"])
    run_host_git(destination, ["-c", "user.name=Factory", "-c", "user.email=factory@local",
                               "commit", "--allow-empty", "-qm", f"{role} input projection"])
    initial = run_host_git(destination, ["rev-parse", "HEAD"]).decode().strip()
    result = dict(role=role, repository=str(destination), source_commit=task["resolved_commit"],
                  initial_commit=initial, includes=includes, excludes=excludes,
                  files=sorted(kept), omitted_directory_links=omitted,
                  omitted_kin_links=kin_links)
    if records:
        result["excluded_records"] = records
    result["tree_digest"] = tree_digest(destination)
    record.write_new(receipt_path, (json.dumps(result, indent=2) + "\n").encode())
    return result


def _launched(root: Path, role: str, repository: Path) -> bool:
    """Whether the run's launch journals record an active launch of role in repository."""
    lanes = root / "tmux-lanes"
    if lanes.is_symlink() or not lanes.is_dir():
        return False
    for journal in sorted(lanes.glob(f"{role}*-launch.jsonl")):
        if journal.is_symlink():
            continue
        for line in journal.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (isinstance(row, dict) and row.get("status") == "active"
                    and row.get("role") == role
                    and Path(str(row.get("repository", ""))).resolve() == repository.resolve()):
                return True
    return False


def _copy_index_file(source: Path, destination: Path) -> int | None:
    """Mirror a regular file and distinguish a missing index from an empty one."""
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as error:
        # Git treats a missing main index as empty, but a link promises a specific file.
        if source.name != "index":
            raise ValueError(f"missing shared Git index file: {source}") from error
        return None
    except OSError as error:
        if error.errno != errno.ELOOP:
            raise
        raise ValueError(
            f"Git index file {source} is a symlink. Preserve any staged work, then replace "
            "the symlink with a regular index file before retrying."
        ) from error
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"not a regular Git index file: {source}")
        with destination.open("xb") as target:
            shutil.copyfileobj(stream, target)
            return target.tell()


def _index_v4_suffix(index: mmap.mmap, offset: int, limit: int, previous: int) -> tuple[int, int]:
    """Locate the suffix and count the bytes retained from the previous path."""
    # gitformat-index(5) uses the pack offset encoding for the number of bytes removed.
    removed = 0
    while offset < limit:
        byte = index[offset]
        offset += 1
        removed = (removed << 7) + (byte & 0x7F)
        if removed > previous:
            raise ValueError("invalid Git index path prefix")
        if not byte & 0x80:
            return offset, previous - removed
        removed += 1
    raise ValueError("truncated Git index path prefix")


def _index_entries_end(index: mmap.mmap, hash_size: int, limit: int) -> int:
    """Walk exactly the declared entries, leaving the checksum out of every read."""
    signature, version, count = struct.unpack_from(">4sII", index)
    if signature != b"DIRC" or version not in (2, 3, 4):
        raise ValueError("invalid Git index header")
    offset, path_length = 12, 0
    for _ in range(count):
        # Ten 32-bit stat fields, the object ID, flags and optionally extended flags.
        flags_at = offset + 40 + hash_size
        if flags_at + 2 > limit:
            raise ValueError("truncated Git index entry")
        (flags,) = struct.unpack_from(">H", index, flags_at)
        if version == 2 and flags & 0x4000:
            raise ValueError("invalid extended flags in Git index version 2")
        path_start = flags_at + (4 if flags & 0x4000 else 2)
        prefix = 0
        if version == 4:
            path_start, prefix = _index_v4_suffix(index, path_start, limit, path_length)
        nul = index.find(b"\0", path_start, limit)
        path_length = prefix + nul - path_start
        if nul < 0 or (flags & 0xFFF) != min(path_length, 0xFFF):
            raise ValueError("invalid or truncated Git index path")
        # Versions 2 and 3 pad each entry (including its NUL) to eight bytes.
        offset = nul + 1 if version == 4 else nul + 8 - (nul - offset) % 8
        if offset > limit or any(index[nul:offset]):
            raise ValueError("invalid or truncated Git index padding")
    return offset


def _index_extensions(index: mmap.mmap, hash_size: int) -> tuple[str | None, bool]:
    """Check extension boundaries and identify the shared file and sparse index marker."""
    limit = len(index) - hash_size
    offset = _index_entries_end(index, hash_size, limit)
    shared, sparse = None, False
    while offset < limit:
        if offset + 8 > limit:
            raise ValueError("truncated Git index extension header")
        signature, length = struct.unpack_from(">4sI", index, offset)
        offset += 8
        if offset + length > limit:
            raise ValueError("truncated Git index extension")
        if signature == b"link":
            if length < hash_size:
                raise ValueError("truncated Git index link")
            oid = index[offset : offset + hash_size]
            if any(oid):  # A zero ID needs no shared file.
                shared = f"sharedindex.{oid.hex()}"
        elif signature == b"sdir":
            sparse = True
        offset += length
    return shared, sparse


def _snapshot_index(source: Path, private: Path, algorithm: str) -> tuple[str | None, bool]:
    """Check a private copy and report the extensions needed to read it."""
    copy = private / source.name
    size = _copy_index_file(source, copy)
    if size is None:
        return None, False
    digest = hashlib.new(algorithm)
    hash_size = digest.digest_size
    if size < 12 + hash_size:  # gitformat-index(5): header and trailing checksum
        raise ValueError(f"truncated Git index file: {source}")
    # The author can still truncate the original. Only map the private copy.
    with copy.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        # With index.skipHash, a run of zeroes inside an extension can look like a trailer.
        extensions = _index_extensions(data, hash_size)
        checksum = data[-hash_size:]
        if any(checksum):
            with memoryview(data)[:-hash_size] as content:
                digest.update(content)
            if digest.digest() != checksum:
                raise ValueError(f"corrupt or truncated Git index file: {source}")
        return extensions


def _index_tree(private: Path, algorithm: str, sparse: bool) -> bytes:
    """Build the staged tree from the copied index in an independent object store."""
    run_host_git(private, ["init", "--bare", "--template=", f"--object-format={algorithm}"])
    options = []
    if sparse:
        # A root-only cone keeps sparse directories as tree IDs. No subtrees live here.
        (private / "info").mkdir(exist_ok=True)
        (private / "info/sparse-checkout").write_bytes(b"/*\n!/*/\n")
        options = [
            "-c",
            "core.sparseCheckout=true",
            "-c",
            "core.sparseCheckoutCone=true",
            "-c",
            "index.sparse=true",
        ]
    try:
        # Only the index's modes, names and object IDs are needed to compute the tree.
        return run_host_git(private, [*options, "write-tree", "--missing-ok"])
    except HostGitError as error:
        raise ValueError(f"cannot verify staged changes in the Git index: {error}") from error


def _verify_replacement_index(repository: Path, head: str) -> None:
    """Compare the next commit with the verified HEAD, excluding worktree and intent-only edits."""
    # Reading a split index refreshes its shared file. Expanding a sparse index can
    # write trees and refresh even alternate objects. Share neither with the clone.
    git = repository.resolve() / ".git"
    algorithm = "sha256" if len(head) == 64 else "sha1"
    with tempfile.TemporaryDirectory(prefix="factory-index-") as temporary:
        private = Path(temporary)
        mark_no_index(private)
        shared, sparse = _snapshot_index(git / "index", private, algorithm)
        if shared:
            _snapshot_index(git / shared, private, algorithm)
        staged_tree = _index_tree(private, algorithm, sparse)
    head_tree = run_host_git(repository, ["rev-parse", "--verify", f"{head}^{{tree}}"])
    if staged_tree != head_tree:
        raise ValueError(
            "staged changes relative to HEAD prevent session replacement. "
            "Commit or unstage them first."
        )


def verify(runs: Path, run: str, role: str, repository: Path, *, replacing: bool = False) -> dict:
    root, task = record.load(runs, run)
    if (root / "inputs").is_symlink():
        raise ValueError("input receipts directory is a symlink")
    receipt = record.read_json(root / "inputs" / f"{role}.json")
    if receipt["role"] != role or Path(receipt["repository"]) != repository.resolve():
        raise ValueError("repository is not this role's prepared input projection")
    initial = run_host_git(repository, ["rev-parse", "HEAD"]).decode().strip()
    if replacing:
        # A replacement round continues a clone this role was launched in: its commits are the
        # lane's work. Nothing launched there yet means a first launch, checked in full below.
        if not _launched(root, role, repository):
            raise ValueError("no recorded launch of this role in this repository to replace")
        try:
            run_host_git(repository, ["merge-base", "--is-ancestor", receipt["initial_commit"],
                                      initial])
        except HostGitError as error:
            raise ValueError("role inputs are not descended from the prepared projection") \
                from error
        _verify_replacement_index(repository, initial)
        return receipt
    if initial != receipt["initial_commit"]:
        raise ValueError(f"role inputs changed before first launch: HEAD is {initial[:12]}, "
                         f"not the projection's {receipt['initial_commit'][:12]}")
    marker = repository / NO_INDEX_MARKER
    if not marker.exists() and not marker.is_symlink():
        # `git clean -x` (e.g. undoing a pre-launch install) removes this runtime marker;
        # it holds no input, so put it back as prepared rather than refuse.
        mark_no_index(repository)
    tree = _tree(repository)
    if tree.problems() or tree.digest != receipt["tree_digest"]:
        # Everything to undo, in one refusal: an author clone used before launch usually has
        # several (an install leaves node_modules links and a hook directory).
        changes, unnamed = unrecorded_changes(receipt, repository, tree,
                                              Path(task["repository"]))
        if tree.problems():
            raise ValueError(f"role inputs contain {tree.problems()}"
                             + (f"; and unrecorded changes: {changes}" if changes else "")
                             + (f"; other changes cannot be named: {unnamed}" if unnamed else ""))
        if changes:
            raise ValueError("role inputs have unrecorded changes before first launch: " + changes
                             + (f"; other changes cannot be named: {unnamed}" if unnamed else ""))
        raise ValueError("role inputs have unrecorded changes before first launch: "
                         + (f"none can be named: {unnamed}" if unnamed else
                            "none that the projection's source commit can show"))
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "verify"])
    parser.add_argument("--runs", type=Path,
                        default=Path(os.environ.get("FACTORY_RUNS_DIR", ".factory/runs")))
    parser.add_argument("--run", required=True)
    parser.add_argument("--role", choices=["coder", "tester"], required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--include", action="append", default=[])
    parser.add_argument("--exclude", action="append", default=[],
                        help="a path to withhold; for the Tester, only its .kin or part of it")
    parser.add_argument("--exclude-record", action="append", default=[], metavar="ID_OR_TITLE",
                        help="a record to leave out of this author's .kin knowledge")
    parser.add_argument("--replacing", action="store_true",
                        help="require a prior launch, a HEAD descended from the projection "
                             "and no staged changes relative to HEAD")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            result = prepare(args.runs, args.run, args.role, args.repo, args.include, args.exclude,
                             args.exclude_record)
        else:
            result = verify(args.runs, args.run, args.role, args.repo, replacing=args.replacing)
        print(json.dumps(result))
        return 0
    except (ValueError, OSError, RuntimeError) as error:
        print(f"role inputs: {error}", file=sys.stderr)
        return 70


if __name__ == "__main__":
    raise SystemExit(main())
