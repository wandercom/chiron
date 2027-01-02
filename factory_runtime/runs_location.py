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

Git sees the link as a file, so a ``runs/`` ignore line does not cover it. Factory adds both names
to the clone's ``.git/info/exclude``, which is never committed, instead of editing a tracked file.
"""

from __future__ import annotations

import fcntl
import os
import re
import stat
import sys
from pathlib import Path

from factory_runtime.host_git import HostGitError, run_host_git

NOINDEX_SUFFIX = ".noindex"


def _ignore_lines(name: str) -> tuple[str, str]:
    """Ignore lines for a runs link called ``name`` and the directory behind it.

    The link is not a directory to git, so the historical ``<name>/`` pattern does not cover it.
    """
    return name, f"{name}{NOINDEX_SUFFIX}/"


#: The lines for the default ``.factory/runs``, which `factory init` writes.
IGNORE_LINES = _ignore_lines("runs")


def _notice(message: str) -> None:
    print(f"factory: {message}", file=sys.stderr)


def _ignore_link(runs: Path) -> None:
    """Keep the link and its target out of ``git status`` in the clone that holds them, if any."""
    try:
        prefix, git_dir = os.fsdecode(run_host_git(runs.parent, [
            "rev-parse", "--path-format=absolute", "--show-prefix", "--git-common-dir",
        ])).splitlines()
    except (HostGitError, ValueError) as exc:  # ValueError: a path with a line break in it.
        if "not a git repository" not in str(exc):
            _notice(f"could not tell git to ignore {runs} and {runs.name}{NOINDEX_SUFFIX}: {exc}")
        return
    wanted = ["/" + re.sub(r"([\\*?\[\]])", r"\\\1", prefix + line)
              for line in _ignore_lines(runs.name)]
    exclude = Path(git_dir) / "info" / "exclude"
    try:
        # An agent may have written .git, so never follow a link or block on a pipe there.
        if exclude.parent.is_symlink():
            raise OSError("info is a symlink")
        exclude.parent.mkdir(exist_ok=True)
        fd = os.open(exclude, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o644)
        with os.fdopen(fd, "r+b", buffering=0) as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("not a regular file")
            present = stream.read()
            missing = [line for line in wanted if os.fsencode(line) not in present.splitlines()]
            if missing:
                start = "" if not present or present.endswith(b"\n") else "\n"
                stream.write(os.fsencode(start + "\n".join(missing) + "\n"))
    except OSError as exc:
        _notice(f"could not add {' and '.join(wanted)} to {exclude}: {exc}")


def _blocker(runs: Path) -> str | None:
    """Name an entry that keeps ``runs`` where it is: anything but a plain file."""
    for entry in sorted(runs.iterdir()):
        if entry.is_symlink() or not entry.is_file():
            return entry.name
    return None


def _plan(runs: Path, platform: str | None) -> tuple[Path | None, str | None]:
    """The directory ``runs`` should become a link to, or None and any reason worth a notice."""
    if (platform or sys.platform) != "darwin":
        return None, None
    if runs.is_symlink():
        return None, None  # Already linked, by this function or by the operator.
    if runs.name in ("", ".."):
        return None, None  # ".", ".." or "/": a place, not an entry Factory could replace.
    if any(part.endswith(NOINDEX_SUFFIX) for part in runs.resolve().parts):
        return None, None
    target = runs.with_name(runs.name + NOINDEX_SUFFIX)
    if os.path.lexists(target) and (runs.exists() or target.is_symlink() or not target.is_dir()):
        return None, f"{runs} stays indexed by Spotlight: {target} already exists"
    if runs.exists():
        if not runs.is_dir():
            return None, None
        blocker = _blocker(runs)
        if blocker is not None:
            return None, (f"{runs} stays indexed by Spotlight until it holds no runs "
                          f"({blocker} is still there); it then moves to {target.name}")
    return target, None


def planned_runs(runs: Path, *, platform: str | None = None) -> Path:
    """Where ``runs`` will resolve once `prepare_runs` has run. Changes nothing."""
    target, _ = _plan(runs, platform)
    return (target or runs).resolve()


def original_root(root: Path) -> Path | None:
    """The path a run had before its runs directory became the link that now leads to ``root``."""
    target = root.parent
    if not target.name.endswith(NOINDEX_SUFFIX):
        return None
    runs = target.with_name(target.name.removesuffix(NOINDEX_SUFFIX))
    if runs.is_symlink() and os.readlink(runs) == target.name:
        return runs / root.name
    return None


def prepare_runs(runs: Path, *, platform: str | None = None) -> None:
    """Make ``runs`` a link to a sibling ``.noindex`` directory on macOS, without moving a run."""
    target, notice = _plan(runs, platform)
    if target is None:
        if notice:
            _notice(notice)
        return
    runs.parent.mkdir(parents=True, exist_ok=True)
    lock = os.open(runs.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target, notice = _plan(runs, platform)  # Another process may have acted meanwhile.
        if target is None:
            if notice:
                _notice(notice)
            return
        if runs.exists():
            # Only plain runs-level files (ledgers, archives, locks): nothing is bound to them.
            os.rename(runs, target)
            _notice(f"moved {runs} to {target.name} so Spotlight skips it; {runs} links there")
        elif not target.exists():
            target.mkdir(mode=0o700)
        os.symlink(target.name, runs)
        _ignore_link(runs)
    finally:
        os.close(lock)
