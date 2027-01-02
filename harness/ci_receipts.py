"""Tell a Synedrion ledger what GitHub shows for the exact commit of each finished build.

The ledger finishes a task, and starts what comes after it, only on receipts. A keeper cannot
vouch for its own builds. This is a separate caller with its own token. It records `validated`
once every test job named in its settings passed on the drafted commit and ran the steps named
there, and `merged` once that commit's pull request is merged. With no test jobs it records only
merges, and another caller validates. It keeps no state, starts no agent, runs nothing from the
commit and changes nothing on GitHub. It validates nothing unless it can show that it runs on
another account than the build.
"""

import argparse
import fnmatch
import json
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

# Direct CLI invocation must use the package beside this script, even outside the checkout.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import receipts_account, run_record  # noqa: E402
from harness.commit_validator_separation import NotSeparate  # noqa: E402
from harness.keeper_source import Refused, SourceUnavailable  # noqa: E402
from harness.keeper_synedrion import Call  # noqa: E402

EVERY = 60
LONGEST = 24 * 60 * 60
PAGE = 100
# GitHub lists no more files than this when it compares two commits.
MOST_FILES = 300
EVENT = "pull_request"
# A commit that changes or adds one of these can change what its own green checks mean. The start
# of a path, or a pattern, where one without a slash is a file name in any folder.
PROTECTED = (
    ".github/",
    # Python, where a new file can also stand in for the test program itself.
    "conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml",
    "setup.cfg", "tox.ini", "noxfile.py", ".coveragerc", "sitecustomize.py", "usercustomize.py",
    "*.pth", "pytest.py", "pytest/*", "*/pytest/*", "_pytest/*", "*/_pytest/*",
    # JavaScript. A new folder of mocks changes every test beside it.
    "package.json", "jest.config.*", "jest.setup.*", "vitest.*", "vite.config.*", "setupTests.*",
    "playwright.config.*", "cypress.config.*", "karma.conf.*", ".mocharc*", ".babelrc*",
    "babel.config.*", "*/__mocks__/*", "__mocks__/*",
    # What starts the tests, here and in other languages.
    "Makefile", "GNUmakefile", "*.mk", "justfile", "Taskfile.*", "Rakefile", ".rspec",
    "phpunit.xml*", "pom.xml", "build.gradle*", "Cargo.toml", ".cargo/*", "*/.cargo/*",
)
# Only built-in folder names apply at every depth. Configured prefixes stay rooted.
PROTECTED_FOLDERS = {p.casefold().removesuffix("/") for p in PROTECTED if p.endswith("/")}
# Files that are tests by their name. A new one is fine. One that was there has to stay as it is.
TESTS = ("test_*", "*_test.*", "*.test.*", "*.spec.*", "*_spec.*", "*Test.java", "*Test.kt",
         "*Tests.cs", "*Tests.swift")
# Whatever else is in such a folder may be read by the tests that were there, also if it is new.
TEST_FOLDERS = {"test", "tests", "__tests__", "spec", "e2e", "testdata",
                "__snapshots__", "__fixtures__"}
WORKFLOWS = ".github/workflows/"
# GitHub's names for a pull request that was moved to another base, by hand or by itself.
MOVED = {"base_ref_changed", "automatic_base_change_succeeded"}
PULL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/([0-9]+)")

GitHub = Callable[[str], Any]


class Held(Exception):
    """GitHub does not show enough for a receipt. Somebody may have to look."""

    def __init__(self, reason: str, **detail: object) -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


@dataclass(frozen=True)
class Repository:
    """Where the ledger's repository lives, and which steps of which jobs run its tests.

    With no jobs, somebody else validates its builds."""

    github: str
    branch: str
    jobs: Mapping[str, Mapping[str, tuple[str, ...]]]
    event: str = EVENT
    protected: tuple[str, ...] = PROTECTED
    tests: tuple[str, ...] = TESTS


def _matches(path: str, patterns: tuple[str, ...], folders: set[str] | None = None) -> bool:
    """Case never counts, because some file systems take both spellings for one file."""
    path = path.casefold()
    # A folder that is a link or another repository is listed as one file.
    if folders and folders.intersection(path.split("/")):
        return True
    name = path.rpartition("/")[2]
    return any(f"{path}/".startswith(start := pattern.casefold().lstrip("/"))
               or fnmatch.fnmatchcase(path if "/" in pattern else name, start)
               for pattern in patterns)


def _older_test(row: Mapping[str, Any], tests: tuple[str, ...]) -> bool:
    """Whether a changed file is a test that was there, or may change what such a test does."""
    names = [row[key] for key in ("filename", "previous_filename") if row.get(key)]
    by_name = tuple(pattern for pattern in tests if not pattern.endswith("/"))
    if row["status"] == "added" and _matches(row["filename"], by_name):
        return False
    return any(_matches(name, tests, TEST_FOLDERS) for name in names)


def _not_shown(_builder: str | None = None) -> None:
    raise NotSeparate("cannot-check", "nothing looked at this account")


def github(path: str) -> Any:
    try:
        answer = run_record.github_command(["api", path], timeout=30)
        answer.check_returncode()
        return json.loads(answer.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise Held("github-unreachable") from error


def pages(ask: GitHub, path: str, key: str) -> Iterator[dict[str, Any]]:
    number = 1
    while True:
        rows = ask(f"{path}&per_page={PAGE}&page={number}")[key]
        yield from rows
        if len(rows) < PAGE:
            return
        number += 1


def _job(path: str, name: str) -> str:
    return f"{path.removeprefix(WORKFLOWS)}: {name}"


def _not_passed(job: Mapping[str, Any], steps: tuple[str, ...]) -> Iterator[str]:
    """The named steps that a job didn't pass. It is green also when it skipped them all."""
    results: dict[str, list[str | None]] = {}
    for step in job["steps"]:
        results.setdefault(step["name"], []).append(step["conclusion"])
    for name in steps:
        for result in results.get(name, ["not there"]):
            if result != "success":
                yield f"{name}: {result}"


def _proof(name: str, job: Mapping[str, Any], steps: tuple[str, ...]) -> str:
    """What the ledger keeps for a job: where to look it up, down to the attempt and the steps.

    A ledger's receipt has one text for each job and no other field, so it is all in there."""
    run, attempt, url = job["run_id"], job["run_attempt"], job["html_url"]
    if not (isinstance(run, int) and isinstance(attempt, int) and isinstance(url, str) and url):
        raise TypeError
    return f"{name} [{'; '.join(steps)}] run {run} attempt {attempt} {url}"


class Receipts:
    def __init__(self, call: Call, repos: Mapping[str, Repository], ask: GitHub = github,
                 separate: Callable[[str | None], None] = _not_shown) -> None:
        self.call, self.repos, self.github = call, dict(repos), ask
        # Raises unless this account is not the builder's. Asked right before each validation.
        self.separate = separate
        self.name: str | None = None  # The ledger knows it from the token, and says it back.

    def _ledger(self, path: str, **body: str) -> dict[str, Any]:
        answer = self.call(path, body or None)
        if answer.get("ok") is not True:
            raise Refused(str(answer.get("reason") or answer.get("error")))
        return answer

    def look(self) -> Iterator[dict[str, Any]]:
        """One pass. Each task that waits for a receipt gets one, or the reason it can't."""
        built, landed = set(), set()
        stopped = self._ledger("views/stopped")
        for row in stopped["waiting"]:
            if "worker" in row:
                if (repo := self.repos.get(row["repo"])) and repo.jobs:
                    built.add(row["task"])
            else:
                landed.update(on["name"] for on in row["on"] if on["kind"] == "task")
        for kind, tasks in (("validated", built), ("merged", landed)):
            for task in sorted(tasks):
                if row := self._settle(kind, task):
                    yield row

    def _settle(self, kind: str, task: str) -> dict[str, Any] | None:
        shown = self._ledger("task/show", task=task)["task"]
        receipts = shown.get("receipts", [])
        draft = next((r for r in reversed(receipts) if r["kind"] == "draft"), None)
        repo = self.repos.get(shown["repo"])
        if not repo or not draft or (kind == "merged" and not shown["evidence"]):
            return None
        decided = shown.get("decisions", [])
        if kind == "validated" and not all(row["start"] for row in decided):
            return None
        commit, link = draft["commit"], draft["link"]
        rests_on = (shown["finished"].get("decisions", {}) if shown.get("finished")
                    else {row["decision"]: row["revision"] for row in decided})
        if any(self._stands(receipt, kind, commit, rests_on) for receipt in receipts):
            return None
        row = {"task": task, "commit": commit, "link": link}
        try:
            if kind == "validated":
                proof = {"jobs": json.dumps(self._jobs(repo, commit, link))}
                self.separate(draft["by"])
            else:
                proof = {"merge-commit": self._merge(repo, commit, link)}
            sent = self._ledger(f"receipt/{kind}", task=task, commit=commit, link=link, **proof)
        except (Held, Refused) as why:
            return dict(row, held=kind, reason=why.reason, **why.detail)
        except NotSeparate as why:
            return dict(row, held=kind, reason=why.reason, detail=str(why))
        except (KeyError, TypeError, AttributeError):
            return dict(row, held=kind, reason="github-unclear")
        self.name = sent["receipt"]["by"]
        return dict(row, receipt=kind, by=self.name)

    def _stands(self, receipt: dict[str, Any], kind: str, commit: str,
                rests_on: Mapping[str, int]) -> bool:
        """Whether the ledger still counts a receipt. A question asked again ends it, and so does
        its giver taking the task, which only this caller is known never to do."""
        given = receipt.get("decisions", {})
        return (receipt["kind"] == kind and receipt["commit"] == commit
                and (kind == "merged" or receipt["by"] == self.name)
                and all(given.get(key, 0) >= revision for key, revision in rests_on.items()))

    def _pull(self, repo: Repository, commit: str, link: str | None) -> dict[str, Any]:
        found = PULL.fullmatch(link or "")
        if not found or found[1].lower() != repo.github.lower():
            raise Held("not-this-repository")
        pull = self.github(f"repos/{repo.github}/pulls/{found[2]}")
        if pull["head"]["sha"] != commit:
            raise Held("pull-request-head-changed", head=pull["head"]["sha"])
        if pull["base"]["ref"] != repo.branch:
            raise Held("another-target-branch", branch=pull["base"]["ref"])
        return pull

    def _jobs(self, repo: Repository, commit: str, link: str | None) -> list[dict[str, str]]:
        pull = self._pull(repo, commit, link)
        if pull["state"] != "open" and not pull["merged"]:
            raise Held("pull-request-closed")
        self._unprotected(repo, pull, commit)
        self._only_here(repo, pull)
        ran = list(self._ran(repo, pull, commit))
        results = [(name, job["conclusion"]) for name, job, _ in ran]
        bad = sorted(f"{name}: {result}" for name, result in results
                     if result not in (None, "success"))
        if bad:
            raise Held("job-not-passed", jobs=bad)
        ended = {name for name, _ in results} - {name for name, result in results if result is None}
        wanted = {_job(path, name) for path, names in repo.jobs.items() for name in names}
        if missing := sorted(wanted - ended):
            raise Held("job-not-finished", jobs=missing)
        if idle := sorted(f"{name}: {step}" for name, job, steps in ran
                          for step in _not_passed(job, steps)):
            raise Held("step-not-passed", steps=idle)
        return [{"name": _proof(name, job, steps), "result": "passed"} for name, job, steps in ran]

    def _only_here(self, repo: Repository, pull: dict[str, Any]) -> None:
        """A pull request into another branch runs that branch's workflows. Whoever can push one
        could pass there, and then close it or move it here, where the change shows no trace."""
        branch, number = pull["head"]["ref"], pull["number"]
        owner = quote(f"{repo.github.partition('/')[0]}:{branch}")
        opened = self.github(f"repos/{repo.github}/pulls?state=all&head={owner}&per_page={PAGE}")
        events = self.github(f"repos/{repo.github}/issues/{number}/events?per_page={PAGE}")
        if max(len(opened), len(events)) >= PAGE:
            raise Held("too-much-history")
        if (any(row["base"]["ref"] != repo.branch for row in opened)
                or any(row["event"] in MOVED for row in events)):
            raise Held("was-for-another-branch", branch=branch)

    def _ran(self, repo: Repository, pull: dict[str, Any],
             commit: str) -> Iterator[tuple[str, dict[str, Any], tuple[str, ...]]]:
        """The named jobs in the newest run of each named workflow, for this pull request, each
        with the steps that it has to have run."""
        actions = f"repos/{repo.github}/actions/runs"
        newest: dict[str, dict[str, Any]] = {}
        for run in pages(self.github, f"{actions}?head_sha={commit}&event={repo.event}",
                         "workflow_runs"):
            path = run["path"]
            # The same commit can sit in a second pull request, whose base has other workflows.
            # GitHub names every open one of a run, and none once it is merged.
            pulls = {row["number"] for row in run["pull_requests"]}
            here = pull["number"] in pulls if pulls or pull["state"] == "open" else True
            came_from = run["head_repository"]["full_name"].lower(), run["head_branch"]
            if (path in repo.jobs and here
                    and came_from == (repo.github.lower(), pull["head"]["ref"])):
                newest[path] = max(newest.get(path, run), run, key=lambda row: row["id"])
        for path, run in newest.items():
            for job in pages(self.github, f"{actions}/{run['id']}/jobs?filter=latest", "jobs"):
                if job["name"] in repo.jobs[path]:
                    yield _job(path, job["name"]), job, repo.jobs[path][job["name"]]

    def _unprotected(self, repo: Repository, pull: dict[str, Any], commit: str) -> None:
        # Two exact commits, because the pull request's own list of files moves with its head.
        between = f"{pull['base']['sha']}...{commit}"
        files = self.github(f"repos/{repo.github}/compare/{between}")["files"]
        if len(files) >= MOST_FILES:
            raise Held("too-many-files")
        names = {row[key] for row in files for key in ("filename", "previous_filename")
                 if row.get(key)}
        if changed := sorted(name for name in names
                             if _matches(name, repo.protected, PROTECTED_FOLDERS)):
            raise Held("changes-its-own-checks", files=changed)
        if older := sorted(row["filename"] for row in files if _older_test(row, repo.tests)):
            raise Held("changes-existing-tests", files=older)

    def _merge(self, repo: Repository, commit: str, link: str | None) -> str:
        pull = self._pull(repo, commit, link)
        if not pull["merged"]:
            raise Held("not-merged")
        merged = pull["merge_commit_sha"]
        if not isinstance(merged, str):
            raise Held("merge-commit-unknown")
        return merged


def _names(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or len(set(value)) != len(value):
        raise TypeError
    if not all(isinstance(name, str) and name for name in value):
        raise TypeError
    return tuple(value)


def _steps(jobs: object) -> dict[str, tuple[str, ...]]:
    if isinstance(jobs, list):
        raise ValueError("the settings are incomplete: a job can be green without a test, so "
                         "`jobs` has to name the steps that run the tests, such as "
                         '{"unit": ["Run the tests"]}')
    if not isinstance(jobs, dict):
        raise TypeError
    steps = {name: _names(named) for name, named in jobs.items()}
    if not all(steps) or not all(steps.values()):
        raise TypeError
    return steps


def _repository(row: Mapping[str, Any]) -> Repository:
    named = row["jobs"]  # `null` says that somebody else validates. Leaving it out is a mistake.
    jobs = {} if named is None else {path: _steps(steps) for path, steps in named.items()}
    texts = (row["github"], row["branch"], row.get("event", EVENT))
    if not all(isinstance(text, str) and text for text in texts):
        raise TypeError
    if named == {} or not all(jobs.values()) or not all(p.startswith(WORKFLOWS) for p in jobs):
        raise TypeError
    return Repository(texts[0], texts[1], jobs, texts[2],
                      (*PROTECTED, *_names(row.get("protected", []))),
                      (*TESTS, *_names(row.get("tests", []))))


def load(path: Path) -> Receipts:
    settings = json.loads(path.read_text())
    try:
        repos = {name: _repository(row) for name, row in settings["repos"].items()}
        account = receipts_account.load(settings, path)
        return Receipts(account.call, repos, separate=account.separate)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"the settings in {path.name} are incomplete") from error


def _separate(receipts: Receipts, *, check: bool) -> int:
    """Refuse at once, and not only when the first build is ready. An answer from the ledger can
    come later, because each validation asks for all of this again."""
    try:
        receipts.separate(None)
    except NotSeparate as why:
        print("factory receipts: refused:", why, file=sys.stderr)
        return 77
    except SourceUnavailable:
        if check:
            print("factory receipts: the ledger did not answer", file=sys.stderr)
            return 75
    return 0


def _pass(receipts: Receipts) -> Iterator[dict[str, Any]]:
    try:
        yield from receipts.look()
    except (Refused, SourceUnavailable, NotSeparate) as error:
        yield {"held": "ledger", "reason": getattr(error, "reason", "service-unreachable")}


def watch(receipts: Receipts, *, every: float, once: bool) -> int:
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    said: list[dict[str, Any]] = []
    while True:
        rows: list[dict[str, Any]] = []
        code = 0
        for row in _pass(receipts):
            if row not in said:  # Say a standing reason once, not on every pass.
                print(json.dumps(row), flush=True)
            rows.append(row)
            code = 75 if row.get("held") == "ledger" else code
        said = rows
        if once or stopped.wait(every):
            return code


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="factory receipts", description=__doc__.split("\n")[0])
    parser.add_argument("--synedrion", type=Path, required=True)
    parser.add_argument("--every", type=float, default=EVERY)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--check", action="store_true",
                        help="only show that this account is not a builder's, and stop")
    args = parser.parse_args(argv)
    if not 0 < args.every <= LONGEST:  # Not a number fails this too.
        parser.error(f"--every must be more than 0 and at most {LONGEST} seconds")
    try:
        receipts = load(args.synedrion)
        if args.check or any(repo.jobs for repo in receipts.repos.values()):
            code = _separate(receipts, check=args.check)
            if code or args.check:
                print(json.dumps({"separate": not code}))
                return code
        return watch(receipts, every=args.every, once=args.once)
    except KeyboardInterrupt:
        return 130 if args.once and not args.check else 0
    except (OSError, ValueError) as error:
        print("factory receipts: failed:", error, file=sys.stderr)
        return 70


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
