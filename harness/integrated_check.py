"""Test two pinned local revisions together without changing the source checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


# unittest omits successful subtests from even its verbose output. Observe
# result callbacks in the child without changing the supplied command.
_UNITTEST_OBSERVER = """
import unittest
from pathlib import Path

Result = unittest.TextTestResult
start = Result.startTest
subtest = Result.addSubTest
stop = Result.stopTest
finish = Result.stopTestRun

def method_outcomes(result):
    # A failure outside a skipped subtest never reaches addSubTest.
    return sum(map(len, (result.failures, result.errors,
                         result.expectedFailures, result.unexpectedSuccesses)))

def start_test(self, test):
    self._integrated_skips = len(self.skipped)
    self._integrated_outcomes = method_outcomes(self)
    self._integrated_executed = False
    return start(self, test)

def add_subtest(self, test, sub, err):
    self._integrated_executed = True
    return subtest(self, test, sub, err)

def stop_test(self, test):
    if (len(self.skipped) > self._integrated_skips
            and not self._integrated_executed
            and method_outcomes(self) == self._integrated_outcomes):
        self._integrated_empty = getattr(self, '_integrated_empty', 0) + 1
    return stop(self, test)

def finish_run(self):
    if self.skipped:
        count = self.testsRun - getattr(self, '_integrated_empty', 0)
        Path(__file__).with_name('counts').write_text(
            f'{self.testsRun} {len(self.skipped)} {count}')
    return finish(self)

Result.startTest = start_test
Result.addSubTest = add_subtest
Result.stopTest = stop_test
Result.stopTestRun = finish_run
"""


def _extra_skips(lines: list[str], ran: int, skipped: int) -> int:
    """Count skip events beyond one per skipped test method."""
    extra = 0
    completed = 0
    seen_subtest_skip = False
    for line in reversed(lines):
        if line.startswith("Ran "):
            break
        if re.fullmatch(r"[.sEFxu]+", line):
            # Diagnostics can obscure skip markers. Each visible non-skip
            # marker still accounts for a method in the Ran total.
            completed += len(line) - line.count("s")
            if completed >= ran:
                break
        # Older verbose runners omit the header for fixture and repeat skips.
        if line.startswith("skipped ") or re.match(r"setUp(?:Class|Module) \(.+\) \.\.\. skipped ", line):
            extra += 1
        if re.match(r"  .+ \.\.\. skipped ", line):
            if seen_subtest_skip:
                extra += 1
            seen_subtest_skip = True
        elif line and not line.startswith(" "):
            # Verbose unittest indents subtests under each method header.
            seen_subtest_skip = False
    return max(extra, completed + skipped - ran)


def _command_result(output: str, exit_code: int, counts: Path) -> tuple[int | None, int]:
    """Count executed cases from the last recognized summary."""
    skipped = 0
    has_failure = False
    has_error = False
    lines = output.splitlines()
    for index in reversed(range(len(lines))):
        line = lines[index]
        if match := re.fullmatch(r"Ran (\d+) tests? in .+", line):
            ran = int(match[1])
            # Python 3.12 checks testsRun before wasSuccessful(), so a
            # broken fixture can share exit 5 with an empty suite.
            if ran == 0 and has_error and exit_code == 5:
                return 0, 1
            if skipped and counts.is_file():
                total, events, executed = map(int, counts.read_text().split())
                if (total, events) == (ran, skipped):
                    return executed, exit_code
            if skipped:
                skipped = max(0, skipped - _extra_skips(lines[:index], ran, skipped))
            # Multiple failed subtests can belong to one method.
            return max(int(has_failure and ran > 0), ran - skipped), exit_code
        if line.startswith(("OK (", "FAILED (")):
            match = re.search(r"skipped=(\d+)", line)
            skipped = int(match[1]) if match else 0
            has_error = line.startswith("FAILED (") and bool(re.search(r"\berrors=[1-9]", line))
            has_failure = bool(re.search(r"failures=[1-9]", line))
        summary = line.strip("= ")
        if exit_code == 5 and re.fullmatch(r"\d+ warnings? in [\d.]+s.*", summary):
            return 0, exit_code
        if re.fullmatch(r"no tests ran(?: in .+)?", summary):
            return 0, exit_code
        if re.fullmatch(r"\d+ \w+(?:, \d+ \w+)*(?: in [\d.]+s.*)?", summary):
            outcomes = re.findall(r"(\d+) (?:passed|failed|xfailed|xpassed)\b", summary)
            if outcomes or "skipped" in summary or "deselected" in summary:
                return sum(map(int, outcomes)), exit_code
    return None, exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.command:
        parser.error("provide a test command")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")

    def git(directory: Path, *argv: str) -> str:
        result = subprocess.run(
            ["git", *argv], cwd=directory, env=env, text=True, stdout=subprocess.PIPE,
            check=True,
        )
        return result.stdout.strip()

    report = dict(
        base=args.base, head=args.head, merged_tree=None, command=args.command,
        count=None, exit_code=None, status="error",
    )
    try:
        repo = args.repo.resolve(strict=True)
        for key, ref in (("base", args.base), ("head", args.head)):
            report[key] = git(repo, "rev-parse", "--verify", "--end-of-options",
                              ref + "^{commit}")
        with tempfile.TemporaryDirectory(prefix="integrated-") as tmp:
            work = Path(tmp) / "clone"
            work.mkdir()
            git(work, "clone", "-q", "--no-local", "--no-checkout", str(repo), ".")
            git(work, "fetch", "-q", "origin", report["base"], report["head"])
            git(work, "remote", "remove", "origin")
            git(work, "checkout", "-q", "--detach", report["base"])
            try:
                git(work, "-c", "user.name=Check", "-c", "user.email=check@example.invalid",
                    "merge", "--no-commit", "--no-ff", report["head"])
            except subprocess.CalledProcessError:
                if git(work, "ls-files", "-u"):
                    report["status"] = "conflict"
                    return 2
                raise
            report["merged_tree"] = git(work, "write-tree")
            observer = Path(tmp) / "observer"
            observer.mkdir()
            (observer / "sitecustomize.py").write_text(_UNITTEST_OBSERVER)
            search = env.get("PYTHONPATH")
            env["PYTHONPATH"] = str(observer) + (os.pathsep + search if search else "")
            result = subprocess.run(
                args.command, cwd=work, env=env, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, errors="replace",
            )
            print(result.stdout, file=sys.stderr, end="")
            count, code = _command_result(
                result.stdout, result.returncode, observer / "counts"
            )
            report.update(count=count, exit_code=code)
            if code != result.returncode:
                report["raw_exit_code"] = result.returncode
            if count == 0 and code in (0, 5):
                report["status"] = "zero_tests"
                return 3
            if code:
                report["status"] = "failed"
                return 1
            if count is None:
                report["status"] = "unknown_count"
                return 4
            report["status"] = "passed"
            return 0
    except (OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 5
    finally:
        print(json.dumps(report))


if __name__ == "__main__":
    sys.exit(main())
