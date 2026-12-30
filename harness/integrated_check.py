"""Test two pinned local revisions together without changing the source checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from functools import partial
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


def _visible_count(lines: list[str], ran: int, skipped: int) -> int:
    """Group verbose skip and failure events by their enclosing method."""
    skipped_methods = []
    failed_methods = set()
    fixture_skips = 0
    completed = 0
    for line in reversed(lines):
        if line.startswith("Ran "):
            break
        if re.fullmatch(r"[.sEFxu]+", line):
            # F and E may repeat for multiple subtests in one method.
            completed += sum(line.count(marker) for marker in ".xu")
        elif re.match(r"(?:setUp|tearDown)(?:Class|Module) \(.+\) \.\.\. skipped ", line):
            fixture_skips += 1
        elif line.startswith("skipped "):
            fixture_skips += 1
        elif match := re.match(r"  (\S+ \([^)]+\)).* \.\.\. skipped ", line):
            skipped_methods.append(match[1])
        elif match := re.match(r"(?:ERROR|FAIL): (\S+ \([^)]+\))", line):
            if not match[1].startswith(("setUpClass ", "tearDownClass ", "setUpModule ", "tearDownModule ")):
                failed_methods.add(match[1])

    skip_only = set(skipped_methods) - failed_methods
    unseen = max(0, skipped - fixture_skips - len(skipped_methods))
    return min(ran, max(ran - unseen - len(skip_only), completed + len(failed_methods)))


def _unittest_result(lines: list[str], ran: int, outcome: str, code: int,
                     observed: str) -> tuple[int, int]:
    # Python 3.12 can return the no-collection code for a broken fixture.
    if ran == 0 and code == 5 and re.search(r"^FAILED \(.*\berrors=[1-9]", outcome):
        return 0, 1
    match = re.search(r"skipped=(\d+)", outcome)
    if not match:
        return ran, code
    skipped = int(match[1])
    if observed.startswith(f"{ran} {skipped} "):
        return int(observed.split()[2]), code
    count = _visible_count(lines, ran, skipped)
    if ran and re.search(r"failures=[1-9]", outcome):
        count = max(1, count)
    return count, code


def _pytest_count(summary: str, code: int) -> int | None:
    if code == 5 and re.fullmatch(r"\d+ warnings? in [\d.]+s.*", summary):
        return 0
    if re.fullmatch(r"no tests ran(?: in .+)?", summary):
        return 0
    if re.fullmatch(r"\d+ \w+(?:, \d+ \w+)*(?: in [\d.]+s.*)?", summary):
        outcomes = re.findall(r"(\d+) (?:passed|failed|xfailed|xpassed)\b", summary)
        if outcomes or "skipped" in summary or "deselected" in summary:
            return sum(map(int, outcomes))
    return None


def _command_result(output: str, exit_code: int, observed: str) -> tuple[int | None, int]:
    """Count executed cases from the last recognized summary."""
    outcome = ""
    lines = output.splitlines()
    for index in reversed(range(len(lines))):
        line = lines[index]
        if match := re.fullmatch(r"Ran (\d+) tests? in .+", line):
            return _unittest_result(lines[:index], int(match[1]), outcome, exit_code, observed)
        if line.startswith(("OK (", "FAILED (")):
            outcome = line
        count = _pytest_count(line.strip("= "), exit_code)
        if count is not None:
            return count, exit_code
    return None, exit_code


def _outcome(count: int | None, code: int) -> tuple[str, int]:
    if count == 0 and code in (0, 5):
        return "zero_tests", 3
    if code:
        return "failed", 1
    if count is None:
        return "unknown_count", 4
    return "passed", 0


def _run_command(work: Path, command: list[str], env: dict[str, str]) -> tuple[str, int, str]:
    observer = work.parent / "observer"
    observer.mkdir()
    (observer / "sitecustomize.py").write_text(_UNITTEST_OBSERVER)
    search = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(observer) + (os.pathsep + search if search else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        command, cwd=work, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, errors="replace",
    )
    print(result.stdout, file=sys.stderr, end="")
    counts = observer / "counts"
    return result.stdout, result.returncode, counts.read_text() if counts.is_file() else ""


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.command:
        parser.error("provide a test command")
    return args


class MergeConflict(Exception):
    """Git left unresolved index entries in the temporary clone."""


def _merge(repo: Path, work: Path, base: str, head: str, env: dict[str, str]) -> str:
    git = partial(_git, env)
    work.mkdir()
    git(work, "clone", "-q", "--no-local", "--no-checkout", str(repo), ".")
    git(work, "fetch", "-q", "origin", base, head)
    git(work, "remote", "remove", "origin")
    git(work, "checkout", "-q", "--detach", base)
    try:
        git(work, "-c", "user.name=Check", "-c", "user.email=check@example.invalid",
            "merge", "--no-commit", "--no-ff", head)
    except subprocess.CalledProcessError as error:
        if error.stdout:
            print(error.stdout, file=sys.stderr, end="")
        if git(work, "ls-files", "-u"):
            raise MergeConflict from error
        raise
    return git(work, "write-tree")


def _git(env: dict[str, str], directory: Path, *argv: str) -> str:
    result = subprocess.run(
        ["git", *argv], cwd=directory, env=env, text=True, stdout=subprocess.PIPE,
        check=True,
    )
    return result.stdout.strip()


def _command_report(output: str, raw_code: int, observed: str) -> tuple[dict[str, object], int]:
    count, code = _command_result(output, raw_code, observed)
    status, checker_code = _outcome(count, code)
    fields: dict[str, object] = dict(count=count, exit_code=code, status=status)
    if code != raw_code:
        fields["raw_exit_code"] = raw_code
    return fields, checker_code


def main() -> int:
    args = _arguments()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")

    report: dict[str, object] = dict(
        base=None, head=None, merged_tree=None, command=args.command,
        count=None, exit_code=None, status="error",
    )
    try:
        repo = args.repo.resolve(strict=True)
        resolve = partial(_git, env, repo, "rev-parse", "--verify", "--end-of-options")
        report["base"] = base = resolve(args.base + "^{commit}")
        report["head"] = head = resolve(args.head + "^{commit}")
        with tempfile.TemporaryDirectory(prefix="integrated-") as tmp:
            work = Path(tmp) / "clone"
            report["merged_tree"] = _merge(repo, work, base, head, env)
            fields, checker_code = _command_report(*_run_command(work, args.command, env))
        report.update(fields)
        return checker_code
    except MergeConflict:
        report["status"] = "conflict"
        return 2
    except (OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 5
    finally:
        print(json.dumps(report))


if __name__ == "__main__":
    sys.exit(main())
