"""Test two pinned local revisions together without changing the source checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial
from itertools import chain, pairwise
from pathlib import Path
from types import FrameType
from unittest import TextTestResult

# Even verbose unittest hides successful subtests. Use the runner's default
# result factory so a caller-supplied result class keeps its own callbacks.
_SITECUSTOMIZE = """\
import os
import sys
import unittest
from pathlib import Path


def record_counts(counts):
    try:
        Path(__file__).with_name("counts").write_text(counts, encoding="ascii")
    except OSError as error:
        print(f"Could not record test counts: {error}", file=sys.stderr)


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
            record_counts(f"{self.testsRun} {len(self.skipped)} {self._executed}")


unittest.TextTestRunner.resultclass = ObservedResult


def running_pytest():
    if sys.argv[:1] != ["-m"]:
        return bool(sys.argv) and Path(sys.argv[0]).name in {"pytest", "py.test"}
    args = getattr(sys, "orig_argv", ())
    return "-m" in args and args[args.index("-m") + 1] == "pytest"


# Register only where this directory is importable. An isolated interpreter
# must still be able to launch pytest without the observer.
if running_pytest():
    previous_plugins = os.environ.get("PYTEST_PLUGINS")
    os.environ["PYTEST_PLUGINS"] = "_integrated_pytest" + (
        "," + previous_plugins if previous_plugins else ""
    )
"""

# Pytest can hide subtests and omit [NOTRUN] even in verbose mode when the
# node ID fills a terminal line. Its hooks expose the original outcomes.
_PYTEST_FIELDS = ("passed", "failed", "xfailed", "xpassed", "skipped", "subtests passed")
_PYTEST_OBSERVER = f"""\
import os

import pytest
from sitecustomize import previous_plugins, record_counts

FIELDS = {json.dumps(_PYTEST_FIELDS)}

if previous_plugins is None:
    del os.environ["PYTEST_PLUGINS"]
else:
    os.environ["PYTEST_PLUGINS"] = previous_plugins


def pytest_configure(config):
    config.pluginmanager.register(Results())


class Results:
    def __init__(self):
        self.parts = {{}}
        self.saw_part = False
        self.executed = 0

    def pytest_runtest_logreport(self, report):
        # Setup-only outcomes never reach the call phase. A test can also
        # acquire a no-run mark during setup.
        if report.when != "call":
            return
        reason = getattr(report, "wasxfail", None)
        xfailed = reason is not None and not str(reason).startswith("[NOTRUN]")
        ran = not report.skipped or xfailed
        key = (getattr(report, "worker_id", None), report.nodeid)
        if isinstance(report, getattr(pytest, "SubtestReport", ())):
            self.saw_part = True
            self.parts[key] = self.parts.get(key, False) or ran
        else:
            self.executed += self.parts.pop(key, ran) or report.failed or xfailed

    def pytest_terminal_summary(self, terminalreporter):
        stats = terminalreporter.stats
        if self.parts or stats.get("rerun"):
            return
        if self.saw_part or stats.get("xfailed"):
            totals = " ".join(str(len(stats.get(label, ()))) for label in FIELDS)
            record_counts(f"pytest {{totals}} {{self.executed}}")
"""


# Bound decimal fields before conversion, including numbers from wrappers.
_NUMBER = r"[0-9]{1,18}"
_SECONDS = r"[0-9]+(?:\.[0-9]+)?s"
_RAN = re.compile(rf"Ran ({_NUMBER}) tests? in {_SECONDS}")
_DETAIL = rf"(?:skipped|failures|errors|expected failures|unexpected successes)={_NUMBER}"
_RESULT = re.compile(rf"NO TESTS RAN|(?:OK|FAILED)(?: \({_DETAIL}(?:, {_DETAIL})*\))?")
_FIXTURES = {"setUpClass", "tearDownClass", "setUpModule", "tearDownModule"}
_PART_STATUS = r"ERROR|FAIL|skipped .+"
_SUBTEST_END = re.compile(rf"(\]|\)) \.\.\. ({_PART_STATUS})$")
_MESSAGE_END = re.compile(rf"\](?: \([^=()]*=.*\))?(?: \.\.\. ({_PART_STATUS}))?$")
_DESCRIPTION_STATUS = re.compile(rf".+ \.\.\. (?:{_PART_STATUS})")
# TestCase.__str__ repeats the entire method name, including any parentheses
# introduced by a generator. Older runners only include the owning class.
_FAILURE = re.compile(
    r"(?:ERROR|FAIL): (?P<heading>(?P<method>.+?) \([^()]+?\.(?P=method)\)|[^()]+ \([^)]+\))"
)
_COMPLETED = {"ok", "expected failure", "unexpected success"}
_FAILED = {"ERROR", "FAIL"}


def _is_fixture(heading: str) -> bool:
    # TestCase repeats the selected method in its qualified name. A fixture
    # names only its owning module or class, even if the short names coincide.
    name, _, owner = heading.partition(" (")
    return name in _FIXTURES and not owner.endswith(f".{name})")


def _unittest_rows(lines: list[str]) -> list[str]:
    """Resolve the final closing bracket before interpreting quoted runner output."""
    rows: list[str] = []
    message = None
    for line, following in pairwise(chain(lines, ("",))):
        if line.startswith("  ") and ") [" in line:
            message = len(rows)
        elif message is not None and (end := _MESSAGE_END.search(line)):
            # unittest prints messages verbatim. An earlier "] ... skipped"
            # and even a complete retry transcript can be part of the message.
            if end[1] or _DESCRIPTION_STATUS.fullmatch(following):
                line = rows[message].rpartition(") [")[0] + ") [" + line[end.start() :]
                del rows[message:]
        rows.append(line)
    return rows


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

    @property
    def methods(self) -> list[_Heading]:
        return [h for h in self.headings if not _is_fixture(h.name)]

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
    stream = iter(_unittest_rows(lines))
    for line in stream:
        if _RAN.fullmatch(line):
            run = _Progress()
        elif run.reports or line == TextTestResult.separator1:
            run.reports.append(line)
        elif line and line != TextTestResult.separator2 and not _RESULT.fullmatch(line):
            run.read_row(line, stream)
    return run


def _failed_invocations(
    methods: list[_Heading], closures: list[tuple[_Heading, _Heading]], excess: int
) -> int:
    """Only excess headings can repeat a failure from the same invocation."""
    duplicates = sum(a.failed and b.failed for a, b in closures)
    return sum(h.failed for h in methods) - min(excess, duplicates)


def _verbose_count(run: _Progress, ran: int, skipped: int, failed: bool) -> int:
    """Use the runner's invocation total to disambiguate adjacent identical headings."""
    methods = run.methods
    skips = sum(h.skips for h in run.headings)
    excess = max(0, len(methods) - ran)
    closures = [(a, b) for a, b in pairwise(methods) if b.can_close(a)]
    if excess > len(closures) or skips > skipped:
        return max(0, ran - skipped)
    completed = sum(h.status in _COMPLETED for h in methods)
    if failed:
        failures = _failed_invocations(methods, closures, excess)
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
        if not match or _is_fixture(match["heading"]):
            continue
        if match.end() == len(line):
            methods.append(match["heading"])
        else:
            subtests.add(match["heading"])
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


def _recorded_count(observed: str | None, expected: str, maximum: int) -> int | None:
    """Only trust a complete observation consistent with the final runner totals."""
    if observed and (match := re.fullmatch(rf"{expected} ({_NUMBER})", observed)):
        count = int(match[1])
        if count <= maximum:
            return count
    return None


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
    recorded = _recorded_count(observed, f"{ran} {skipped}", ran)
    if recorded is not None:
        return recorded, code
    count = _visible_count(lines, ran, skipped, failed=outcome.startswith("FAILED"))
    if ran and re.search(r"[(,] *failures=[1-9]", outcome):
        count = max(1, count)
    return count, code


_EXECUTED = {"passed", "failed", "xfailed", "xpassed"}
_EXCLUDED = {"skipped", "deselected"}
_AUXILIARY = {"warning", "warnings", "error", "errors", "rerun", "reruns"}
_DURATION = re.compile(rf"{_SECONDS}(?: \([0-9]+:[0-5][0-9]:[0-5][0-9]\))?")
_COLLECTED = re.compile(
    rf"(?:no tests|(?:{_NUMBER}/)?{_NUMBER} tests?) collected"
    rf"(?: \({_NUMBER} deselected\))?(?:, {_NUMBER} errors?)?"
)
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
_OUTCOMES = "|".join(_PYTEST_LABELS)
# Match the outcome after the complete ID, which can itself contain " PASSED ".
_PYTEST_ROW = re.compile(rf"(?:(\S.*) )?({_OUTCOMES})( *(?:[\[(].*)?)")
_WORKER_ROW = re.compile(rf"(\[[\w.-]+\])(?: \[ *[0-9]+(?:%|/[0-9]+)\])? ({_OUTCOMES})(?=$|[ (\[])")
_REPORT_SECTION = re.compile(
    r"=+ (FAILURES|ERRORS|PASSES|warnings summary|short test summary info) =+"
)
_NOT_RUN = re.compile(r"XFAIL .+::.+ - \[NOTRUN\](?: |$)")


def _pytest_summary(summary: str, code: int) -> Counter[str] | None:
    """A complete summary can supersede earlier output without supplying a count."""
    results, timed, duration = summary.partition(" in ")
    if timed and not _DURATION.fullmatch(duration):
        return None
    if results == "no tests ran" or _COLLECTED.fullmatch(results):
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


def _pytest_row(line: str, following: str) -> tuple[str, str] | None:
    """One parent at a time runs on each worker. A serial run has one stream."""
    if worker := _WORKER_ROW.match(line):
        return worker[1], worker[2]
    row = _PYTEST_ROW.fullmatch(line)
    if not row or (row[1] and "::" not in row[1]):
        return None
    # With -s, a print can finish the line pytest opened with the node ID.
    # The outcome then starts its own line. Long reasons can also wrap.
    reason = row[3].strip() or following.lstrip()
    if row[2] == "XFAIL" and reason.startswith("([NOTRUN]"):
        return "", "NOTRUN"
    return "", row[2]


def _pytest_method_ran(status: str, parts: set[str]) -> bool:
    # A passing parent is also printed when all its subtests skipped.
    if status == "SKIPPED":
        return bool(parts - {"SUBSKIPPED"})
    return status != "PASSED" or parts != {"SUBSKIPPED"}


@dataclass
class _PytestProgress:
    pending: dict[str, set[str]] = field(default_factory=dict)
    seen: Counter[str] = field(default_factory=Counter)
    parents: int = 0
    not_run: int = 0
    summary_not_run: int = 0

    def record(self, stream: str, status: str) -> None:
        if status == "NOTRUN":
            self.not_run += 1
            status = "XFAIL"
        self.seen[_PYTEST_LABELS[status]] += 1
        if status.startswith("SUB"):
            self.pending.setdefault(stream, set()).add(status)
        else:
            self.parents += _pytest_method_ran(status, self.pending.pop(stream, set()))

    def complete(self, totals: Counter[str]) -> bool:
        # Collection skips have no method row. Successful parts must all be
        # visible before a parent can be classified as skip-only.
        if self.pending or self.seen["skipped"] > totals["skipped"]:
            return False
        return all(self.seen[k] == totals[k] for k in _EXECUTED | {"subtests passed"})

    def boundary(self, line: str, section: str) -> bool:
        # A summary inside an unfinished part is label text. Tracebacks and
        # short reports can quote that label again, before the timed footer.
        text = line.strip("= ")
        if text == "test session starts":
            return True
        if self.pending or (section and " in " not in text):
            return False
        return bool(_RESULT.fullmatch(line) or _pytest_summary(text, 0))


def _pytest_progress(lines: list[str]) -> _PytestProgress:
    """Read progress in order, before tracebacks repeat multiline labels."""
    run = _PytestProgress()
    section = ""
    for line, following in pairwise(chain(lines, ("",))):
        if run.boundary(line, section):
            run = _PytestProgress()
            section = ""
        elif heading := _REPORT_SECTION.fullmatch(line):
            section = heading[1]
        elif section:
            if section == "short test summary info" and _NOT_RUN.match(line):
                run.summary_not_run += 1
        elif row := _pytest_row(line, following):
            run.record(*row)
    return run


def _pytest_count(lines: list[str], totals: Counter[str], observed: str | None) -> int | None:
    if not totals.keys() & (_EXECUTED | _EXCLUDED):
        return None
    count = sum(totals[label] for label in _EXECUTED)
    expected = " ".join(str(totals[k]) for k in _PYTEST_FIELDS)
    recorded = _recorded_count(observed, f"pytest {expected}", count + totals["skipped"])
    if recorded is not None:
        return recorded
    if not (totals["skipped"] or totals["failed"] or totals["xfailed"]):
        return count
    run = _pytest_progress(lines)
    if run.complete(totals):
        count = run.parents
    # -rx can repeat the progress reason, or be its only untruncated copy.
    not_run = max(run.not_run, run.summary_not_run)
    return count - min(count, totals["xfailed"], not_run)


def _pytest_collection(command: list[str]) -> bool:
    """Direct pytest collection can suppress its entire footer with -qq."""
    program = Path(command[0]).name
    args = command[1:]
    if "--" in args:
        args = args[: args.index("--")]
    if not {"--co", "--collect-only", "--collectonly"}.intersection(args):
        return False
    if program in {"pytest", "py.test"}:
        return True
    if "-m" not in args or not program.startswith(("python", "pypy")):
        return False
    module = args.index("-m") + 1
    return args[module : module + 1] == ["pytest"]


def _command_result(
    output: str, exit_code: int, observed: str | None, command: list[str]
) -> tuple[int | None, int]:
    """Count executed cases from the last recognized summary."""
    if _pytest_collection(command):
        return 0, exit_code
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
            return _pytest_count(lines[:index], totals, observed), exit_code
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
    return _command_report(output, code, observed, command)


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
    (observer / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    (observer / "_integrated_pytest.py").write_text(_PYTEST_OBSERVER, encoding="utf-8")
    return observer


def _observed_counts(observer: Path) -> str | None:
    try:
        return (observer / "counts").read_text(encoding="ascii", errors="replace")
    except FileNotFoundError:
        # Plain commands and runners without relevant outcomes need no file.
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
    output: str, raw_code: int, observed: str | None, command: list[str]
) -> tuple[dict[str, object], int]:
    count, code = _command_result(output, raw_code, observed, command)
    status, checker_code = _outcome(count, code)
    fields: dict[str, object] = dict(count=count, exit_code=code, status=status)
    if code != raw_code:
        fields["raw_exit_code"] = raw_code
    return fields, checker_code


def _cancel(signum: int, _frame: FrameType | None) -> None:
    # Raising unwinds subprocess.run (stop and reap the child) and then the
    # TemporaryDirectory. A second cancellation must not interrupt cleanup.
    signal.signal(signum, signal.SIG_IGN)
    raise RuntimeError(f"Integrated check cancelled by {signal.Signals(signum).name}")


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
    signal.signal(signal.SIGTERM, _cancel)
    sys.exit(main())
