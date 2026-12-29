"""Tell a Synedrion ledger what GitHub shows for the exact commit of each finished build.

The ledger finishes a task, and starts what comes after it, only on receipts. A keeper cannot
vouch for its own builds. This is a separate caller with its own token. It records `validated`
once every test job named in its settings passed on the drafted commit, and `merged` once that
commit's pull request is merged. It keeps no state, starts no agent, runs nothing from the
commit and changes nothing on GitHub.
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
PAGE = 100
# GitHub lists no more files of a pull request than this.
MOST_FILES = 3000
APP = "github-actions"
# A commit that changes these can change what its own green checks mean.
PROTECTED = (".github/",)
PULL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/([0-9]+)")

GitHub = Callable[[str], Any]


class Held(Exception):
    """GitHub does not show enough for a receipt. Somebody may have to look."""

    def __init__(self, reason: str, **detail: object) -> None:
        super().__init__(reason)
        self.reason, self.detail = reason, detail


@dataclass(frozen=True)
class Repository:
    github: str
    jobs: tuple[str, ...]
    protected: tuple[str, ...] = PROTECTED


def github(path: str) -> Any:
    try:
        answer = run_record.github_command(["api", path], timeout=30)
        answer.check_returncode()
        return json.loads(answer.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise Held("github-unreachable") from error


def pages(ask: GitHub, path: str, key: str | None = None) -> Iterator[dict[str, Any]]:
    joint = "&" if "?" in path else "?"
    number = 1
    while True:
        answer = ask(f"{path}{joint}per_page={PAGE}&page={number}")
        rows = answer[key] if key else answer
        yield from rows
        if len(rows) < PAGE:
            return
        number += 1


class Receipts:
    def __init__(self, call: Call, repos: Mapping[str, Repository],
                 ask: GitHub = github) -> None:
        self.call, self.repos, self.github = call, dict(repos), ask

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
            if "worker" in row and row["repo"] in self.repos:
                built.add(row["task"])
            elif row["why"] == "needs-merged":
                landed.update(on["name"] for on in row["on"])
        for kind, tasks in (("validated", built), ("merged", landed)):
            for task in sorted(tasks):
                if row := self._settle(kind, task):
                    yield row

    def _settle(self, kind: str, task: str) -> dict[str, Any] | None:
        shown = self._ledger("task/show", task=task)["task"]
        since: list[dict[str, Any]] = []  # The last draft, and what was recorded after it.
        for receipt in shown.get("receipts", []):
            since = [receipt] if receipt["kind"] == "draft" else [*since, receipt]
        repo = self.repos.get(shown["repo"])
        if not repo or not since or since[0]["kind"] != "draft":
            return None
        commit, link = since[0]["commit"], since[0]["link"]
        if any(r["kind"] == kind and r["commit"] == commit for r in since):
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
        return dict(row, receipt=kind, by=sent["receipt"]["by"])

    def _pull(self, repo: Repository, commit: str, link: str | None) -> dict[str, Any]:
        found = PULL.fullmatch(link or "")
        if not found or found[1].lower() != repo.github.lower():
            raise Held("not-this-repository")
        pull = self.github(f"repos/{repo.github}/pulls/{found[2]}")
        if pull["head"]["sha"] != commit:
            raise Held("pull-request-head-changed", head=pull["head"]["sha"])
        return pull

    def _jobs(self, repo: Repository, commit: str, link: str | None) -> list[dict[str, str]]:
        pull = self._pull(repo, commit, link)
        if pull["state"] != "open" and not pull["merged"]:
            raise Held("pull-request-closed")
        ran: dict[str, list[dict[str, Any]]] = {name: [] for name in repo.jobs}
        runs = f"repos/{repo.github}/commits/{commit}/check-runs?filter=latest"
        for run in pages(self.github, runs, "check_runs"):
            if run["name"] in ran and run["app"]["slug"] == APP:
                ran[run["name"]].append(run)
        # Several workflows can hold a job of one name. Each of them has to pass.
        bad = sorted({f"{name}: {run['conclusion']}" for name, runs in ran.items()
                      for run in runs if run["conclusion"] not in (None, "success")})
        if bad:
            raise Held("job-not-passed", jobs=bad)
        missing = sorted(name for name, runs in ran.items()
                         if not runs or any(run["conclusion"] is None for run in runs))
        if missing:
            raise Held("job-not-finished", jobs=missing)
        self._unprotected(repo, pull)
        return [{"name": name, "result": "passed"} for name in repo.jobs]

    def _unprotected(self, repo: Repository, pull: dict[str, Any]) -> None:
        if pull["changed_files"] > MOST_FILES:
            raise Held("too-many-files")
        files = list(pages(self.github, f"repos/{repo.github}/pulls/{pull['number']}/files"))
        if len(files) != pull["changed_files"]:
            raise Held("files-unclear")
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


def load(path: Path) -> Receipts:
    settings = json.loads(path.read_text())
    try:
        repos = {}
        for name, row in settings["repos"].items():
            jobs, extra = row["jobs"], row.get("protected", [])
            for names in (jobs, extra):
                if not isinstance(names, list) or not all(
                        isinstance(item, str) and item for item in names):
                    raise TypeError
            if not jobs or not isinstance(row["github"], str):
                raise TypeError
            repos[name] = Repository(row["github"], tuple(jobs), (*PROTECTED, *extra))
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
    if args.every <= 0:
        parser.error("--every must be more than 0")
    try:
        return watch(load(args.synedrion), every=args.every, once=args.once)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as error:
        print("factory receipts: failed:", error, file=sys.stderr)
        return 70


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
