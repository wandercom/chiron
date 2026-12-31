"""Test two pinned local revisions together without changing the source checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial
from itertools import chain
from pathlib import Path
from unittest import TextTestResult

# Even verbose unittest hides successful subtests. Use the runner's default
# result factory so a caller-supplied result class keeps its own callbacks.
_UNITTEST_OBSERVER = """\
import sys
import unittest
from pathlib import Path


class ObservedResult(unittest.TextTestResult):
    _active = None
    _finished = _executed = 0

    def _outcomes(self):
        # An enclosing failure after a skip never reaches addSubTest.
        return sum(
            map(len, (self.failures, self.errors, self.expectedFailures, self.unexpectedSuccesses))
        )

    def startTest(self, test):
        super().startTest(test)
        self._active = test
        self._skips = len(self.skipped)
        self._before = self._outcomes()
        self._ran_part = False

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        self._ran_part = True

    def stopTest(self, test):
        super().stopTest(test)
        if self._active is test:
            self._finished += 1
            if (
                self._ran_part
                or len(self.skipped) == self._skips
                or self._outcomes() > self._before
            ):
                self._executed += 1
        self._active = None

    def stopTestRun(self):
        super().stopTestRun()
        if self.skipped and self._finished == self.testsRun:
            try:
                Path(__file__).with_name("counts").write_text(
                    f"{self.testsRun} {len(self.skipped)} {self._executed}", encoding="ascii"
                )
            except OSError as error:
                print(f"Could not record unittest counts: {error}", file=sys.stderr)


unittest.TextTestRunner.resultclass = ObservedResult
"""


# Bound decimal fields before conversion, including numbers from wrappers.
_NUMBER = r"[0-9]{1,18}"
_SECONDS = r"[0-9]+(?:\.[0-9]+)?s"
_RAN = re.compile(rf"Ran ({_NUMBER}) tests? in {_SECONDS}")
_DETAIL = rf"(?:skipped|failures|errors|expected failures|unexpected successes)={_NUMBER}"
_RESULT = re.compile(rf"NO TESTS RAN|(?:OK|FAILED)(?: \({_DETAIL}(?:, {_DETAIL})*\))?")
_FIXTURES = {"setUpClass", "tearDownClass", "setUpModule", "tearDownModule"}
_SUBTEST_END = re.compile(r"(\]|\)) \.\.\. (ERROR|FAIL|skipped .+)$")
_FAILURE = re.compile(r"(?:ERROR|FAIL): ([^()]+ \([^)]+\))")
_COMPLETED = {"ok", "expected failure", "unexpected success"}
_FAILED = {"ERROR", "FAIL"}


def _is_fixture(heading: str) -> bool:
    # TestCase repeats the selected method in its qualified name. A fixture
    # names only its owning module or class, even if the short names coincide.
    name, _, owner = heading.partition(" (")
    return name in _FIXTURES and not owner.endswith(f".{name})")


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


@dataclass
class _Heading:
    name: str
    status: str
    description: str | None
    parts: list[str] = field(default_factory=list)

    @property
    def skips(self) -> int:
        return sum(s.startswith("skipped ") for s in chain((self.status,), self.parts))

    @property
    def failed(self) -> bool:
        return self.status in _FAILED or any(s in _FAILED for s in self.parts)

    def can_close(self, previous: _Heading) -> bool:
        """After indented subtests, unittest repeats the heading for an outer error or skip."""
        return (
            bool(previous.parts)
            and self.name == previous.name
            and (self.status in _FAILED or self.status.startswith("skipped "))
        )


def _read_heading(line: str, lines: Iterator[str]) -> _Heading | None:
    # Generated method names can themselves contain spaces and parentheses.
    name, marker, status = line.partition(") ...")
    if " (" not in name:
        return None
    if marker:
        return _Heading(name + ")", status.removeprefix(" "), None)
    if not line.endswith(")"):
        return None
    # A method's first docstring line precedes the real status.
    description, delimiter, status = next(lines, "").rpartition(" ... ")
    return _Heading(line, status, description) if delimiter else None


@dataclass
class _Progress:
    headings: list[_Heading] = field(default_factory=list)
    last_row: str = ""
    reports: list[str] = field(default_factory=list)

    def read_row(self, line: str, lines: Iterator[str]) -> None:
        self.last_row = line
        if self.headings and line.startswith(prefix := f"  {self.headings[-1].name} "):
            parent = self.headings[-1]
            status = _subtest_status(line[len(prefix) :], parent.description, lines)
            if status is not None:
                parent.parts.append(status)
        elif heading := _read_heading(line, lines):
            self.headings.append(heading)


def _read_progress(lines: list[str]) -> _Progress:
    """Consume entire labels before looking for run boundaries or tracebacks."""
    run = _Progress()
    stream = iter(lines)
    for line in stream:
        if _RAN.fullmatch(line):
            run = _Progress()
        elif run.reports or line == TextTestResult.separator1:
            run.reports.append(line)
        elif line and line != TextTestResult.separator2 and not _RESULT.fullmatch(line):
            run.read_row(line, stream)
    return run


def _verbose_count(run: _Progress, ran: int, skipped: int, failed: bool) -> int:
    """Use the runner's invocation total to disambiguate adjacent identical headings."""
    methods = [h for h in run.headings if not _is_fixture(h.name)]
    skips = sum(h.skips for h in run.headings)
    excess = max(0, len(methods) - ran)
    closures = [
        (methods[i - 1], method)
        for i, method in enumerate(methods)
        if i and method.can_close(methods[i - 1])
    ]
    if excess > len(closures) or skips > skipped:
        return max(0, ran - skipped)

    # Only excess headings can repeat a failure from the same invocation.
    completed = sum(h.status in _COMPLETED for h in methods)
    if failed:
        duplicates = sum(a.failed and b.failed for a, b in closures)
        failures = sum(h.failed for h in methods) - min(excess, duplicates)
        completed += max(failures, _reported_failures(run.reports))
    # Older runners omit the method suffix, making fixture names ambiguous.
    # Only credit extra skips when all invocations are accounted for.
    extra_skips = skips - sum(bool(h.skips) for h in methods) if len(methods) >= ran else 0
    return min(ran, max(ran - skipped + extra_skips, completed))


def _reported_failures(lines: list[str]) -> int:
    """Tracebacks can name failures even when progress omits the method."""
    methods = []
    subtests = set()
    for index, line in enumerate(lines):
        if not index or lines[index - 1] != TextTestResult.separator1:
            continue
        match = _FAILURE.match(line)
        if not match or _is_fixture(match[1]):
            continue
        if match.end() == len(line):
            methods.append(match[1])
        else:
            subtests.add(match[1])
    return len(methods) + len(subtests.difference(methods))


def _visible_count(lines: list[str], ran: int, skipped: int, *, failed: bool) -> int:
    """Use the strongest lower bound from the summary and visible outcomes."""
    run = _read_progress(lines)
    if run.headings:
        return _verbose_count(run, ran, skipped, failed)
    # Only the final compact row before the reports can be runner progress.
    row = run.last_row
    completed = 0
    if row.count("s") == skipped and re.fullmatch(r"[.sEFxu]+", row):
        completed = sum(row.count(marker) for marker in ".xu")
    if failed:
        completed += _reported_failures(run.reports)
    return min(ran, max(ran - skipped, completed))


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
# Pytest 9 includes failed and skipped subtests in the ordinary totals.
_PYTEST_LABELS = {
    "PASSED": "passed",
    "FAILED": "failed",
    "SKIPPED": "skipped",
    "XFAIL": "xfailed",
    "XPASS": "xpassed",
    "SUBPASSED": "subtests passed",
    "SUBFAILED": "failed",
    "SUBSKIPPED": "skipped",
    "SUBXFAIL": "xfailed",
}
# Serial runs prefix outcomes with the node ID. With distributed workers,
# the prefix is a worker ID and a changing progress indicator.
_PYTEST_ROW = re.compile(
    rf"(\S.*?)(?: \[ *[0-9]+(?:%|/[0-9]+)\])? ({'|'.join(_PYTEST_LABELS)})(?=$|[ (\[])"
)


def _pytest_summary(summary: str, code: int) -> Counter[str] | None:
    """A complete summary can supersede earlier output without supplying a count."""
    results, timed, duration = summary.partition(" in ")
    if timed and not _DURATION.fullmatch(duration):
        return None
    if results == "no tests ran":
        return Counter(passed=0)
    if code == 5 and timed and re.fullmatch(rf"{_NUMBER} warnings?", results):
        return Counter(passed=0)
    return _pytest_totals(results)


def _pytest_totals(results: str) -> Counter[str] | None:
    totals: Counter[str] = Counter()
    for item in results.split(", "):
        number, _, label = item.partition(" ")
        if not re.fullmatch(_NUMBER, number):
            return None
        if label not in _EXECUTED | _EXCLUDED | _AUXILIARY and not re.fullmatch(
            r"subtests? (?:passed|failed|skipped|xfailed|xpassed)", label
        ):
            return None
        totals[label.replace("subtest ", "subtests ")] += int(number)
    return totals


def _pytest_rows(lines: list[str]) -> Iterator[tuple[str, str]]:
    """Keep progress for the last summary, excluding earlier runs and wrapper counts."""
    rows = []
    for line in reversed(lines):
        text = line.strip("= ")
        if (
            text == "test session starts"
            or _RESULT.fullmatch(line)
            or _pytest_summary(text, 0) is not None
        ):
            break
        if "::" in line and (row := _PYTEST_ROW.match(line)):
            rows.append((row[1], row[2]))
    return reversed(rows)


def _pytest_method_ran(status: str, parts: set[str]) -> bool:
    # A passing parent is also printed when all its subtests skipped.
    if status == "SKIPPED":
        return bool(parts - {"SUBSKIPPED"})
    return status != "PASSED" or parts != {"SUBSKIPPED"}


def _pytest_count(lines: list[str], totals: Counter[str]) -> int | None:
    if not totals.keys() & (_EXECUTED | _EXCLUDED):
        return None
    count = sum(totals[label] for label in _EXECUTED)
    if not (totals["skipped"] or totals["failed"] or totals["xfailed"]):
        return count

    pending: dict[str, set[str]] = defaultdict(set)
    seen: Counter[str] = Counter()
    executed = 0
    for node, status in _pytest_rows(lines):
        seen[_PYTEST_LABELS[status]] += 1
        if status.startswith("SUB"):
            pending[node].add(status)
        else:
            executed += _pytest_method_ran(status, pending.pop(node, set()))
    # Collection skips have no method row. Every execution, including
    # successful parts, must be visible before we can infer skip-only parents.
    if pending or seen["skipped"] > totals["skipped"]:
        return count
    if any(seen[label] != totals[label] for label in _EXECUTED | {"subtests passed"}):
        return count
    return executed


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
        totals = _pytest_summary(line.strip("= "), exit_code)
        if totals is not None:
            return _pytest_count(lines[:index], totals), exit_code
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
