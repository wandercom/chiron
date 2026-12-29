"""Tell a Synedrion ledger what GitHub shows for the exact commit of each finished build.

The ledger finishes a task, and starts what comes after it, only on receipts. A keeper cannot
vouch for its own builds. This is a separate caller with its own token. It records `validated`
once every test job named in its settings passed on the drafted commit, and `merged` once that
commit's pull request is merged. With no test jobs it records only merges, and another caller
validates. It keeps no state, starts no agent, runs nothing from the commit and changes nothing
on GitHub.
"""

import argparse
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

# Direct CLI invocation must use the package beside this script, even outside the checkout.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import run_record  # noqa: E402
from harness.keeper_source import Refused, SourceUnavailable  # noqa: E402
from harness.keeper_synedrion import Call, service  # noqa: E402

EVERY = 60
LONGEST = 24 * 60 * 60
PAGE = 100
# GitHub lists no more files than this when it compares two commits.
MOST_FILES = 300
EVENT = "pull_request"
# A commit that changes these can change what its own green checks mean.
PROTECTED = (".github/",)
WORKFLOWS = ".github/workflows/"
PULL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/([0-9]+)")

GitHub = Callable[[str], Any]


class Held(Exception):
    """GitHub does not show enough for a receipt. Somebody may have to look."""

    def __init__(self, reason: str, **detail: object) -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


@dataclass(frozen=True)
class Repository:
    """Where the ledger's repository lives, and which jobs of which workflow run its tests.

    With no jobs, somebody else validates its builds."""

    github: str
    branch: str
    jobs: Mapping[str, tuple[str, ...]]
    event: str = EVENT
    protected: tuple[str, ...] = PROTECTED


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


class Receipts:
    def __init__(self, call: Call, repos: Mapping[str, Repository],
                 ask: GitHub = github) -> None:
        self.call, self.repos, self.github = call, dict(repos), ask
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
            else:
                proof = {"merge-commit": self._merge(repo, commit, link)}
            sent = self._ledger(f"receipt/{kind}", task=task, commit=commit, link=link, **proof)
        except (Held, Refused) as why:
            return dict(row, held=kind, reason=why.reason, **why.detail)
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
        ran = list(self._ran(repo, pull["number"], commit))
        bad = sorted(f"{name}: {result}" for name, result in ran if result not in (None, "success"))
        if bad:
            raise Held("job-not-passed", jobs=bad)
        ended = {name for name, _ in ran} - {name for name, result in ran if result is None}
        wanted = [_job(path, name) for path, names in repo.jobs.items() for name in names]
        if missing := sorted(set(wanted) - ended):
            raise Held("job-not-finished", jobs=missing)
        return [{"name": name, "result": "passed"} for name in wanted]

    def _ran(self, repo: Repository, number: int, commit: str) -> Iterator[tuple[str, str | None]]:
        """The named jobs in the newest run of each named workflow, for this pull request."""
        actions = f"repos/{repo.github}/actions/runs"
        newest: dict[str, dict[str, Any]] = {}
        for run in pages(self.github, f"{actions}?head_sha={commit}&event={repo.event}",
                         "workflow_runs"):
            path = run["path"]
            # The same commit can sit in a second pull request, whose base has other workflows.
            pulls = {pull["number"] for pull in run["pull_requests"]}
            if path in repo.jobs and (not pulls or number in pulls):
                newest[path] = max(newest.get(path, run), run, key=lambda row: row["id"])
        for path, run in newest.items():
            for job in pages(self.github, f"{actions}/{run['id']}/jobs?filter=latest", "jobs"):
                if job["name"] in repo.jobs[path]:
                    yield _job(path, job["name"]), job["conclusion"]

    def _unprotected(self, repo: Repository, pull: dict[str, Any], commit: str) -> None:
        # Two exact commits, because the pull request's own list of files moves with its head.
        between = f"{pull['base']['sha']}...{commit}"
        files = self.github(f"repos/{repo.github}/compare/{between}")["files"]
        if len(files) >= MOST_FILES:
            raise Held("too-many-files")
        names = {row[key] for row in files for key in ("filename", "previous_filename")
                 if row.get(key)}
        changed = sorted(name for name in names if name.startswith(repo.protected))
        if changed:
            raise Held("changes-its-own-checks", files=changed)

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


def _repository(row: Mapping[str, Any]) -> Repository:
    named = row["jobs"]  # `null` says that somebody else validates. Leaving it out is a mistake.
    jobs = {} if named is None else {path: _names(names) for path, names in named.items()}
    texts = (row["github"], row["branch"], row.get("event", EVENT))
    if not all(isinstance(text, str) and text for text in texts):
        raise TypeError
    if named == {} or not all(jobs.values()) or not all(p.startswith(WORKFLOWS) for p in jobs):
        raise TypeError
    return Repository(texts[0], texts[1], jobs, texts[2],
                      (*PROTECTED, *_names(row.get("protected", []))))


def load(path: Path) -> Receipts:
    settings = json.loads(path.read_text())
    try:
        repos = {name: _repository(row) for name, row in settings["repos"].items()}
        return Receipts(service(settings["url"], Path(settings["token_file"]).expanduser()), repos)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"the settings in {path.name} are incomplete") from error


def _pass(receipts: Receipts) -> Iterator[dict[str, Any]]:
    try:
        yield from receipts.look()
    except (Refused, SourceUnavailable) as error:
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
    args = parser.parse_args(argv)
    if not 0 < args.every <= LONGEST:  # Not a number fails this too.
        parser.error(f"--every must be more than 0 and at most {LONGEST} seconds")
    try:
        return watch(load(args.synedrion), every=args.every, once=args.once)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as error:
        print("factory receipts: failed:", error, file=sys.stderr)
        return 70


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
