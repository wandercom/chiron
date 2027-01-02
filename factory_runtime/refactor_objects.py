"""Bind one local ref to a canonical store and re-derive every in-scope object address."""

import os
import re
import stat
from pathlib import Path
from typing import Any

from factory_core.arch_scan import SUFFIXES
from factory_core.manifest import digest_bytes, digest_obj
from factory_core.refactor_policy import Refusal, literal
from factory_runtime.candidate_diff import _algorithm_for_oid, _git_object_id, _tree_object_id
from factory_runtime.git_snapshot import ObjectSnapshot, blobs, inventory
from factory_runtime.host_git import OBJECT_ID, HostGitError, run_host_git
from factory_runtime.state_admission import (
    StateAdmissionError,
    external_parent,
    read_stable_regular_bytes,
)

MAX_FILES = 4096
MAX_BYTES = 16 * 1024 * 1024
MAX_TS_BYTES = 2 * 1024 * 1024
_SHA = re.compile(r"(?:sha256:)?([0-9a-f]{64})")


def pin(value: str | None, reason: str) -> str:
    if not value or not (match := _SHA.fullmatch(value)):
        raise Refusal(reason)
    return "sha256:" + match[1]


def external_bytes(
    repo: Path, path: Path, expected: str, reason: str, *, inside_reason: str | None = None,
) -> bytes:
    """A target-owned path or a link cannot supply its own review inputs."""
    try:
        with external_parent(repo, path.parent) as parent:
            st = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise Refusal(reason)
            data = read_stable_regular_bytes(
                path.name, label="refactor input", max_bytes=131072, dir_fd=parent, expected=st,
            )
            after = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if (
                digest_bytes(data) != expected
                or not os.path.samestat(st, after)
                or st.st_ctime_ns != after.st_ctime_ns
                or after.st_nlink != 1
            ):
                raise Refusal(reason)
            return data
    except StateAdmissionError as exc:
        refusal = inside_reason if inside_reason and exc.code == "INSIDE_REPOSITORY" else reason
        raise Refusal(refusal) from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise Refusal(reason) from exc


def binding(repo: Path, identity: str, ref: str) -> str:
    """No worktree indirection, ambiguous short ref, or reliance on remote configuration."""
    git = repo / ".git" if (repo / ".git").exists() else repo
    if (
        not literal(identity)
        or not literal(ref)
        or not ref.startswith(("refs/heads/", "refs/remotes/", "refs/pull/"))
        or repo.resolve(strict=True) != repo
        or git.is_symlink()
        or not git.is_dir()
        or (git / "objects").is_symlink()
        or not (git / "objects").is_dir()
        or any((git / name).exists() for name in ("shallow", "info/grafts", "commondir"))
    ):
        raise Refusal("repository-invalid")
    run_host_git(repo, ("check-ref-format", ref))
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
    return digest_obj(
        dict(
            repo=identity,
            ref=ref,
            root=str(repo),
            directories=[
                (s.st_dev, s.st_ino) for s in (repo.stat(), git.stat(), (git / "objects").stat())
            ],
        )
    )


def read_head(repo: Path, plan: dict[str, Any]) -> dict[str, Any]:
    ref, identity = plan["ref"], plan["repo"]
    try:
        if binding(repo, identity, ref) != plan["binding"]:
            raise Refusal("stale-head")
        git = repo / ".git" if (repo / ".git").is_dir() else repo
        path = git / ref
        if path.resolve() != path or (git / "packed-refs").is_symlink():
            raise Refusal("stale-head")
        result = run_host_git(repo, ("show-ref", "--verify", "--hash", ref))
    except (OSError, ValueError, RuntimeError) as exc:
        raise Refusal("stale-head") from exc
    if result != (plan["head"] + "\n").encode("ascii"):
        raise Refusal("stale-head")
    return dict(repo=identity, ref=ref, binding=plan["binding"], head=plan["head"])


def address(tree: str, data: bytes) -> str:
    return _git_object_id(_algorithm_for_oid(tree), "blob", data)


def tree_address(tree: str, modes: dict[str, str], objects: dict[str, str]) -> str:
    return _tree_object_id(
        [dict(path=p, git_mode=modes[p], object_id=v) for p, v in objects.items()],
        _algorithm_for_oid(tree),
    )


def inventory_digest(snapshot: ObjectSnapshot) -> str:
    return digest_obj(
        [
            dict(
                path=p,
                mode=snapshot.modes[p],
                blob=oid,
                sha256=digest_bytes(snapshot.contents[oid]),
            )
            for p, oid in sorted(snapshot.objects.items())
        ]
    )


def load_tree(repo: Path, commit: str, tree: str) -> ObjectSnapshot:
    """Bound by occupied path, including repeated blobs, before reading any source bytes."""
    if int(run_host_git(repo, ("cat-file", "-s", commit))) > 1024 * 1024:
        raise Refusal("incomplete-scope")
    raw = run_host_git(repo, ("cat-file", "commit", commit))
    if _git_object_id(_algorithm_for_oid(commit), "commit", raw) != commit or not raw.startswith(
        f"tree {tree}\n".encode("ascii")
    ):
        raise Refusal("source-mismatch")
    modes: dict[str, str] = {}
    entries = inventory(repo, tree, max_bytes=4 * 1024 * 1024, modes=modes)
    if len(entries) > MAX_FILES:
        raise Refusal("incomplete-scope")
    wanted: dict[str, int] = {}
    objects = {}
    total = ts = 0
    names: dict[str, str] = {}
    for path, (oid, size) in entries.items():
        if size is None or not literal(path) or not OBJECT_ID.fullmatch(oid):
            raise Refusal("incomplete-scope")
        parts = path.split("/")
        if len(parts) > 64:
            raise Refusal("incomplete-scope")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            if names.setdefault(prefix.casefold(), prefix) != prefix:
                raise Refusal("incomplete-scope")
        total += size
        if path.endswith(SUFFIXES):
            ts += size
        if total > MAX_BYTES or ts > MAX_TS_BYTES:
            raise Refusal("incomplete-scope")
        objects[path] = oid
        wanted[oid] = size
    if tree_address(tree, modes, objects) != tree:
        raise Refusal("source-mismatch")
    contents = dict(blobs(repo, wanted))
    if contents.keys() != wanted.keys():
        raise HostGitError("incomplete blob read")
    for oid, data in contents.items():
        if address(tree, data) != oid or len(data) != wanted[oid]:
            raise Refusal("source-mismatch")
        if data.startswith(b"version https://git-lfs.github.com/spec/v1"):
            raise Refusal("incomplete-scope")
    return ObjectSnapshot(commit, tree, modes, objects, contents)


def edited(snapshot: ObjectSnapshot, path: str, data: bytes) -> ObjectSnapshot:
    """Predict a tree in memory, retaining only the blobs its paths reference."""
    new_oid = address(snapshot.tree, data)
    objects = {**snapshot.objects, path: new_oid}
    tree = tree_address(snapshot.tree, snapshot.modes, objects)
    contents = {
        oid: data if oid == new_oid else snapshot.contents[oid] for oid in objects.values()
    }
    return ObjectSnapshot(None, tree, snapshot.modes, objects, contents)
