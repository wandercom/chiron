"""Shared scripted world for the keeper tests.

Invariant: these helpers only set conditions (what each run looks like, what time it is, how
much disk is free, whether the work source answers) and record the keeper's outward acts on a
run. No expected value comes from here: every expectation in the keeper tests is derived from
the keeper's public contract, and the evidence is what the keeper then does at the real file
work source, in its event log, in its listing and on disk.

What is real and what is a double:

* real: ``harness.keeper.Keeper``, ``FileSource``, ``hold_state``, the file system, git;
* double: ``ScriptedDriver`` stands in for the run driver (no agent, no terminal multiplexer),
  ``Clock`` for time, a plain number for free disk space, ``SwitchableSource`` to make the
  real file source unreachable. Each is passed in at a declared seam; nothing is patched.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from factory_runtime.prepared_request import prepare_queue_handoff
from harness.keeper import (
    FileSource,
    Keeper,
    Observation,
    PullRequest,
    Refused,
    SourceUnavailable,
    StartBlocked,
)
from harness.keeper_validation import Validation

REPO_ROOT = Path(__file__).resolve().parent.parent
TASKS_SCHEMA = "factory-keeper-tasks/1"
EVENT_SCHEMA = "factory-keeper-event/1"
ORDER = ("1-conversation.md", "2-spec.md", "0-read-me-first.md")
SPECIFICATION = "2-spec.md"
APPROVAL = {"by": "owner", "at": "2026-12-28T20:48:00Z", "source": "said in the planning talk"}
NO_KEY = object()
PROBE = "probe-host:probe"
GIB = 2**30
EVENT_KINDS = frozenset({
    "keeper-started", "keeper-stopped", "start", "start-refused", "accepted", "question",
    "restart", "parked", "unparked", "limit", "finished", "failure", "claim-lost", "stop",
    "paused", "unpaused", "say", "sign-in-needed", "disk-low", "source-unreachable",
    "keeper-error", "not-confirmed-stopped", "break-glass", "awaiting-review", "undecided",
    "adopted", "retry",
})
LIVE_STATES = frozenset({"held", "working", "quiet", "waiting", "parked", "limit", "dead", "review",
                         "undecided"})
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
# A string no keeper has a reason to write: scripted faults carry it in their message so a
# test can show the message never reaches the event log.
FAULT_MARKER = "zq7-fault-marker-91c4"
_TEMPORARY_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")


def iso(moment: datetime) -> str:
    """The event timestamp form the contract shows: whole seconds, UTC, a trailing Z."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def is_temporary(path: Path) -> bool:
    """Whether a path sits in one of the folders the contract calls temporary."""
    real = str(path.resolve())
    roots = [*_TEMPORARY_ROOTS]
    if os.environ.get("TMPDIR"):
        roots.append(str(Path(os.environ["TMPDIR"]).resolve()))
    return any(real == root or real.startswith(root.rstrip("/") + "/") for root in roots)


class Clock:
    """An injected clock: time moves only when a test says so."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 28, 21, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


@dataclass
class RunScript:
    """What one run looks like from outside; a test edits this to set a condition."""

    alive: bool = True
    final: bool = False
    progress: str = "p0"
    question: str | None = None
    usage_limit: bool = False
    completed: str | None = None
    completed_commit: str | None = None
    completion_issue: str | None = None


class ScriptedFault(Exception):
    """An error no contract names, raised by the driver double where a test asks for one."""


@dataclass(frozen=True)
class StartCall:
    """One start the keeper asked for, with the task text as it stood at that moment."""

    name: str
    task_file: Path
    repo: Path
    task_text: str


class ScriptedDriver:
    """Run-driver double: scripted observations in, the keeper's acts on runs out.

    Like the real driver it makes the run root under ``HOME/runs/NAME`` when a run starts. A
    started or resumed run is alive until a test (or a stop) says otherwise.
    """

    def __init__(self, home: Path) -> None:
        self.home = home
        self.runs: dict[str, RunScript] = {}
        self.started: list[StartCall] = []
        self.resumed: list[str] = []
        self.delivered: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.confirmed: list[str] = []
        self.foreign_count = 0
        self.sign_in_needed = False
        self.validator_unsupported = False
        self.start_attempts: list[str] = []
        # The task text of every start that was asked for, also of one that then failed.
        self.attempted_texts: dict[str, list[str]] = {}
        self.unobservable: set[str] = set()
        # What GitHub shows of a run that is over: a pull request, or an error to raise.
        self.pulls: dict[str, PullRequest | Exception] = {}
        # The open or merged pull request that GitHub lists for a branch, or an error to raise.
        self.branch_pulls: dict[str, str | Exception] = {}
        # Every question the keeper put to GitHub through this driver, by what it asked about.
        self.asked: list[str] = []
        # (step, run name) pairs whose call fails with an unexpected error
        self.faults: set[tuple[str, str]] = set()
        # What happens elsewhere while a start or resume of the named run is under way.
        self.meanwhile: dict[str, Callable[[], None]] = {}
        # Runs whose launch fails only after something of theirs is already running.
        self.half_launched: set[str] = set()

    def _fault(self, step: str, name: str) -> None:
        if (step, name) in self.faults:
            raise ScriptedFault(f"{FAULT_MARKER}: {step} of {name} broke; token=s3cr3t-value")

    def _launch(self, name: str) -> None:
        self.meanwhile.pop(name, lambda: None)()
        self.runs.setdefault(name, RunScript()).alive = True
        if name in self.half_launched:
            raise ScriptedFault(f"{FAULT_MARKER}: {name} broke after it had begun")

    # -- the declared seam ------------------------------------------------------------------
    def check(self) -> None:
        if self.validator_unsupported:
            raise StartBlocked("validator-unsupported")

    def start(self, name: str, *, task_file: Path, repo: Path) -> None:
        self.start_attempts.append(name)
        if Path(task_file).is_file():
            self.attempted_texts.setdefault(name, []).append(
                Path(task_file).read_text(encoding="utf-8"))
        self._fault("start", name)
        self.check()
        if self.sign_in_needed:
            raise StartBlocked("sign-in")
        text = Path(task_file).read_text(encoding="utf-8")
        (self.home / "runs" / name).mkdir(parents=True, exist_ok=True)
        self.started.append(StartCall(name, Path(task_file), Path(repo), text))
        self.runs[name] = RunScript(alive=False)
        self._launch(name)

    def resume(self, name: str) -> None:
        if self.sign_in_needed:
            raise StartBlocked("sign-in")
        self._fault("resume", name)
        self.resumed.append(name)
        self._launch(name)

    def observe(self, name: str) -> Observation:
        if name in self.unobservable:
            raise RuntimeError(f"cannot read run {name}")
        self._fault("observe", name)
        script = self.runs.get(name, RunScript(alive=False, progress=""))
        return Observation(
            alive=script.alive, final=script.final, progress=script.progress,
            question=script.question, usage_limit=script.usage_limit,
            completed=script.completed, completed_commit=script.completed_commit,
            completion_issue=script.completion_issue,
        )

    def pull_request(self, name: str) -> PullRequest | None:
        self.asked.append(name)
        found = self.pulls.get(name)
        if isinstance(found, Exception):
            raise found
        script = self.runs.get(name)
        if not found and script and script.completed_commit:
            # Its pull request still shows the commit its checks were green on.
            return PullRequest(
                f"https://github.com/fixture/product/pull/{name}", script.completed_commit,
                "OPEN", False, completed=script.completed,
                completed_commit=script.completed_commit)
        return found

    def draft(self, name: str) -> PullRequest | None:
        return None  # its scripted runs never say that their Validator is idle

    def validation(self, name: str, commit: str) -> Validation:
        return Validation("not-validated")  # its scripted runs keep no results

    def recover(self, name: str) -> PullRequest | None:
        return None  # its scripted runs never lose a receipt

    def built(self, repo: Path, branch: str) -> str | None:
        self.asked.append(branch)
        found = self.branch_pulls.get(branch)
        if isinstance(found, Exception):
            raise found
        return found

    def left(self, name: str, url: str | None) -> PullRequest | None:
        """What an old run's own record names, scripted in ``pulls`` like any run's."""
        self.asked.append(name)
        found = self.pulls.get(name)
        if isinstance(found, Exception):
            raise found
        return found

    def deliver(self, name: str, text: str) -> None:
        self._fault("deliver", name)
        self.delivered.append((name, text))

    def stop(self, name: str) -> None:
        self._fault("stop", name)
        if name not in self.runs:
            return  # like the real driver: a run that never launched has nothing to stop
        if self.runs[name].completed or not self.runs[name].alive:
            self.confirmed.append(name)  # a run that has ended is only checked for leftovers
            return
        self.stopped.append(name)
        self.runs[name].alive = False

    def foreign(self) -> int:
        return self.foreign_count

    # -- conditions and readings for tests --------------------------------------------------
    def started_names(self) -> list[str]:
        return [call.name for call in self.started]

    def messages_for(self, name: str) -> list[str]:
        return [text for target, text in self.delivered if target == name]

    def kill(self, name: str) -> None:
        """The run's Validator process is gone and the run was not closed on purpose."""
        self.runs[name].alive = False

    def finish(self, name: str) -> None:
        """The run's required checks are green and its process ended."""
        self.close(name)
        self.runs[name].completed = "required checks green"

    def close(self, name: str) -> None:
        """The run was closed for good, with nothing to show that its task is done."""
        self.runs[name].alive = False
        self.runs[name].final = True

    def progress(self, name: str) -> None:
        """A commit, a message or a test result appeared in the run."""
        script = self.runs[name]
        script.progress = f"{script.progress}+"


class SwitchableSource:
    """The real file work source behind a switch that makes it unreachable."""

    receipts = False

    def __init__(self, inner: FileSource) -> None:
        self.inner = inner
        # The keeper knows a source by this. Behind the switch it is still the same one.
        self.identity = inner.identity
        self.reachable = True

    def _gate(self) -> None:
        if not self.reachable:
            raise SourceUnavailable("the work source is switched off")

    def ready(self) -> list[Any]:
        self._gate()
        return self.inner.ready()

    def claim(self, task_id: str, worker: str, *, branch: str, lease_seconds: int,
              revision: str | None = None, keep: str | None = None) -> None:
        self._gate()
        self.inner.claim(task_id, worker, branch=branch, lease_seconds=lease_seconds,
                         revision=revision, keep=keep)

    def beat(self, task_id: str, worker: str, *, note: str, waiting: bool = False,
             keep: str | None = None) -> None:
        self._gate()
        self.inner.beat(task_id, worker, note=note, waiting=waiting, keep=keep)

    def silent(self) -> list[dict[str, str]]:
        self._gate()
        return self.inner.silent()

    def break_glass(self, task_id: str, *, run: str, by: str, why: str) -> None:
        self._gate()
        self.inner.break_glass(task_id, run=run, by=by, why=why)

    def release(self, task_id: str, worker: str, *, note: str, branch: str,
                stopped: str | None = None) -> None:
        self._gate()
        self.inner.release(task_id, worker, note=note, branch=branch, stopped=stopped)

    def draft(self, task_id: str, worker: str, *, commit: str, link: str | None) -> None:
        self._gate()
        self.inner.draft(task_id, worker, commit=commit, link=link)

    def done(self, task_id: str, worker: str, *, evidence: str,
             stopped: str | None = None, commit: str | None = None) -> None:
        self._gate()
        self.inner.done(task_id, worker, evidence=evidence, stopped=stopped, commit=commit)

    def holder(self, task_id: str) -> str | None:
        self._gate()
        return self.inner.holder(task_id)


class SlowAfterClaim(SwitchableSource):
    """The real file work source, where getting ready takes a while after the next claim."""

    def __init__(self, inner: FileSource, meanwhile: Callable[[], None]) -> None:
        super().__init__(inner)
        self.meanwhile: Callable[[], None] | None = meanwhile

    def claim(self, task_id: str, worker: str, *, branch: str, lease_seconds: int,
              revision: str | None = None, keep: str | None = None) -> None:
        super().claim(task_id, worker, branch=branch, lease_seconds=lease_seconds,
                      revision=revision, keep=keep)
        meanwhile, self.meanwhile = self.meanwhile, None
        if meanwhile:
            meanwhile()


class DiesAtClaim(SwitchableSource):
    """The real file work source, where the keeper's process ends right after its nth claim.

    The first claim takes the task. The second confirms it once the clone is there."""

    def __init__(self, inner: FileSource, nth: int) -> None:
        super().__init__(inner)
        self.remaining = nth

    def claim(self, task_id: str, worker: str, *, branch: str, lease_seconds: int,
              revision: str | None = None, keep: str | None = None) -> None:
        super().claim(task_id, worker, branch=branch, lease_seconds=lease_seconds,
                      revision=revision, keep=keep)
        self.remaining -= 1
        if self.remaining == 0:
            raise SystemExit


class DroppedReplies(SwitchableSource):
    """The real file work source, where one call per named step loses its connection.

    By default the source acts on that call and only the answer goes missing. With
    ``before=True`` the call never reaches it. The caller sees the same thing either way.
    With ``killed=True`` the keeper's own process ends there instead of seeing an error."""

    def __init__(self, inner: FileSource, *steps: str, before: bool = False,
                 killed: bool = False) -> None:
        super().__init__(inner)
        self.killed = killed
        self.steps = list(steps)
        self.before = before
        self.calls: list[tuple[str, str]] = []
        self.revisions: list[str | None] = []

    def _drop(self, step: str, call: Callable[[], None], task_id: str) -> None:
        self.calls.append((step, task_id))
        lost = step in self.steps
        if lost:
            self.steps.remove(step)
        if not (lost and self.before):
            call()
        if lost and self.killed:
            raise SystemExit
        if lost:
            raise SourceUnavailable("the connection was lost")

    def claim(self, task_id: str, worker: str, *, branch: str, lease_seconds: int,
              revision: str | None = None, keep: str | None = None) -> None:
        self.revisions.append(revision)
        self._drop("claim", lambda: super(DroppedReplies, self).claim(
            task_id, worker, branch=branch, lease_seconds=lease_seconds, revision=revision,
            keep=keep), task_id)

    def release(self, task_id: str, worker: str, *, note: str, branch: str,
                stopped: str | None = None) -> None:
        self._drop("release", lambda: super(DroppedReplies, self).release(
            task_id, worker, note=note, branch=branch, stopped=stopped), task_id)

    def done(self, task_id: str, worker: str, *, evidence: str,
             stopped: str | None = None, commit: str | None = None) -> None:
        self._drop("done", lambda: super(DroppedReplies, self).done(
            task_id, worker, evidence=evidence, stopped=stopped, commit=commit), task_id)


class OvertakenSource(SwitchableSource):
    """The real file work source, with another worker that wins a race for named tasks.

    Each time the keeper is offered the ready tasks, the other worker claims the named ones
    through its own real source before the keeper can. The offer the keeper holds is
    honest but already stale, which is the moment between being offered a task and
    claiming it; the refusal the keeper then meets is the real source's own."""

    def __init__(self, inner: FileSource, rival: FileSource, *, worker: str,
                 tasks: tuple[str, ...]) -> None:
        super().__init__(inner)
        self.rival = rival
        self.worker = worker
        self.tasks = tasks
        self.offered: list[list[str]] = []

    def ready(self) -> list[Any]:
        offer = super().ready()
        self.offered.append([task.id for task in offer])
        for task in offer:
            if task.id in self.tasks:
                self.rival.claim(task.id, self.worker, branch=f"keeper/{task.workstream}",
                                 lease_seconds=10**6)
        return offer


def git(repo: Path, *args: str) -> str:
    """Run real git in a scratch repository and return its trimmed output."""
    result = subprocess.run(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, timeout=60,
    )
    return result.stdout.strip()


def make_repository(path: Path) -> Path:
    """A scratch repository with one commit on ``main``."""
    path.mkdir(parents=True)
    git(path, "init", "--quiet", "--initial-branch=main")
    (path / "README.md").write_text("scratch repository\n", encoding="utf-8")
    (path / "app.py").write_text("print('scratch')\n", encoding="utf-8")
    git(path, "add", "README.md", "app.py")
    git(path, "commit", "--quiet", "-m", "first commit")
    return path


def make_remote(repo: Path, path: Path) -> Path:
    """The repository that a checkout was cloned from: what others see, and only what was pushed."""
    git(repo, "clone", "--quiet", "--bare", str(repo), str(path))
    if "origin" not in git(repo, "remote").split():
        git(repo, "remote", "add", "origin", str(path))
    return path


def prepared_request(repo: Path, ticket: str, revision: int, *, push: bool = True,
                     **words: str) -> dict[str, Any]:
    """The producer's own output for one revision, planned for the commit the checkout is at.

    Its task document is committed after that commit, and pushed with it."""
    path = f"requests/{ticket}-{revision}.json"
    core = dict(
        request=dict(id=ticket, revision=revision, source_ref="thread-7",
                     source_state="verified", evidence_sha256="a" * 64),
        target=dict(repository_id="shop", commit=git(repo, "rev-parse", "HEAD"),
                    tree=git(repo, "rev-parse", "HEAD^{tree}")),
        plan={**dict(capability=f"Show the fee, take {revision}.", architecture="Only the app.",
                     testing="With and without a fee."), **words},
        spec_identity=dict(goal="See the fee.", contract="Same total.", risk="None known."))
    (repo / "requests").mkdir(exist_ok=True)
    (repo / path).write_text(json.dumps(dict(core, schema="factory-prepared-task-document/1")))
    git(repo, "add", path)
    git(repo, "commit", "--quiet", "-m", f"Request revision {revision}")
    if push:
        git(repo, "push", "--quiet", "origin", "HEAD:main")
    document = dict(repository_id="shop", commit=git(repo, "rev-parse", "HEAD"), path=path,
                    sha256=sha256_file(repo / path))
    return prepare_queue_handoff(
        dict(core, schema="factory-prepared-request/3", task_document_ref=document),
        repository=repo, repository_id="shop")


def handover_files(label: str) -> dict[str, str]:
    """Distinct handover texts per build, with the awkward bytes a careless copy would lose."""
    return {
        "1-conversation.md": (
            f"# Conversation about {label}\n\n"
            f"Owner: an empty basket for {label} is allowed and totals zero.\n"
            "  an indented line\twith a tab and trailing spaces  \n\n"
            f"```sh\necho \"{label}\" && true\n```\n"
            "Umlaut \u00fc, \u65e5\u672c\u8a9e and an em dash \u2014 all kept.\n"
        ),
        "2-spec.md": (
            f"# Specification for {label}\n\n"
            f"1. Build the {label} total.\n2. Stop when the checks pass.\n"
        ),
        "0-read-me-first.md": f"Read me first ({label}).\nThis file has no final newline",
    }


def make_handover(directory: Path, label: str) -> Path:
    """A handover folder as an owner would leave it: ordinary, world-readable modes."""
    directory.mkdir(parents=True)
    directory.chmod(0o755)
    for name, text in handover_files(label).items():
        target = directory / name
        target.write_bytes(text.encode("utf-8"))
        target.chmod(0o644)
    return directory


def tree_snapshot(folder: Path, *, index: bool = False) -> dict[str, object]:
    """Every file under a folder, byte for byte, with what kind of entry each path is.

    Unless ``index`` is asked for, one file is left out: git's own ``index``. Any reader that
    asks git whether a checkout is clean may have git refresh the file times cached there,
    which changes those bytes without changing anything a person would call the checkout's
    content. What the index says is compared through git instead (see ``checkout_state``)."""
    seen: dict[str, object] = {}
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if relative == ".git/index" and not index:
            continue
        if path.is_symlink():
            seen[relative] = ("link", os.readlink(path))
        elif path.is_dir():
            seen[relative] = "dir"
        else:
            seen[relative] = path.read_bytes()
    return seen


def checkout_state(repo: Path) -> dict[str, str]:
    """What git says about a checkout: where it is, every ref, and what is unsaved."""
    return {
        "head": git(repo, "rev-parse", "HEAD"),
        "branch": git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
        "refs": git(repo, "for-each-ref"),
        "status": git(repo, "status", "--porcelain", "--untracked-files=all"),
        "staged": git(repo, "diff", "--cached", "--name-only"),
    }


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_events(home: Path, kind: str | None = None) -> list[dict[str, Any]]:
    """Every event in the keeper's log, one JSON object per line, optionally of one kind."""
    log = home / "events.jsonl"
    if not log.exists():
        return []
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    return [event for event in events if kind is None or event["kind"] == kind]


class World:
    """One keeper home, its scripted runs, a shared tasks file, a clock and a scratch repo."""

    def __init__(self, root: Path, *, worker: str = "host-a:keeper") -> None:
        self.root = root
        self.home = root / "keeper-home"
        self.worker = worker
        self.tasks_path = root / "work" / "tasks.json"
        self.repo = make_repository(root / "origin")
        # What others see. A start comes from here, and only what was pushed is in it.
        self.remote = make_remote(self.repo, root / "remote.git")
        self.clock = Clock()
        self.driver = ScriptedDriver(self.home)
        self.free_bytes = 100 * GIB
        self.entries: list[dict[str, Any]] = []
        self.completion: str | None = None
        self.tasks_path.parent.mkdir(parents=True)
        self.write_tasks()

    def sibling(self, name: str, worker: str) -> World:
        """A second keeper site (own home and runs) on the same tasks file and clock."""
        other = copy.copy(self)
        other.home = self.root / name
        other.worker = worker
        other.driver = ScriptedDriver(other.home)
        return other

    # -- the approved-tasks file ------------------------------------------------------------
    def add_task(self, task_id: str, workstream: str, *, after: tuple[str, ...] = (),
                 approval: Any = APPROVAL, order: tuple[str, ...] = ORDER,
                 completion: Any = NO_KEY, repo: Path | None = None) -> dict[str, Any]:
        handover = make_handover(self.root / "handover-sources" / task_id, workstream)
        entry: dict[str, Any] = {
            "id": task_id, "workstream": workstream, "title": f"Build {workstream}",
            "repo": str(repo if repo is not None else self.repo), "goal": "g1",
            "after": list(after),
            "specification": {"file": SPECIFICATION,
                              "sha256": sha256_file(handover / SPECIFICATION)},
            "handover": {"dir": str(handover), "order": list(order)},
        }
        if approval is not NO_KEY:
            entry["approval"] = approval
        if completion is not NO_KEY:
            entry["completion"] = completion
        self.entries.append(entry)
        self.write_tasks()
        return entry

    def write_tasks(self) -> None:
        document: dict[str, Any] = {"schema": TASKS_SCHEMA, "tasks": self.entries}
        if self.completion is not None:
            document["completion"] = self.completion
        self.tasks_path.write_text(json.dumps(document, indent=1), encoding="utf-8")

    def handover_source(self, task_id: str) -> Path:
        return self.root / "handover-sources" / task_id

    # -- the work source, seen by this keeper and by other workers ---------------------------
    def source(self) -> FileSource:
        return FileSource(self.tasks_path, clock=self.clock)

    def ready_ids(self) -> list[str]:
        return [task.id for task in self.source().ready()]

    def holder(self, task_id: str) -> str | None:
        """Who holds a task, asked the way another worker would find out: by claiming it."""
        probe = self.source()
        try:
            probe.claim(task_id, PROBE, branch="probe", lease_seconds=1)
        except Refused as refusal:
            if refusal.reason == "held-by":
                return refusal.detail["holder"]
            return f"<{refusal.reason}>"
        probe.release(task_id, PROBE, note="probe only", branch="probe")
        return None

    # -- the keeper under test ---------------------------------------------------------------
    def keeper(self, *, source: Any = None, **settings: Any) -> Keeper:
        settings.setdefault("allow_temporary_home", True)
        return Keeper(
            self.home, source if source is not None else self.source(), self.driver,
            worker=self.worker, clock=self.clock,
            disk_free=lambda _path: self.free_bytes, **settings,
        )

    def pass_time(self, keeper: Keeper, seconds: int, *, step: int = 100) -> None:
        """Let time go by in steps shorter than a sleep gap, with one keeper pass per step."""
        elapsed = 0
        while elapsed < seconds:
            self.clock.advance(min(step, seconds - elapsed))
            elapsed += step
            keeper.tick()

    def events(self, kind: str | None = None) -> list[dict[str, Any]]:
        return read_events(self.home, kind)

    def event_log_text(self) -> str:
        """The event log exactly as written, for showing a string is nowhere in it."""
        return (self.home / "events.jsonl").read_text(encoding="utf-8")

    def give_up(self, task_id: str, workstream: str) -> None:
        """A person breaks the glass on this keeper's run, at the end of its lease.

        It goes through a source whose clock is a year ahead, so this keeper's stays put."""
        later = Clock()
        later.now = self.clock() + timedelta(days=365)
        run = json.loads((self.home / "keeper.json").read_text())["runs"][workstream]["run"]
        FileSource(self.tasks_path, clock=later).break_glass(
            task_id, run=run, by="ada", why="taken back")

    def before_runs_had_names(self) -> None:
        """Leave the keeper's state and the claims as the version before run names wrote them."""
        path = self.home / "keeper.json"
        state = json.loads(path.read_text())
        for row in [*state["runs"].values(), *state["pending"].values()]:
            row.pop("run")
            row.pop("stopped", None)
        path.write_text(json.dumps(state))
        path = self.tasks_path.with_name(self.tasks_path.name + ".claims")
        claims = json.loads(path.read_text())
        for record in claims.values():
            record["keep"] = bool(record.get("keep"))
            record.pop("break_glass", None)
        path.write_text(json.dumps(claims))

    def hand_to(self, task_id: str, workstream: str, other: str) -> None:
        """The task is taken from this keeper and given to another worker at the source."""
        self.give_up(task_id, workstream)
        self.source().claim(task_id, other, branch=f"keeper/{workstream}",
                            lease_seconds=10**6)

    def run(self, keeper: Keeper, workstream: str) -> dict[str, Any]:
        """One workstream's entry in the keeper's listing."""
        matches = [run for run in keeper.list()["runs"] if run["workstream"] == workstream]
        assert len(matches) == 1, f"expected one listed run named {workstream}: {matches}"
        return matches[0]

    def states(self, keeper: Keeper) -> dict[str, str]:
        return {run["workstream"]: run["state"] for run in keeper.list()["runs"]}

    def start_working(self, keeper: Keeper, *workstreams: str) -> None:
        """One pass to start what is ready, then accept the named builds so they work."""
        keeper.tick()
        for name in workstreams:
            keeper.accept(name, by="owner", source="explained back in the planning talk")
        keeper.tick()


def child_environment(base: dict[str, str]) -> dict[str, str]:
    """A child process environment that imports the same code this test process imported.

    Only the import path is added to the declared fixture environment; nothing ambient."""
    return {**base, "PYTHONPATH": os.pathsep.join(entry for entry in sys.path if entry)}


def _remove(path: Path) -> None:
    path.unlink()


def _write(text: str):
    def damage(path: Path) -> None:
        path.write_text(text, encoding="utf-8")
    return damage


# Each way the approved-tasks file can stop being readable, with the cause the keeper reports.
BROKEN_TASK_FILES = {
    "missing": (_remove, "missing-file"),
    "not-json": (_write('{"schema": "factory-keeper-tasks/1", "tasks": [oops'), "invalid-file"),
    "wrong-schema": (_write(json.dumps({"schema": "factory-keeper-tasks/9", "tasks": []})),
                     "invalid-file"),
    "wrong-shape": (_write(json.dumps({"schema": TASKS_SCHEMA, "tasks": {"t1": "alpha"}})),
                    "invalid-file"),
}


def keeper_command(*args: str) -> list[str]:
    """The ``factory keeper`` command line through the package's declared entry point."""
    boot = ("import sys; from factory_runtime.cli import main; "
            "sys.argv[0] = 'factory'; raise SystemExit(main())")
    return [sys.executable, "-c", boot, *args]
