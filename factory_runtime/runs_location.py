"""Keep run trees out of Spotlight on macOS without moving any run.

Spotlight skips any directory whose name ends in ``.noindex``. Run trees churn hard (agent
logs, test results, snapshots, gzip passes) and grow into hundreds of thousands of files, so
indexing them keeps ``mds_stores`` and a fleet of ``mdworker`` processes busy for nothing.

On macOS the configured runs path (``.factory/runs``, ``FACTORY_RUNS_DIR``, ``--runs``) is a
symlink to a sibling ``<name>.noindex`` directory that holds the runs. Every reader keeps using
the configured path; only the resolved path changes. Elsewhere nothing changes.

A run is never moved. Its resolved root is bound into its tmux socket name, retained prompts,
boundary contract digests and lane records, so a run that moved could not be restarted or
verified. An existing runs directory is therefore left where it is while it holds anything but
plain files, and is swapped for the link once its runs are cleaned up or archived. A runs path
that already resolves into a ``.noindex`` directory, an operator's own symlink, or a name
collision with an existing ``<name>.noindex`` is left alone.
"""

from __future__ import annotations

import fcntl
import os
import sys
from pathlib import Path

NOINDEX_SUFFIX = ".noindex"


def _ignore_lines(name: str) -> tuple[str, str]:
    """``.factory/.gitignore`` lines for a runs link called ``name`` and the directory behind it.

    The link is not a directory to git, so the historical ``<name>/`` pattern does not cover it.
    """
    return name, f"{name}{NOINDEX_SUFFIX}/"


#: The lines for the default ``.factory/runs``, which `factory init` writes.
IGNORE_LINES = _ignore_lines("runs")


def _notice(message: str) -> None:
    print(f"factory: {message}", file=sys.stderr)


def _ignore_link(runs: Path) -> None:
    """Extend a Factory-managed ``.factory/.gitignore`` to cover the link and its target."""
    ignore = runs.parent / ".gitignore"
    if runs.parent.name != ".factory" or ignore.is_symlink() or not ignore.is_file():
        return
    present = ignore.read_text(encoding="utf-8").splitlines()
    if f"{runs.name}/" not in present:
        return  # Not the ignore file `factory init` writes; the operator owns it.
    missing = [line for line in _ignore_lines(runs.name) if line not in present]
    if missing:
        ignore.write_text("\n".join([*present, *missing]) + "\n", encoding="utf-8")


def _blocker(runs: Path) -> str | None:
    """Name an entry that keeps ``runs`` where it is: anything but a plain file."""
    for entry in sorted(runs.iterdir()):
        if entry.is_symlink() or not entry.is_file():
            return entry.name
    return None


def prepare_runs(runs: Path, *, platform: str | None = None) -> None:
    """Make ``runs`` a link to a sibling ``.noindex`` directory on macOS, without moving a run."""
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
        if os.path.lexists(target) and (runs.exists() or target.is_symlink()
                                        or not target.is_dir()):
            _notice(f"{runs} stays indexed by Spotlight: {target} already exists")
            return
        if runs.exists():
            if not runs.is_dir():
                return
            blocker = _blocker(runs)
            if blocker is not None:
                _notice(f"{runs} stays indexed by Spotlight until it holds no runs "
                        f"({blocker} is still there); it then moves to {target.name}")
                return
            # Only plain runs-level files (ledgers, archives, locks): nothing is bound to them.
            os.rename(runs, target)
            _notice(f"moved {runs} to {target.name} so Spotlight skips it; {runs} links there")
        elif not target.exists():
            target.mkdir(mode=0o700)
        os.symlink(target.name, runs)
        _ignore_link(runs)
    finally:
        os.close(lock)
