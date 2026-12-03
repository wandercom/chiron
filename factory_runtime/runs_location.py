"""Keep run trees out of Spotlight on macOS without moving the configured runs path.

Spotlight skips any directory whose name ends in ``.noindex``. Run trees churn hard (agent
logs, test results, snapshots, gzip passes) and grow into hundreds of thousands of files, so
indexing them keeps ``mds_stores`` and a fleet of ``mdworker`` processes busy for nothing.

On macOS the configured runs path (``.factory/runs``, ``FACTORY_RUNS_DIR``, ``--runs``) is a
symlink to a sibling ``<name>.noindex`` directory that holds the runs. Every reader keeps using
the configured path; only the resolved path changes. Elsewhere nothing changes.

An existing runs directory is moved into place once, at run creation, and only while none of
its runs has a live tmux server. The path it resolved to before the move is recorded in
``MIGRATED_FROM`` so identities derived from a run's old resolved path (its tmux socket name)
still verify; absolute paths recorded under the old location keep resolving through the link.
A runs path that already resolves into a ``.noindex`` directory, an operator's own symlink, or
a name collision with an existing ``<name>.noindex`` is left alone.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import socket
import sys
from pathlib import Path

NOINDEX_SUFFIX = ".noindex"
#: Written once into the ``.noindex`` directory by a migration: the runs path's old resolution.
MIGRATED_FROM = ".factory-migrated-from"
#: ``<target>/.factory/.gitignore`` lines for the runs link and the directory it points to. The
#: link is not a directory to git, so the historical ``runs/`` pattern does not cover it.
IGNORE_LINES = ("runs", "runs.noindex/")


def _notice(message: str) -> None:
    print(f"factory: {message}", file=sys.stderr)


def socket_name(root: Path) -> str:
    """The tmux socket name a run's resolved root is bound to."""
    return "factory-" + hashlib.sha256(str(root).encode()).hexdigest()[:20]


def _identity_roots(root: Path) -> list[Path]:
    """Resolved roots a run's recorded identity may name: its own, then any pre-migration one."""
    roots = [root]
    try:
        legacy = (root.parent / MIGRATED_FROM).read_text(encoding="utf-8").strip()
    except (FileNotFoundError, NotADirectoryError):
        return roots
    if legacy and Path(legacy).is_absolute():
        roots.append(Path(legacy) / root.name)
    return roots


def socket_matches(root: Path, recorded: object) -> bool:
    return isinstance(recorded, str) and any(
        recorded == socket_name(candidate) for candidate in _identity_roots(root)
    )


def _live_run(runs: Path) -> str | None:
    """Name a run whose recorded tmux server still accepts connections, if any."""
    uid = os.getuid()
    for record in runs.glob("*/harness.json"):
        try:
            doc = json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        name, directory = doc.get("tmux_socket"), doc.get("tmux_tmpdir")
        if not isinstance(name, str) or not isinstance(directory, str):
            continue
        path = Path(directory) / f"tmux-{uid}" / name
        if not path.is_socket():
            continue
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.connect(str(path))
        except OSError:
            continue  # A stale socket file: the server is gone.
        finally:
            probe.close()
        return record.parent.name
    return None


def _ignore_link(parent: Path) -> None:
    """Extend a Factory-managed ``.factory/.gitignore`` to cover the link and its target."""
    ignore = parent / ".gitignore"
    if parent.name != ".factory" or ignore.is_symlink() or not ignore.is_file():
        return
    present = ignore.read_text(encoding="utf-8").splitlines()
    if "runs/" not in present:
        return  # Not the ignore file `factory init` writes; the operator owns it.
    missing = [line for line in IGNORE_LINES if line not in present]
    if missing:
        ignore.write_text("\n".join([*present, *missing]) + "\n", encoding="utf-8")


def prepare_runs(runs: Path, *, platform: str | None = None) -> None:
    """Make ``runs`` a link to a sibling ``.noindex`` directory on macOS, migrating once."""
    if (platform or sys.platform) != "darwin":
        return
    if runs.is_symlink():
        return  # Already linked, by this function or by the operator.
    if any(part.endswith(NOINDEX_SUFFIX) for part in runs.resolve().parts):
        return
    target = runs.with_name(runs.name + NOINDEX_SUFFIX)
    runs.parent.mkdir(parents=True, exist_ok=True)
    lock = os.open(runs.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if runs.is_symlink():
            return  # Another process linked it while this one waited.
        if os.path.lexists(target):
            if runs.exists():
                _notice(f"not moving {runs} out of Spotlight: {target} already exists")
                return
        elif runs.exists():
            if not runs.is_dir():
                return
            live = _live_run(runs)
            if live is not None:
                _notice(f"not moving {runs} out of Spotlight yet: run {live} is live")
                return
            legacy = runs.resolve()
            os.rename(runs, target)
            descriptor = os.open(target / MIGRATED_FROM,
                                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(f"{legacy}\n")
            _notice(f"moved {runs} to {target.name} so Spotlight skips it; {runs} links there")
        else:
            target.mkdir(mode=0o700)
        os.symlink(target.name, runs)
        _ignore_link(runs.parent)
    finally:
        os.close(lock)
