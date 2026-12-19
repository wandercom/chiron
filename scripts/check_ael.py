#!/usr/bin/env python3
"""Run the opt-in AEL static check on a clean, exact Validator candidate."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

VERSION = "ael 0.2.0"


def run(binary: Path, repo: Path, base_ref: str, head_ref: str) -> int:
    """Keep the candidate from silently changing the trusted model or its lock."""

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE, timeout=30
        ).strip()

    def report(status: str, reason: str, code: int) -> int:
        print(json.dumps({"check": "ael_static", "status": status, "reason": reason,
                          "base": base, "head": head}))
        return code

    base = head = None
    try:
        base = git("rev-parse", "--verify", "--end-of-options", base_ref + "^{commit}")
        head = git("rev-parse", "--verify", "--end-of-options", head_ref + "^{commit}")
        if (
            Path(git("rev-parse", "--show-toplevel")).resolve() != repo
            or git("rev-parse", "HEAD") != head
            or git("status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
        ):
            return report("incomplete", "Expected a clean exact-head Validator checkout.", 2)
        if not git("ls-tree", "-r", base, "--", ".ael/kcl.mod") or not git(
            "ls-tree", "-r", base, "--", ".ael/ael.lock"
        ):
            return report("not_configured", "Trusted base has no AEL manifest and lock.", 4)
        if git("diff", "--no-ext-diff", "--name-only", base, head, "--", ".ael/"):
            return report("blocked", "AEL model changed relative to the trusted base.", 3)
        actual = subprocess.check_output(
            [str(binary), "--version"], text=True, stdin=subprocess.DEVNULL, timeout=10
        ).strip()
        if actual != VERSION:
            return report("incomplete", f"Expected {VERSION}; got {actual}.", 2)
        result = subprocess.run(
            [str(binary), "check", "--strict", "--no-daemon", "--base", base, "--root", str(repo)],
            stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr, timeout=120,
            check=False,
        )
        if result.returncode == 0:
            return report("pass", "Static check only; behavior tests not executed.", 0)
        if result.returncode in (1, 3):
            return report(
                "blocked", "AEL reported a static conflict or model change.", result.returncode
            )
        return report("incomplete", f"AEL exited {result.returncode}.", 2)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return report("incomplete", f"Could not complete the static check: {exc}", 2)


def main() -> int:
    """Run the optional Validator command; never install from the candidate."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path, help="Trusted local AEL executable")
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    return run(args.binary.absolute(), args.repo.resolve(), args.base, args.head)


if __name__ == "__main__":
    raise SystemExit(main())
