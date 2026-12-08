#!/usr/bin/env python3
"""Fail before run creation when the required host Kindex runtime is unavailable.

The lanes cannot install their own memory runtime: the launcher must pass the same
working kindex-lite installation that lane_kindex later uses to prepare and admit each
author lane. Keeping this check before run_record.create avoids half-initialized runs.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Direct invocations run with ``harness/`` at sys.path[0]. Add this source root explicitly so
# the preflight does not depend on the caller's PYTHONPATH or a developer virtualenv.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from factory_runtime.host_git import HostGitError, run_host_git

MINIMUM_KINDEX = (0, 48, 0)


def _runtime() -> tuple[Path, Path]:
    configured = os.environ.get("FACTORY_KINDEX_LITE_BIN")
    found = configured or shutil.which("kindex-lite")
    if not found:
        raise ValueError(
            "kindex-lite is missing or not executable in the Factory launch environment. "
            "Install Kindex >= 0.48.1 (`pip install 'kindex[mcp,kinbase]>=0.48.1'`) "
            "or set FACTORY_KINDEX_LITE_BIN to that installation's executable."
        )
    lite = Path(found).expanduser()
    if not lite.is_file() or not os.access(lite, os.X_OK):
        raise ValueError(
            f"kindex-lite is missing or not executable at {lite}; reinstall Kindex >= 0.48.1 "
            "or set FACTORY_KINDEX_LITE_BIN to that installation's executable."
        )
    kin = lite.resolve().parent / "kin"
    if not kin.is_file() or not os.access(kin, os.X_OK):
        raise ValueError(f"no executable `kin` beside {lite}; reinstall Kindex >= 0.48.1")
    try:
        result = subprocess.run([str(kin), "--version"], capture_output=True, text=True,
                                check=False, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"cannot read the Kindex version from {kin}: {error}") from error
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", result.stdout)
    if result.returncode or match is None:
        raise ValueError(f"cannot read the Kindex version from {kin}")
    if tuple(map(int, match.groups())) < MINIMUM_KINDEX:
        raise ValueError(
            f"Kindex {match.group(0)} is too old for hosted author lanes; "
            "install >= 0.48.1"
        )
    return lite.resolve(), kin.resolve()


def _validate_repository(value: str) -> None:
    repository = Path(value).resolve(strict=True)
    if not repository.is_dir():
        raise ValueError(f"--repo is not a directory: {repository}")
    try:
        run_host_git(repository, ["rev-parse", "--verify", "HEAD^{commit}"])
        root = Path(run_host_git(repository, ["rev-parse", "--show-toplevel"]).decode().strip())
    except HostGitError as error:
        raise ValueError(str(error)) from error
    if root.resolve() != repository:
        raise ValueError("--repo must name the repository root")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    arguments = parser.parse_args()
    try:
        _validate_repository(arguments.repo)
    except (OSError, ValueError) as error:
        print(f"factory preflight: {error}", file=sys.stderr)
        return 70
    try:
        lite, kin = _runtime()
    except ValueError as error:
        print(f"factory preflight: {error}", file=sys.stderr)
        return 69
    print(f"factory preflight: Kindex runtime ready ({lite}, {kin})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
