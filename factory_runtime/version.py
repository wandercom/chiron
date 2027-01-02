"""Identify the Factory build, independently of the target repository's revision."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from factory_core import __version__
from factory_runtime import host_git

# What a new run's harness.json calls itself. A run of generation 4 was created with its own
# record of its rules, and of each coordinator start. One of generation 3 was created before
# either was kept; it is still read, reported and archived like any other.
LEGACY_RUN_SCHEMA, RUN_SCHEMA = RUN_SCHEMAS = ("factory-harness/3", "factory-harness/4")


def _stamped_revision(stamp: Path) -> str | None:
    refusal = f"{stamp} must hold one full lowercase Git revision and nothing else"
    try:
        text = stamp.read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as exc:
        raise ValueError(refusal) from exc
    revision = text.removesuffix("\n")
    if not host_git.OBJECT_ID.fullmatch(revision):
        raise ValueError(refusal)
    return revision


def build_identity() -> dict[str, Any]:
    module = Path(__file__).resolve()
    root = module.parents[1]
    result: dict[str, Any] = {
        "name": "Factory", "version": __version__, "revision": None, "dirty": None,
        "harness_schema": RUN_SCHEMA, "python": sys.version.split()[0],
    }
    if not (root / "pyproject.toml").is_file() or not (root / ".git").exists():
        stamped = _stamped_revision(module.with_name("BUILD_REVISION"))
        if stamped is not None:
            result["revision"], result["dirty"] = stamped, False
        return result
    # Its owner can be another account, such as root, and Git then reads it only if told to. This
    # process already runs the code in there, so reading its history trusts nobody new.
    def git(*words: str) -> bytes:
        return host_git.run_host_git(root, ["-c", f"safe.directory={root}", *words])

    try:
        result["revision"] = git("rev-parse", "HEAD").decode().strip()
        result["dirty"] = bool(git(
            "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal"))
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pass  # Installed distributions need not be Git checkouts; unknown is explicit.
    return result


def format_version(*, as_json: bool = False) -> str:
    identity = build_identity()
    if as_json:
        return json.dumps(identity, sort_keys=True)
    revision = identity["revision"] or "revision unknown"
    dirty = " dirty" if identity["dirty"] else ""
    return f"factory {identity['version']} ({revision}{dirty})"
