"""Test two pinned local revisions together without changing the source checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping
from functools import partial
from itertools import chain
from pathlib import Path
from unittest import TextTestResult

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
_HEADING = re.compile(rf"({_METHOD})(?: \.\.\. ?(.*))?")
_SUBTEST = re.compile(rf"  ({_METHOD}) ")
_SUBTEST_END = re.compile(r"(\]|\)) \.\.\. (ERROR|FAIL|skipped .+)$")
_FAILURE = re.compile(rf"(?:ERROR|FAIL): ({_METHOD})")
_COMPLETED = {"ok", "expected failure", "unexpected success"}


def _subtest_status(label: str, description: str | None, lines: Iterator[str]) -> str | None:
    """A message can contain newlines and even another runner's progress."""
    if description is not None:
        # unittest repeats the parent's description after the entire label.
        prefix = description + " ... "
        for line in lines:
            if line.startswith(prefix):
                return line[len(prefix) :]
        return None

    # A message appears in brackets, optionally followed by parameters.
    message = label.startswith("[")
    for line in chain((label,), lines):
        if match := _SUBTEST_END.search(line):
            if message and match[1] == ")" and "] (" not in line[: match.start()]:
                continue
            return match[2]
    return None


def _verbose_records(progress: list[str]) -> Iterator[tuple[bool, str, str]]:
    """Keep descriptions and multiline subtest messages inside their own record."""
    lines = iter(progress)
    description = None
    for line in lines:
        if subtest := _SUBTEST.match(line):
            status = _subtest_status(line[subtest.end() :], description, lines)
            if status is not None:
                yield True, subtest[1], status
        elif heading := _HEADING.fullmatch(line):
            description = None
            result = heading[2]
            if result is None:
                # A method's first docstring line precedes the real status.
                description, delimiter, result = next(lines, "").rpartition(" ... ")
                if not delimiter:
                    continue
            yield False, heading[1], result


def _consistent_progress(records: list[tuple[bool, str, str]], ran: int, skipped: int) -> bool:
    """A quoted progress record in a label cannot raise the runner's own totals."""
    starts = skips = 0
    open_method = None
    for subtest, method, status in records:
        skips += status.startswith("skipped ")
        if subtest or method.startswith(_FIXTURES):
            continue
        # An error or skip may close a method after its indented subtests.
        # A new heading or an explicit success starts a separate invocation.
        if method != open_method or not status or status in _COMPLETED:
            starts += 1
        open_method = method if not status else None
    return starts <= ran and skips <= skipped


def _verbose_counts(records: list[tuple[bool, str, str]]) -> tuple[int, int, int]:
    """Count completions, failures and skips that don't consume another method."""
    completed = failed = extra_skips = 0
    failed_parent = None
    saw_skip = False
    for subtest, method, status in records:
        if method.startswith(_FIXTURES):
            extra_skips += status.startswith("skipped ")
        elif status in ("ERROR", "FAIL"):
            # Only an outstanding subtest failure can duplicate a method result.
            # Adjacent method results with the same name are separate selections.
            failed += method != failed_parent
            failed_parent = method if subtest else None
        elif not subtest:
            completed += status in _COMPLETED
            failed_parent = None
            saw_skip = False
        elif status.startswith("skipped "):
            extra_skips += saw_skip
            saw_skip = True
    return completed, failed, extra_skips


def _reported_failures(lines: list[str]) -> int:
    """Quiet and dot modes still print one report for each failing method or part."""
    methods = []
    subtests = set()
    for index, line in enumerate(lines):
        if not index or lines[index - 1] != TextTestResult.separator1:
            continue
        match = _FAILURE.match(line)
        if not match or match[1].startswith(_FIXTURES):
            continue
        if match.end() == len(line):
            methods.append(match[1])
        else:
            subtests.add(match[1])
    return len(methods) + len(subtests.difference(methods))


def _run_sections(lines: list[str]) -> tuple[list[str], list[str]]:
    """Isolate the last run's progress from its tracebacks and earlier runs."""
    start = len(lines)
    while start and not _RAN.fullmatch(lines[start - 1]):
        start -= 1
    end = start
    while end < len(lines) and lines[end] != TextTestResult.separator1:
        end += 1
    return lines[start:end], lines[end:]


def _visible_count(lines: list[str], ran: int, skipped: int, *, failed: bool) -> int:
    """Use the strongest lower bound from the summary and visible outcomes."""
    progress, reports = _run_sections(lines)
    if records := list(_verbose_records(progress)):
        if not _consistent_progress(records, ran, skipped):
            return max(0, ran - skipped)
        completed, failures, extra_skips = _verbose_counts(records)
    else:
        # Dot and verbose progress are mutually exclusive. A complete dot row
        # must account for the skips. F and E can repeat for a single method.
        completed = failures = extra_skips = 0
        for line in progress:
            if line.count("s") == skipped and re.fullmatch(r"[.sEFxu]+", line):
                completed += sum(line.count(marker) for marker in ".xu")
    if failed:
        completed += max(failures, _reported_failures(reports))
    return min(ran, max(ran - skipped + extra_skips, completed))


def _unittest_result(
    lines: list[str], ran: int, outcome: str, code: int, observed: str | None
) -> tuple[int, int]:
    # Python 3.12 can return the no-collection code for a broken fixture.
    if ran == 0 and code == 5 and re.search(r"^FAILED \(.*\berrors=[1-9]", outcome):
        return 0, 1
    match = re.search(r"skipped=(\d+)", outcome)
    if not match:
        return ran, code
    skipped = int(match[1])
    if observed is not None and (counts := re.fullmatch(rf"{ran} {skipped} ({_NUMBER})", observed)):
        return int(counts[1]), code
    count = _visible_count(lines, ran, skipped, failed=outcome.startswith("FAILED"))
    if ran and re.search(r"[(,] *failures=[1-9]", outcome):
        count = max(1, count)
    return count, code


_EXECUTED = {"passed", "failed", "xfailed", "xpassed"}
_EXCLUDED = {"skipped", "deselected"}
_AUXILIARY = {"warning", "warnings", "error", "errors", "rerun", "reruns"}
_DURATION = re.compile(rf"{_SECONDS}(?: \([0-9]+:[0-5][0-9]:[0-5][0-9]\))?")


def _pytest_result(summary: str, code: int) -> tuple[int | None, int] | None:
    """A complete summary can supersede earlier output without supplying a count."""
    results, timed, duration = summary.partition(" in ")
    if timed and not _DURATION.fullmatch(duration):
        return None
    if results == "no tests ran":
        return 0, code
    if code == 5 and timed and re.fullmatch(rf"{_NUMBER} warnings?", results):
        return 0, code
    return _pytest_totals(results, code)


def _pytest_totals(results: str, code: int) -> tuple[int | None, int] | None:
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
    return (count if found else None), code


def _command_result(output: str, exit_code: int, observed: str | None) -> tuple[int | None, int]:
    """Count executed cases from the last recognized summary."""
    outcome = ""
    # unittest splits descriptions on LF only. Unicode separators are user text.
    lines = output.replace("\r\n", "\n").split("\n")
    for index in reversed(range(len(lines))):
        line = lines[index]
        if outcome and (match := _RAN.fullmatch(line)):
            if outcome == "NO TESTS RAN" and match[1] != "0":
                return None, exit_code
            return _unittest_result(lines[:index], int(match[1]), outcome, exit_code, observed)
        if line.strip():
            outcome = line if _RESULT.fullmatch(line) else ""
        result = _pytest_result(line.strip("= "), exit_code)
        if result is not None:
            return result
    return None, exit_code


def _outcome(count: int | None, code: int) -> tuple[str, int]:
    if count == 0 and code in (0, 5):
        return "zero_tests", 3
    if code:
        return "failed", 1
    if count is None:
        return "unknown_count", 4
    return "passed", 0


def _run_command(
    work: Path, command: list[str], caller: Mapping[str, str]
) -> tuple[dict[str, object], int]:
    observer = _install_observer(work.parent)
    env = _command_environment(caller, observer)
    output, code = _capture_command(work, command, env)
    observed = _observed_counts(observer)
    return _command_report(output, code, observed)


def _git_environment(caller: Mapping[str, str]) -> dict[str, str]:
    env = {key: value for key, value in caller.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")
    return env


def _command_environment(caller: Mapping[str, str], observer: Path) -> dict[str, str]:
    """Keep caller configuration, but do not redirect Git out of the clone."""
    locations = {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
    env = {key: value for key, value in caller.items() if key not in locations}
    search = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(observer) + (os.pathsep + search if search else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _install_observer(directory: Path) -> Path:
    observer = directory / "observer"
    observer.mkdir()
    (observer / "sitecustomize.py").write_text(_UNITTEST_OBSERVER, encoding="utf-8")
    return observer


def _observed_counts(observer: Path) -> str | None:
    try:
        return (observer / "counts").read_text(encoding="ascii", errors="replace")
    except FileNotFoundError:
        # Only a standard unittest run with skips produces an observation.
        return None


def _capture_command(work: Path, command: list[str], env: dict[str, str]) -> tuple[str, int]:
    result = subprocess.run(
        command,
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output = result.stdout.decode(errors="replace")
    print(output, file=sys.stderr, end="")
    return output, result.returncode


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
        git(
            work,
            "-c",
            "user.name=Check",
            "-c",
            "user.email=check@example.invalid",
            "merge",
            "--no-commit",
            "--no-ff",
            head,
        )
    except subprocess.CalledProcessError as error:
        # A conflict message can contain raw filename bytes in any locale.
        sys.stderr.buffer.write(error.stdout)
        raise _merge_failure(error, git(work, "ls-files", "-u")) from None


def _git(env: dict[str, str], directory: Path, *argv: str) -> str:
    result = subprocess.run(
        ["git", *argv], cwd=directory, env=env, stdout=subprocess.PIPE, check=True
    )
    return result.stdout.decode(errors="backslashreplace").strip()


def _command_report(
    output: str, raw_code: int, observed: str | None
) -> tuple[dict[str, object], int]:
    count, code = _command_result(output, raw_code, observed)
    status, checker_code = _outcome(count, code)
    fields: dict[str, object] = dict(count=count, exit_code=code, status=status)
    if code != raw_code:
        fields["raw_exit_code"] = raw_code
    return fields, checker_code


def main() -> int:
    args = _arguments()
    caller = os.environ.copy()
    env = _git_environment(caller)

    report: dict[str, object] = dict(
        base=None,
        head=None,
        merged_tree=None,
        command=args.command,
        count=None,
        exit_code=None,
        status="error",
    )
    try:
        repo = args.repo.resolve(strict=True)
        resolve = partial(_git, env, repo, "rev-parse", "--verify", "--end-of-options")
        report["base"] = base = resolve(args.base + "^{commit}")
        report["head"] = head = resolve(args.head + "^{commit}")
        with tempfile.TemporaryDirectory(prefix="integrated-") as tmp:
            work = Path(tmp) / "clone"
            report["merged_tree"] = _merge(repo, work, base, head, env)
            fields, checker_code = _run_command(work, args.command, caller)
        report.update(fields)
        return checker_code
    except MergeConflict:
        report["status"] = "conflict"
        return 2
    # Path.resolve raises RuntimeError for symlink loops through Python 3.12.
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 5
    finally:
        print(json.dumps(report))


if __name__ == "__main__":
    sys.exit(main())
