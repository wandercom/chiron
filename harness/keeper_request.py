"""Take what a run starts from out of its repository's own remote, or hold the task.

A prepared request names the commit its work starts from, and a task document at an exact commit,
path and digest. A person approved those, so nothing else may stand in for them: not the local
checkout, not a branch that moved, and not a document that only has the right name.

Any other task starts at the tip of the remote's default branch. It can have waited for a merge,
which is there when the task is offered, and in the local checkout only once somebody pulls.

What comes from the remote is kept in a repository of the keeper's own, apart from the checkout.
An object that is in there was on the remote, which its presence in a checkout never shows.
"""

import hashlib
import os
import re
import signal
import subprocess
from pathlib import Path

from factory_runtime.host_git import OBJECT_ID, HostGitError, run_host_git
from factory_runtime.prepared_request import TaskDocumentMissing, receipt_document
from harness import keeper_settings as defaults
from harness.keeper_prepare import Base, behind, origin_url
from harness.keeper_source import Refused, Task

DEFAULT_BRANCH = re.compile(r"ref: (refs/heads/[^\s:*?^~\[\\]+)\tHEAD")
WHOLE = "refs/approved/"
NO_ANSWER = "remote-unreachable"


def obtain(home: Path, task: Task) -> Base:
    """The commit and document a prepared request names, or the remote's newest, or `Refused`."""
    receipt = task.prepared
    if task.request is not None and receipt is None:
        raise Refused("offer-changed")  # Noted by a version that kept no receipt with a claim.
    url = origin_url(task.repo)
    if not url:
        raise Refused("no-remote")
    name = hashlib.sha256(url.encode(errors="surrogateescape")).hexdigest()
    kept = home / defaults.ORIGINS / name[: defaults.NAME_DIGEST_LENGTH]
    kept.parent.mkdir(mode=0o700, exist_ok=True)
    run_host_git(home, ["init", "--quiet", str(kept)])
    run_host_git(kept, ["config", "--local", "remote.origin.url", url])
    # Asked each time, so that a remote nobody can reach holds the task whatever is kept here.
    answer = _remote(kept, "ls-remote", "--symref", "origin", "HEAD", timeout=defaults.ASK_REMOTE)
    if answer is None:
        raise Refused(NO_ANSWER)
    default = DEFAULT_BRANCH.match(answer)
    if not default:
        raise Refused("no-default-branch")
    branch = default[1]
    known = run_host_git(kept, ["for-each-ref", "--format=%(refname)", "refs/heads"])
    for name in known.decode().splitlines():
        if name != branch:  # Renamed there, and the old name can be in the way of the new one.
            run_host_git(kept, ["update-ref", "-d", name])
    if not _fetch(kept, branch, branch):
        raise Refused(NO_ANSWER)
    run_host_git(kept, ["symbolic-ref", "HEAD", branch])
    tip = run_host_git(kept, ["rev-parse", "--verify", f"{branch}^{{commit}}"]).decode().strip()
    if receipt is None:
        return Base(kept, tip, 0)
    document = receipt.get("task_document_ref")
    base = receipt["commit"]
    for commit in (base, *([document["commit"]] if document else [])):
        if not OBJECT_ID.fullmatch(commit) or not (
            _has(kept, commit) or (_fetch(kept, commit, WHOLE + commit) and _has(kept, commit))
        ):
            raise Refused("commit-not-on-remote")
    try:
        text = receipt_document(kept, receipt) if document else None
    except TaskDocumentMissing as exc:
        raise Refused("document-missing") from exc
    except ValueError as exc:
        raise Refused("document-mismatched") from exc
    return Base(kept, base, behind(kept, base, tip), text)


def _has(repository: Path, commit: str) -> bool:
    """Whether a commit came whole. A fetch that was cut off can leave one without its files."""
    try:
        found = run_host_git(
            repository, ["rev-parse", "--verify", f"{WHOLE}{commit}^{{commit}}"])
    except HostGitError:
        return False
    return found.decode().strip() == commit


def _fetch(repository: Path, what: str, name: str) -> bool:
    """Fetch under a name, which Git gives only to something that arrived whole."""
    answer = _remote(repository, "-c", "gc.autoDetach=false", "-c", "maintenance.autoDetach=false",
                     "fetch", "--quiet", "--no-write-fetch-head", "--update-head-ok", "origin",
                     f"+{what}:{name}", timeout=defaults.FETCH)
    if answer is None:
        for partial in (repository / ".git" / "objects" / "pack").glob("tmp_*"):
            partial.unlink(missing_ok=True)
    return answer is not None


def _remote(repository: Path, *arguments: str, timeout: float) -> str | None:
    """Ask the remote as the operator would, or None if that fails.

    Unlike `run_host_git` this takes the operator's own Git configuration, because that is where
    the way to sign in is. It runs only in the keeper's own repository, never in one that an agent
    or a checkout could have configured, and nobody is there to answer a prompt."""
    try:
        with subprocess.Popen(
            ["git", f"--git-dir={repository / '.git'}", *arguments], cwd=repository,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, start_new_session=True,
        ) as asked:
            try:
                answer, _ = asked.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(asked.pid, signal.SIGKILL)  # With the helpers that hold the connection.
                return None
    except OSError:
        return None
    return None if asked.returncode else answer.decode(errors="replace")
