"""Ask GitHub what became of the pull request a run left behind.

A run that is over has either left its work in a pull request or left nothing. Only GitHub
can say which, and where its answer settles nothing the task is held under the name of the
doubt. It is never called failed, or built again, on a guess.
"""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
