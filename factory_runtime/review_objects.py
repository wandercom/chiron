"""A verified directory can prove absence. A missing object never can.

Walk the committed tree objects by level. Unlike ls-tree -l, this keeps the
addresses of promised blobs and can still inspect siblings of a missing tree.
No worktree paths, repository attributes or target programs participate.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_core.arch_scan import SUFFIXES
from factory_core.manifest import digest_bytes
from factory_core.refactor_policy import Refusal, literal
from factory_runtime.advisory_scan import _LIMITS
from factory_runtime.candidate_diff import _algorithm_for_oid, _git_object_id
from factory_runtime.git_snapshot import (
    ObjectSnapshot,
    blobs,
    object_batch,
    object_sizes,
    unique_merge_base,
)
from factory_runtime.host_git import OBJECT_ID, run_host_git
from factory_runtime.refactor_objects import MAX_BYTES, MAX_FILES, MAX_TS_BYTES


def _check_store(repo: Path) -> None:
    git = repo / ".git" if (repo / ".git").exists() else repo
    objects = git / "objects"
    if (
        git.is_symlink()
        or not git.is_dir()
        or objects.is_symlink()
        or not objects.is_dir()
        or any((git / p).is_symlink() for p in ("config", "info", "objects/info", "objects/pack"))
        or any(
            os.path.lexists(git / p)
            for p in (
                "shallow",
                "info/grafts",
                "commondir",
                "objects/info/alternates",
            )
        )
    ):
        raise Refusal("repository-invalid")
    roots = run_host_git(
        repo,
        (
            "rev-parse",
            "--absolute-git-dir",
            "--path-format=absolute",
            "--git-common-dir",
            "--is-bare-repository",
        ),
    ).splitlines()
    if roots != [os.fsencode(git), os.fsencode(git), b"true" if git == repo else b"false"]:
        raise Refusal("repository-invalid")
    if git != repo and run_host_git(repo, ("rev-parse", "--show-toplevel")).splitlines() != [
        os.fsencode(repo)
    ]:
        raise Refusal("repository-invalid")


def _verify(oid: str, kind: str, data: bytes) -> None:
    if _git_object_id(_algorithm_for_oid(oid), kind, data) != oid:
        raise Refusal("source-mismatch")


@dataclass
class Catalog:
    """Keep the declared paths separate from the subset with verified content."""

    commit: str
    tree: str
    trees: dict[str, str] = field(default_factory=dict)
    missing_trees: set[str] = field(default_factory=set)
    modes: dict[str, str] = field(default_factory=dict)
    objects: dict[str, str] = field(default_factory=dict)
    contents: dict[str, bytes] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return not self.missing_trees and all(oid in self.contents for oid in self.objects.values())

    def project(self, excluded: set[str]) -> ObjectSnapshot:
        """Never pass a dangling object to a scanner expecting complete regular files."""
        files = {p: oid for p, oid in self.objects.items() if p not in excluded}
        return ObjectSnapshot(
            self.commit,
            self.tree,
            {p: self.modes[p] for p in files},
            files,
            {oid: self.contents[oid] for oid in files.values()},
        )

    def describe(self, path: str) -> dict[str, Any]:
        oid = self.objects.get(path)
        if oid is not None:
            entry = dict(blob=oid, mode=self.modes[path])
            if oid not in self.contents:
                return dict(status="missing-object", **entry)
            data = self.contents[oid]
            return dict(status="present", **entry, bytes=len(data), sha256=digest_bytes(data))
        child = path
        while child not in self.trees:
            parent = child.rpartition("/")[0]
            if parent in self.objects:
                raise Refusal("blocked-ancestor")
            if parent in self.trees and parent not in self.missing_trees:
                return dict(status="proven-absent", component=child, parent_tree=self.trees[parent])
            child = parent
        if child in self.missing_trees:
            return dict(status="missing-object", component=child or None, tree=self.trees[child])
        return dict(status="directory", tree=self.trees[child])

    def _directory(self, parent: str, data: bytes, children: dict[str, str]) -> None:
        # Git stores each name as one component followed by a fixed-width binary oid.
        width = len(self.tree) // 2
        offset = 0
        previous = b""
        names: set[str] = set()
        while offset < len(data):
            end = data.index(b"\0", offset)
            mode, sep, raw = data[offset:end].partition(b" ")
            name = raw.decode("ascii")
            path = f"{parent}/{name}" if parent else name
            offset = end + 1 + width
            oid = data[end + 1 : offset].hex()
            directory = mode == b"40000"
            key = raw + b"/" if directory else raw
            if (
                not sep
                or not name
                or "/" in name
                or not literal(path)
                or path.count("/") >= 64
                or key <= previous
                or name.casefold() in names
                or len(oid) != len(self.tree)
                or not oid.strip("0")
            ):
                raise Refusal("invalid-tree")
            previous = key
            names.add(name.casefold())
            if directory:
                children[path] = oid
            elif mode in (b"100644", b"100755"):
                self.modes[path] = mode.decode("ascii")
                self.objects[path] = oid
            else:
                raise Refusal("nonregular-path")
            if len(self.objects) > MAX_FILES or len(self.trees) + len(children) > MAX_FILES:
                raise Refusal("snapshot-limit")

    def _read_trees(self, repo: Path) -> None:
        pending = {"": self.tree}
        total = 0
        while pending:
            self.trees.update(pending)
            sizes = object_sizes(repo, "tree", set(pending.values()))
            total += sum(sizes[oid] or 0 for oid in pending.values())
            if total > _LIMITS["tree_bytes"]:
                raise Refusal("snapshot-limit")
            wanted = {oid: n for oid, n in sizes.items() if n is not None}
            raw = dict(object_batch(repo, "tree", wanted)) if wanted else {}
            children: dict[str, str] = {}
            for path, oid in pending.items():
                if sizes[oid] is None:
                    self.missing_trees.add(path)
                    continue
                _verify(oid, "tree", raw[oid])
                self._directory(path, raw[oid], children)
            pending = children

    @classmethod
    def read(cls, repo: Path, commit: str, tree: str) -> "Catalog":
        catalog = cls(commit, tree)
        catalog._read_trees(repo)
        sizes = object_sizes(repo, "blob", set(catalog.objects.values()))
        total = ts = listing = 0
        for path, oid in catalog.objects.items():
            size = sizes[oid] or 0  # Charge every occupied path, even for repeated objects.
            total += size
            # The native -rlz listing also charges the full prefix at every leaf.
            listing += len(f"{catalog.modes[path]} blob {oid} {size:7d}\t{path}\0")
            if path.endswith(SUFFIXES):
                ts += size
        if total > MAX_BYTES or ts > MAX_TS_BYTES or listing > _LIMITS["tree_bytes"]:
            raise Refusal("snapshot-limit")
        wanted = {oid: n for oid, n in sizes.items() if n is not None}
        for oid, data in blobs(repo, wanted):
            _verify(oid, "blob", data)
            if data.startswith(b"version https://git-lfs.github.com/spec/v1"):
                raise Refusal("lfs-pointer")
            catalog.contents[oid] = data
        return catalog


def read_pair(repo: Path, base: str, expected: str, head: str) -> tuple[str, Catalog, Catalog]:
    """The requested base tip is an input even when the compared ancestor is older."""
    _check_store(repo)
    # A commit's verified bytes bind its tree ID even if rev-parse <oid>^{tree}
    # cannot dereference it. Missing commits themselves cannot establish identity.
    wanted = {}
    for oid, size in object_sizes(repo, "commit", {base, expected, head}).items():
        if size is None or size > 1024 * 1024:
            raise Refusal("commit-invalid")
        wanted[oid] = size
    trees = {}
    for oid, raw in object_batch(repo, "commit", wanted):
        _verify(oid, "commit", raw)
        tree = raw[5 : 5 + len(oid)].decode("ascii")
        if (
            not OBJECT_ID.fullmatch(tree)
            or not tree.strip("0")
            or not raw.startswith(f"tree {tree}\n".encode("ascii"))
        ):
            raise Refusal("source-mismatch")
        trees[oid] = tree
    if unique_merge_base(repo, base, head) != expected:
        raise Refusal("merge-base-mismatch")
    before = Catalog.read(repo, expected, trees[expected])
    after = before if expected == head else Catalog.read(repo, head, trees[head])
    return trees[base], before, after
