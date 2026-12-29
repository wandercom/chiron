"""Decide from one exact commit alone whether it passes the checks that its owner asks for.

What must run is in the owner's settings. What the branch says about its own tests decides
nothing: a commit that touches the files named there as test configuration, or a test that was
there before, is held for a person instead of judged by the new rules. A job that reports its
tests is also run on the commit the change started from. Every test that passed there has to
pass here, so one that is gone, renamed, skipped or left out of the selection is noticed.

The code under test shares a process with its own test runner, so code that sets out to forge a
result can. This finds honest failures, and changes to what is checked. It isn't a code review."""

import contextlib
import fnmatch
import json
import os
import stat
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any
from xml.etree import ElementTree

from factory_runtime.host_git import (
    HostGitError,
    materialize_commit,
    run_host_git,
    run_host_git_bounded,
)
from harness.commit_validator_sandbox import Folder, Sandbox
from harness.keeper_source import save

REPORT = "{report}"
MAX_REPORT = 16 * 1024 * 1024
MAX_NAME = 1000
MAX_LISTING = 64 * 1024 * 1024
MAX_FILES = 1_000_000
MAX_BYTES = 2 * 1024**3
FETCH_SECONDS = 1800
SHOWN = 20
PASSED = "passed"
# Python runs one of these in place of the source beside it, and nobody can read it in a review.
COMPILED = ("*.pyc",)


@dataclass(frozen=True)
class Job:
    name: str
    command: tuple[str, ...]
    seconds: int

    @property
    def reports(self) -> bool:
        return any(REPORT in word for word in self.command)


@dataclass(frozen=True)
class Repo:
    """What the owner of a repository asks of every commit. None of it is read from a branch."""

    remote: str
    base: str
    protected: tuple[str, ...]
    tests: tuple[str, ...]
    jobs: tuple[Job, ...]
    readable: tuple[Path, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)

    @property
    def digest(self) -> str:
        return digest(asdict(self))

    @property
    def sandbox(self) -> Sandbox:
        return Sandbox(self.readable, self.environment)

    @property
    def programs(self) -> list[Path]:
        """What a job starts, where its command names it by path."""
        return [Path(job.command[0]) for job in self.jobs if job.command[0].startswith("/")]

    @property
    def folders(self) -> list[Path]:
        """The folders of this machine that decide a job's result besides the commit."""
        remote = self.remote.removeprefix("file://")
        places = [entry for entry in (*self.sandbox.path.split(":"), remote)
                  if entry.startswith("/")]
        return [*self.readable, *map(Path, places)]


@dataclass(frozen=True)
class Verdict:
    """What became of one commit. Only ``passed`` ever becomes a receipt."""

    state: str
    reason: str
    jobs: tuple[dict[str, str], ...] = ()
    detail: tuple[str, ...] = ()
    base: str | None = None

    @property
    def passed(self) -> bool:
        return (self.state == PASSED and bool(self.jobs)
                and all(job["result"] == PASSED for job in self.jobs))


class Held(Exception):
    """The commit can't be judged here. That is a person's to look at, and never a pass."""

    def __init__(self, reason: str, detail: Sequence[str] = ()) -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, tuple(detail[:SHOWN])


class FetchFailed(Exception):
    """The repository did not answer, so nothing is known about the commit. Ask again later."""


def digest(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def judge(repo: Repo, commit: str, home: Path, logs: Path) -> Verdict:
    """Fetch the commit, check what it changes, and run every job on a fresh checkout of it."""
    base = None
    try:
        store = fetch(repo, commit, home / "repos" / digest(repo.remote))
        base = started_from(store, commit)
        unchanged_checks(repo, changes(files(store, base), files(store, commit)))
        jobs = []
        found: dict[Job, Counter[str]] = {}
        for number, job in enumerate(repo.jobs):
            result, found[job], output = run(repo, job, store, commit, home)
            (logs / f"{number}.log").write_text(output)
            jobs.append({"name": job.name, "result": result})
        if any(job["result"] != PASSED for job in jobs):
            return Verdict("failed", "job-not-passed", tuple(jobs), base=base)
        gone = [f"{job.name}: {test}" for job in repo.jobs if job.reports
                for test in missing(passing(repo, job, store, base, home), found[job])]
        if gone:
            raise Held("tests-missing", gone)
        return Verdict(PASSED, PASSED, tuple(jobs), base=base)
    except Held as held:
        return Verdict("held", held.reason, detail=held.detail, base=base)
    except HostGitError as error:
        return Verdict("held", "checkout-refused", detail=(str(error)[-400:],), base=base)


def fetch(repo: Repo, commit: str, store: Path) -> Path:
    """Bring the commit and its target branch into a store of the Validator's own.

    Git names a commit by its content, so whoever serves it cannot pass off another one."""
    fetching = ("-C", str(store), "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                "--no-write-fetch-head", repo.remote)
    try:
        if not store.exists():
            _git("init", "--quiet", "--bare", "--template=", str(store))
        _git(*fetching, f"+refs/heads/{repo.base}:refs/heads/base")
        try:
            run_host_git(store, ["cat-file", "-e", f"{commit}^{{commit}}"])
        except HostGitError:
            _git(*fetching, commit)
    except FetchFailed:
        # One that was cut off can leave a lock or half a store. The next try starts a new one.
        clear(store)
        raise
    return store


def _git(*words: str) -> None:
    """Git with this account's own access to the repository, and no way to ask for more."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", LC_ALL="C",
               GIT_ALLOW_PROTOCOL="https:ssh:file")
    try:
        subprocess.run(["git", *words], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, timeout=FETCH_SECONDS, check=True)
    except subprocess.CalledProcessError as error:
        raise FetchFailed(error.stderr.strip()[-400:]) from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise FetchFailed(type(error).__name__) from error


def started_from(store: Path, commit: str) -> str:
    """The commit of the target branch that the change started from.

    Whoever makes the change also makes its history, so it could start from any commit that the
    target branch ever took in, such as one in the middle of an older change that had the tests
    out of the way. Only what the branch itself stood at counts, and only if there is just one."""
    try:
        bases = run_host_git(
            store, ["merge-base", "--all", "refs/heads/base", commit]).decode().split()
    except HostGitError as error:
        raise Held("no-shared-history") from error
    if commit in bases:
        # Already part of the target branch, so nothing tells any more what it changed there.
        raise Held("already-in-base")
    line = run_host_git(store, ["rev-list", "--first-parent", "refs/heads/base"]).decode().split()
    if len(bases) != 1 or bases[0] not in line:
        raise Held("unclear-base", bases)
    return bases[0]


def files(store: Path, commit: str) -> dict[str, list[str]]:
    """Every file of a commit with its mode and content, if it can be written out as listed.

    Git streams this list, so a tree that unfolds without end is cut off, and never built up."""
    listing = run_host_git_bounded(
        store, ["ls-tree", "-r", "-z", "-l", "--full-tree", commit], max_bytes=MAX_LISTING)
    found: dict[str, list[str]] = {}
    size = 0
    for row in listing.decode("utf-8", "surrogateescape").split("\0")[:-1]:
        content, _, path = row.partition("\t")
        if str(PurePosixPath(path)) != path:
            raise Held("checkout-refused", [f"{path} is another way to write a path"])
        *found[path], length = content.split()  # Its mode, kind and name, and then its size.
        size += int(length) if length.isdigit() else 0
    if size > MAX_BYTES or len(found) > MAX_FILES:
        raise Held("too-large", [f"{len(found)} files, {size} bytes"])
    return found


def changes(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Every path that differs, with git's letter for how. A move is a deletion and an addition."""
    return [("D" if path not in after else "A" if path not in before else "M", path)
            for path in sorted({*before, *after}) if before.get(path) != after.get(path)]


def unchanged_checks(repo: Repo, changed: Sequence[tuple[str, str]]) -> None:
    """The change may add tests. It may not decide how it is tested, or touch an older test."""
    configuration = [path for _, path in changed if matches(path, (*repo.protected, *COMPILED))]
    if configuration:
        raise Held("test-configuration-changed", configuration)
    tests = [path for how, path in changed if how != "A" and matches(path, repo.tests)]
    if tests:
        raise Held("existing-tests-changed", tests)


def matches(path: str, patterns: Sequence[str]) -> bool:
    """A pattern without a slash is a file name in any folder. ``*`` also matches slashes, and
    case never counts: some file systems take both spellings for one file."""
    path = path.casefold()
    return any(fnmatch.fnmatchcase(path if "/" in pattern else path.rpartition("/")[2],
                                   pattern.casefold().lstrip("/")) for pattern in patterns)


def run(repo: Repo, job: Job, store: Path, commit: str,
        home: Path) -> tuple[str, Counter[str], str]:
    """One job on its own fresh checkout: its result, the tests that passed, and its output."""
    with scratch(home) as folder:
        try:
            materialize_commit(
                store, commit, folder.checkout, admit_symlinks=True, contained_file_links=True,
                contained_directory_links=True, max_files=MAX_FILES, max_total_bytes=MAX_BYTES)
        except HostGitError as error:
            raise Held("checkout-refused", [str(error)]) from error
        command = [word.replace(REPORT, str(folder.report)) for word in job.command]
        ran = repo.sandbox.run(command, folder, job.seconds)
        if ran.timed_out:
            return "timed-out", Counter(), ran.output
        tests = report(folder) if job.reports else None
        return outcome(job, ran.code, tests), tests[0] if tests else Counter(), ran.output


def outcome(job: Job, code: int, tests: tuple[Counter[str], int] | None) -> str:
    if job.reports and tests and not any(tests):
        return "no-tests-ran"
    if code != 0 or (tests and tests[1]):
        return "failed"
    return "no-report" if job.reports and not tests else PASSED


@contextlib.contextmanager
def scratch(home: Path) -> Iterator[Folder]:
    """A new folder for one job. What the job left there is removed without being followed."""
    folder = Folder.make(home / "work", uuid.uuid4().hex)
    try:
        yield folder
    finally:
        clear(folder.root)


def clear(folder: Path) -> None:
    """Remove a hostile tree. The tools do it, because it can be too deep for a function here.

    What cannot be removed only takes space, since no later job is given the same folder."""
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/chflags", "-R", "nouchg", str(folder)], check=False,
                       capture_output=True)
    subprocess.run(["chmod", "-R", "u+rwx", str(folder)], check=False, capture_output=True)
    subprocess.run(["rm", "-rf", "--", str(folder)], check=False, capture_output=True)


def report(folder: Folder) -> tuple[Counter[str], int] | None:
    """The tests that passed and how many failed, or None for what is no JUnit report.

    The job wrote it, so it is untrusted: read as one ordinary file, of a bounded size."""
    try:
        parent = os.open(folder.report.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            file = os.open(folder.report.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                           dir_fd=parent)
        finally:
            os.close(parent)
        with os.fdopen(file, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_REPORT:
                return None
            text = stream.read(MAX_REPORT + 1).decode()
        if len(text) > MAX_REPORT or "<!DOCTYPE" in text:
            return None
        # Names can carry the folder, which is another one on every run.
        return tally(ElementTree.fromstring(text.replace(str(folder.root), "")))
    except (OSError, UnicodeDecodeError, ElementTree.ParseError):
        return None


def tally(root: ElementTree.Element) -> tuple[Counter[str], int] | None:
    passed: Counter[str] = Counter()
    failed = 0
    pending = [(root, "")]
    while pending:
        element, where = pending.pop()
        if len(where) > MAX_NAME:
            return None  # Repeated for every test below, such names would fill the memory.
        if element.tag == "testsuite":
            where += element.get("name", "") + " > "
        if element.tag == "testcase":
            results = {child.tag for child in element}
            if results & {"failure", "error"}:
                failed += 1
            elif "skipped" not in results:
                passed[f"{where}{element.get('classname', '')} > {element.get('name', '')}"] += 1
        else:
            failed += element.tag == "error"  # A suite that broke outside any test.
            pending += [(child, where) for child in element]
    return passed, failed


def passing(repo: Repo, job: Job, store: Path, base: str, home: Path) -> Counter[str]:
    """The tests that passed before the change. Kept, because many changes share a base."""
    kept = home / "bases" / f"{digest([repo.digest, asdict(job), base])}.json"
    if not kept.exists():
        result, tests, output = run(repo, job, store, base, home)
        # Some may fail there, and those ask nothing of the change. Without a report nobody
        # can say which passed.
        if result in ("no-report", "timed-out") or not (tests or result == "no-tests-ran"):
            raise Held("base-not-checked", [f"{job.name}: {result} at {base}", output[-400:]])
        save(kept, dict(tests))
    return Counter(json.loads(kept.read_bytes()))


def missing(before: Counter[str], now: Counter[str]) -> list[str]:
    return sorted((before - now).keys())

