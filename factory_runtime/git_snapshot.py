"""Observe exact commits as inventories and bounded batches of raw blobs only."""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from factory_runtime.host_git import (
    OBJECT_ID,
    HostGitError,
    HostGitOutputLimit,
    resolve_commit_tree,
    run_host_git,
    run_host_git_bounded,
)


@dataclass(frozen=True)
class ObjectSnapshot:
    """A bounded complete regular tree. A scratch tree has no corresponding commit."""

    commit: str | None
    tree: str
    modes: dict[str, str]
    objects: dict[str, str]
    contents: dict[str, bytes]

    def entries(self, paths: tuple[str, ...] = ()) -> dict[str, tuple[str, int | None]]:
        return {
            path: (oid, len(self.contents[oid]))
            for path, oid in self.objects.items()
            if not paths or any(path == root or path.startswith(root + "/") for root in paths)
        }

    @property
    def label(self) -> str:
        return self.commit or "tree:" + self.tree


def unique_merge_base(repo: Path, base: str, head: str) -> str:
    """Never choose one answer from a criss-cross merge."""
    if not OBJECT_ID.fullmatch(base) or not OBJECT_ID.fullmatch(head):
        raise HostGitError("expected exact commits")
    ancestor = run_host_git(repo, ("merge-base", "--all", base, head)).decode().strip()
    if not OBJECT_ID.fullmatch(ancestor):
        raise HostGitError("expected one ancestor")
    return ancestor


def commit_pair(
    repo: Path, base: str, head: str, *, command: str = "arch-scan"
) -> list[tuple[str, str]]:
    try:
        if not (repo / ".git").exists() and not (repo / "objects").is_dir():
            raise HostGitError("missing repository metadata")
        if run_host_git(repo, ("rev-parse", "--show-prefix")).strip():
            raise HostGitError("subdirectory")
    except HostGitError as exc:
        raise ValueError(f"{command}: repository-invalid: expected Git repository root") from exc

    trees = {}
    for label, oid in (("base", base), ("head", head)):
        try:
            trees[oid] = resolve_commit_tree(repo, oid)
        except HostGitError as exc:
            raise ValueError(f"{command}: commit-invalid: --{label} requires exact commit") from exc
    try:
        ancestor = unique_merge_base(repo, base, head)
        if ancestor not in trees:
            trees[ancestor] = resolve_commit_tree(repo, ancestor)
    except HostGitError as exc:
        raise ValueError(f"{command}: merge-base-unavailable: need one common base") from exc
    return [(ancestor, trees[ancestor]), (head, trees[head])]


def _listing(
    repo: Path, tree: str, flags: str, paths: tuple[str, ...], max_bytes: int | None
) -> Iterator[tuple[str, list[bytes]]]:
    command: tuple[str, ...] = ("ls-tree", flags, "--full-tree", tree)
    if paths:
        command = ("--literal-pathspecs", *command, "--", *paths)
    try:
        listing = (
            run_host_git(repo, command) if max_bytes is None
            else run_host_git_bounded(repo, command, max_bytes=max_bytes)
        )
    except HostGitOutputLimit as exc:
        raise ValueError("tree-too-large: narrow --path") from exc
    if listing and not listing.endswith(b"\0"):
        raise HostGitError("incomplete tree listing")
    for record in listing.split(b"\0"):
        if not record:
            continue
        header, sep, raw = record.partition(b"\t")
        fields = header.split()
        if not sep or not raw or len(fields) != (4 if "l" in flags else 3):
            raise HostGitError("malformed tree entry")
        yield raw.decode(errors="surrogateescape"), fields


def inventory(
    repo: Path, tree: str, *, paths: tuple[str, ...] = (), max_bytes: int | None = None,
    modes: dict[str, str] | None = None,
) -> dict[str, tuple[str, int | None]]:
    """Keep all leaves under literal roots (default whole tree). Only regular blobs have size."""
    result = {}
    for path, fields in _listing(repo, tree, "-rlz", paths, max_bytes):
        mode, _, oid, size = fields
        regular = mode in (b"100644", b"100755")
        if regular and not size.isdigit():
            raise HostGitError("missing blob")
        if modes is not None:
            if path in modes or not regular or fields[1] != b"blob":
                raise HostGitError("expected unique regular files")
            modes[path] = mode.decode("ascii")
        result[path] = (oid.decode(), int(size) if regular else None)
    return result


def probe_paths(
    repo: Path, tree: str, paths: set[str], *, max_bytes: int
) -> dict[str, dict[str, str]]:
    """Prove absence or expose the blocking entry for previously unlisted head leaves.

    With -t, Git lists each traversed directory but silently omits a non-tree ancestor
    of a literal selector. Ask for that first unresolved component itself. Neither
    lookup recurses into siblings, follows links, or reads the contents of a blob.
    """

    def entries(names: set[str], flags: str) -> dict[str, tuple[str, str]]:
        if not names:
            return {}
        return {
            path: (mode.decode(), oid.decode())
            for path, (mode, _, oid) in _listing(repo, tree, flags, tuple(sorted(names)), max_bytes)
        }

    seen = entries(paths, "-tz")
    components = {}
    for path in sorted(paths):
        child = path
        while (parent := child.rpartition("/")[0]) and parent not in seen:
            child = parent
        components[path] = child
    seen.update(entries(set(components.values()) - paths, "-z"))
    result = {}
    for path, child in components.items():
        parent = child.rpartition("/")[0]
        if parent and seen[parent][0] != "040000":
            raise HostGitError("inconsistent path ancestry")
        parent_tree = seen[parent][1] if parent else tree
        if child in seen:
            mode, oid = seen[child]
            result[path] = dict(
                status="unknown",
                component=child,
                parent_tree=parent_tree,
                mode=mode,
                object=oid,
                reason="blocked-ancestor" if child != path else "unavailable-path",
            )
        else:
            result[path] = dict(status="absent", component=child, parent_tree=parent_tree)
    return result


def blobs(repo: Path, wanted: dict[str, int]) -> Iterator[tuple[str, bytes]]:
    batch: dict[str, int] = {}
    total = 0
    for oid, size in wanted.items():
        if total >= 8 * 1024 * 1024:
            yield from object_batch(repo, "blob", batch)
            batch.clear()
            total = 0
        batch[oid] = size
        total += size
    if batch:
        yield from object_batch(repo, "blob", batch)


def object_sizes(repo: Path, kind: str, ids: set[str]) -> dict[str, int | None]:
    """Only an explicit missing row is a gap. A short or inconsistent batch is an error."""
    if not ids:
        return {}
    ordered = sorted(ids)
    if not all(map(OBJECT_ID.fullmatch, ordered)):
        raise HostGitError("invalid object id")
    request = "".join(f"{oid}\n" for oid in ordered).encode("ascii")
    data = run_host_git(repo, ("cat-file", "--batch-check"), stdin=request)
    rows = data.split(b"\n")
    if rows.pop() or len(rows) != len(ordered):
        raise HostGitError("incomplete object census")
    result: dict[str, int | None] = {}
    for oid, row in zip(ordered, rows, strict=True):
        if row == f"{oid} missing".encode("ascii"):
            result[oid] = None
        else:
            size = row.removeprefix(f"{oid} {kind} ".encode("ascii"))
            if not size.isdigit() or size == row:
                raise HostGitError("invalid object type or size")
            result[oid] = int(size)
    return result


def object_batch(repo: Path, kind: str, batch: dict[str, int]) -> Iterator[tuple[str, bytes]]:
    """Read exactly the expected kinds, addresses and byte counts in a bounded batch."""
    request = "".join(f"{oid}\n" for oid in batch).encode()
    data = run_host_git(repo, ("cat-file", "--batch"), stdin=request)
    offset = 0
    for oid, size in batch.items():
        header = f"{oid} {kind} {size}\n".encode()
        start = offset + len(header)
        end = start + size
        if data[offset:start] != header or data[end : end + 1] != b"\n":
            raise HostGitError(f"inconsistent {kind}")
        yield oid, data[start:end]
        offset = end + 1
    if offset != len(data):
        raise HostGitError("unexpected trailing object data")
