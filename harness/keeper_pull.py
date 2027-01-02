"""Ask GitHub what became of the pull request a run left behind.

A run that is over has either left its work in a pull request or left nothing. Only GitHub
can say which, and where its answer settles nothing the task is held under the name of the
doubt. It is never called failed, or built again, on a guess.
"""

import json
import re
import subprocess
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_runtime.host_git import HostGitError, run_host_git
from factory_runtime.storage import run_storage_lock
from harness import keeper_settings as defaults
from harness import run_lifecycle, run_record

UNREACHABLE = "github-unreachable"


@dataclass(frozen=True)
class PullRequest:
    """A run's own pull request at the exact commit the run recorded."""

    url: str
    head: str
    state: str
    draft: bool
    completed: str | None = None
    # Just found on GitHub, because the run had no receipt for it.
    adopted: bool = False
    completed_commit: str | None = None


class Undecided(Exception):
    """GitHub does not settle whether this run's work is waiting, done or gone."""

    def __init__(self, reason: str, url: str | None = None) -> None:
        super().__init__(reason)
        self.reason, self.url = reason, url


def github(*argv: str, url: str | None = None) -> Any:
    try:
        answer = run_record.github_command(["pr", *argv], timeout=5)
        answer.check_returncode()
        return json.loads(answer.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise Undecided(UNREACHABLE, url) from error


def recorded(root: Path) -> PullRequest | None:
    """The pull request in the run's record, as GitHub shows it now."""
    try:
        track = run_record.read_json(root / run_lifecycle.TRACK)
    except FileNotFoundError:
        return None
    url, head = track["url"], track["head"]
    shown = github("view", url, "--json", "headRefOid,isDraft,state", url=url)
    if shown["state"] != "CLOSED" and shown["headRefOid"] != head:
        raise Undecided("pull-request-head-changed", url)
    return PullRequest(url, head, shown["state"], shown["isDraft"])


def lost(root: Path) -> bool:
    """Whether the run asked GitHub for a pull request and never wrote the answer down."""
    return (root / run_lifecycle.ASKED).exists()


def github_repo(repository: Path) -> str | None:
    """The GitHub repository a checkout belongs to, from its own configuration alone."""
    if b"origin" not in run_host_git(repository, ["remote"]).splitlines():
        return None
    url = run_host_git(repository, ["config", "--local", "--get", "remote.origin.url"])
    found = re.fullmatch(
        r"(?:https://(?:[^@/]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])"
        r"([\w.-]+/[\w.-]+?)(?:\.git)?/?",
        url.decode().strip(),
    )
    return found[1] if found else None


def on_branch(repo: str, head: str) -> list[dict[str, Any]]:
    """Pull requests from exactly this branch of this owner that nobody has rejected."""
    owner, _, branch = head.rpartition(":")
    owner = owner or repo.split("/")[0]
    rows = github(
        "list",
        f"--repo=github.com/{repo}",
        f"--head={branch}",
        "--state=all",
        "--limit=100",
        "--json=url,body,headRefName,headRefOid,headRepositoryOwner,isDraft,state",
    )
    return [
        row
        for row in rows
        if row["headRefName"] == branch
        and ((row["headRepositoryOwner"] or {}).get("login") or "").lower() == owner.lower()
        and row["state"] != "CLOSED"
    ]


def adopt(
    root: Path, doc: dict[str, Any], branch: str, *, keep: bool = True
) -> PullRequest | None:
    """Find the run's own pull request on GitHub, and write down the receipt it lost.

    Without `keep` it only looks. A run that goes on may still push, and a receipt written now
    would hold its pull request to an earlier commit than the one it ends with.

    Only proof makes it the run's own: the same branch, a head that is a commit this run made,
    and the run's name in that commit and in the pull request. A similar title is no proof."""
    if lost(root):
        asked = run_record.read_json(root / run_lifecycle.ASKED)
        repo, head = asked["github_repo"], asked["head"]
    else:
        # An older version, or a Validator that asked GitHub without the harness.
        repo, head = github_repo(Path(doc["repository"])), branch
        asked = {"repository": doc["repository"], "commit": None, "expected_checks": []}
    if not repo:
        return None
    found = on_branch(repo, head)
    own = [row for row in found if _proven(root, doc, asked, row)]
    if len(own) != 1:
        if found:
            reason = "several-pull-requests" if own else "pull-request-not-proven"
            raise Undecided(reason, found[0]["url"])
        return None
    [row] = own
    url, commit = row["url"], row["headRefOid"]
    if not keep:
        return PullRequest(url, commit, row["state"], row["isDraft"])
    with alone(root):
        track = {"url": url, "head": commit, "expected_checks": asked["expected_checks"]}
        run_lifecycle.store(root / run_lifecycle.TRACK, track)
        (root / run_lifecycle.ASKED).unlink(missing_ok=True)
    return PullRequest(url, commit, row["state"], row["isDraft"], adopted=True)


def _proven(root: Path, doc: dict[str, Any], asked: dict[str, Any], row: dict[str, Any]) -> bool:
    repository, commit = Path(asked["repository"]), row["headRefOid"]
    try:
        made = run_host_git(repository, ["rev-parse", "HEAD"]).decode().strip()
        if commit not in (asked["commit"], made):
            return False
        report = run_record.check_builder(root, doc, repository, commit, pr=row)
        return bool(report["commits"]) and report["status"] == "consistent"
    except (HostGitError, OSError, ValueError):
        return False


@contextmanager
def alone(root: Path) -> Iterator[None]:
    """The run's own watcher holds this at every look, and while it stops the run itself."""
    with ExitStack() as held:
        until = time.monotonic() + defaults.STOP_WAIT
        while True:
            try:
                held.enter_context(run_storage_lock(root, lifecycle=True))
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    raise
                time.sleep(defaults.LOCK_RETRY)
        yield
