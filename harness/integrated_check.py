"""Test two pinned local revisions together without changing the source checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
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


# Bound decimal fields before conversion, including numbers from wrappers.
_NUMBER = r"[0-9]{1,18}"
_SECONDS = r"[0-9]+(?:\.[0-9]+)?s"
_RAN = re.compile(rf"Ran ({_NUMBER}) tests? in {_SECONDS}")
_DETAIL = rf"(?:skipped|failures|errors|expected failures|unexpected successes)={_NUMBER}"
_RESULT = re.compile(rf"NO TESTS RAN|(?:OK|FAILED)(?: \({_DETAIL}(?:, {_DETAIL})*\))?")
_FIXTURES = ("setUpClass ", "tearDownClass ", "setUpModule ", "tearDownModule ")
_METHOD = r"\S+ \([^)]+\)"
_DESCRIPTION = re.compile(rf"(?:  )?{_METHOD}")
_VERBOSE = re.compile(rf"(  )?({_METHOD}).* \.\.\.(?: (.*))?")
_FAILURE = re.compile(rf"(?:ERROR|FAIL): ({_METHOD})")


def _progress(lines: list[str]) -> Iterator[str]:
    """Read the last run in order, consuming each docstring with its description."""
    index = len(lines)
    while index and not _RAN.fullmatch(lines[index - 1]):
        index -= 1
    while index < len(lines):
        line = lines[index]
        index += 1
        if " ..." not in line and _DESCRIPTION.match(line):
            if index < len(lines) and " ..." in lines[index]:
                line += " " + lines[index]
                index += 1
        yield line


def _verbose_counts(progress: list[str]) -> tuple[int, int, int]:
    """Count completions, failures and skips that don't consume another method."""
    completed = failed = extra_skips = 0
    parent = failed_parent = None
    saw_skip = False
    for line in progress:
        if not (match := _VERBOSE.fullmatch(line)):
            continue
        indent, method, status = match.groups("")
        if method.startswith(_FIXTURES):
            extra_skips += status.startswith("skipped ")
        elif status in ("ERROR", "FAIL"):
            # A failing subtest and its enclosing method can both report errors.
            failed += failed_parent != method
            failed_parent = method
        elif not indent:
            # Each new invocation starts its own group, even for the same name.
            parent = method
            failed_parent = None
            saw_skip = False
            completed += status in ("ok", "expected failure", "unexpected success")
        elif method == parent and status.startswith("skipped "):
            extra_skips += saw_skip
            saw_skip = True
    return completed, failed, extra_skips


def _visible_count(lines: list[str], ran: int, skipped: int) -> int:
    """Use the strongest lower bound from the summary and visible outcomes."""
    progress = list(_progress(lines))
    completed, failed, extra_skips = _verbose_counts(progress)
    failed_methods = set()
    for line in progress:
        if re.fullmatch(r"[.sEFxu]+", line):
            # F and E may repeat for multiple subtests in one method.
            completed += sum(line.count(marker) for marker in ".xu")
        elif match := _FAILURE.match(line):
            if not match[1].startswith(_FIXTURES):
                failed_methods.add(match[1])

    # Error reports repeat verbose failures but also appear in quiet runs.
    visible = completed + max(failed, len(failed_methods))
    return min(ran, max(ran - skipped + extra_skips, visible))


def _unittest_result(lines: list[str], ran: int, outcome: str, code: int,
                     observed: str) -> tuple[int, int]:
    # Python 3.12 can return the no-collection code for a broken fixture.
    if ran == 0 and code == 5 and re.search(r"^FAILED \(.*\berrors=[1-9]", outcome):
        return 0, 1
    match = re.search(r"skipped=(\d+)", outcome)
    if not match:
        return ran, code
    skipped = int(match[1])
    if counts := re.fullmatch(rf"{ran} {skipped} ({_NUMBER})", observed):
        return int(counts[1]), code
    count = _visible_count(lines, ran, skipped)
    if ran and re.search(r"[(,] *failures=[1-9]", outcome):
        count = max(1, count)
    return count, code


_EXECUTED = {"passed", "failed", "xfailed", "xpassed"}
_EXCLUDED = {"skipped", "deselected"}
_AUXILIARY = {"warning", "warnings", "error", "errors", "rerun", "reruns"}
_DURATION = re.compile(rf"{_SECONDS}(?: \([0-9]+:[0-5][0-9]:[0-5][0-9]\))?")


def _pytest_count(summary: str, code: int) -> int | None:
    results, timed, duration = summary.partition(" in ")
    if timed and not _DURATION.fullmatch(duration):
        return None
    if results == "no tests ran":
        return 0
    if code == 5 and timed and re.fullmatch(rf"{_NUMBER} warnings?", results):
        return 0

    count = 0
    found = False
    for item in results.split(", "):
        number, _, label = item.partition(" ")
        if not re.fullmatch(_NUMBER, number):
            return None
        if label in _EXECUTED:
            count += int(number)
            found = True
        elif label in _EXCLUDED:
            found = True
        elif label not in _AUXILIARY and not re.fullmatch(
            r"subtests? (?:passed|failed|skipped|xfailed|xpassed)", label
        ):
            return None
    return count if found else None


def _command_result(output: str, exit_code: int, observed: str) -> tuple[int | None, int]:
    """Count executed cases from the last recognized summary."""
    outcome = ""
    lines = output.splitlines()
    for index in reversed(range(len(lines))):
        line = lines[index]
        if outcome and (match := _RAN.fullmatch(line)):
            if outcome == "NO TESTS RAN" and match[1] != "0":
                return None, exit_code
            return _unittest_result(lines[:index], int(match[1]), outcome, exit_code, observed)
        if line.strip():
            outcome = line if _RESULT.fullmatch(line) else ""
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


def _run_command(work: Path, command: list[str]) -> tuple[str, int, str]:
    env = os.environ.copy()
    # Keep caller configuration, but do not redirect Git out of the clone.
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        env.pop(key, None)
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
    _merge_head(work, head, env)
    return git(work, "write-tree")


def _merge_failure(error: subprocess.CalledProcessError, unmerged: str) -> Exception:
    return MergeConflict() if unmerged else error


def _merge_head(work: Path, head: str, env: dict[str, str]) -> None:
    git = partial(_git, env)
    try:
        git(work, "-c", "user.name=Check", "-c", "user.email=check@example.invalid",
            "merge", "--no-commit", "--no-ff", head)
    except subprocess.CalledProcessError as error:
        print(error.stdout, file=sys.stderr, end="")
        raise _merge_failure(error, git(work, "ls-files", "-u")) from None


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
            fields, checker_code = _command_report(*_run_command(work, args.command))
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
