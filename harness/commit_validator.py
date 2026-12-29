"""Validate finished builds for the ledger, as somebody who never held them.

This program runs on an account of its own, with its own name and token in the ledger. It looks
for tasks whose builder recorded a draft and that nobody independent has validated, runs the
owner's checks on that exact commit, and records a ``validated`` receipt if every job passed. It
reads the task, the draft and the commit, and nothing that the keeper or a run wrote.

The ledger only takes validations that passed, so any other verdict stays here and the task stays
held there. Verdicts are kept: a restart sends the one it already has, and never decides the same
commit a second time."""

import argparse
import fcntl
import http.client
import json
import os
import re
import signal
import sys
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

# Direct CLI invocation must use the package beside this script, even outside the checkout.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import commit_validator_judge as judging
from harness import commit_validator_separation as separation
from harness import keeper_settings as defaults
from harness.commit_validator_judge import FetchFailed, Job, Repo, Verdict
from harness.commit_validator_sandbox import Sandbox, SandboxRefused, program
from harness.commit_validator_separation import NotSeparate
from harness.keeper_source import locked, now, save, stamp

DEFAULT_HOME = Path("~/.local/state/factory/commit-validator")
EVERY = 60
TRIES = 3
MAX_ANSWER = 64 * 1024 * 1024
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
Ask = Callable[[str, dict[str, str] | None], tuple[int, dict[str, Any]]]


class Unanswered(Exception):
    """The ledger gave no answer that can be read, so nothing is known to have happened."""


class Refused(Exception):
    """The ledger said no, and gave its reason."""


@dataclass(frozen=True)
class Settings:
    """What the owner of this machine decided. The keeper's account can't change the file."""

    url: str
    token_file: Path
    name: str
    builders: Mapping[str, str]  # A builder's name in the ledger, and its account here.
    repos: Mapping[str, Repo]
    ledger_account: str | None = None  # Who runs the ledger here. Only an http address needs it.

    @property
    def door(self) -> tuple[str, int]:
        parts = urlsplit(self.url)
        return parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)

    @property
    def plain(self) -> bool:
        return urlsplit(self.url).scheme != "https"


def load(path: Path) -> Settings:
    """Read the settings. One that is missing or unknown is refused, never guessed."""
    try:
        row = json.loads(path.read_text())
        repos = {name: _repo(repo) for name, repo in row.pop("repos").items()}
        settings = Settings(
            repos=repos, token_file=Path(os.path.abspath(
                Path(row.pop("token_file")).expanduser())), **row)
        words = [settings.name, settings.url, *settings.builders, *settings.builders.values()]
        if not repos or not settings.builders or not all(_word(word) for word in words):
            raise ValueError("url, name, builders and repos must all be given")
        if settings.plain and settings.door[0] not in defaults.LOOPBACK:
            raise ValueError("the ledger's address needs https unless it is on this machine")
        if settings.plain and not _word(settings.ledger_account):
            raise ValueError("an http address needs ledger_account, the account that serves it")
        return settings
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ValueError(f"the settings in {path.name} are not usable: {error}") from error


def _repo(row: dict[str, Any]) -> Repo:
    jobs = tuple(Job(command=tuple(job.pop("command")), **job) for job in row.pop("jobs"))
    repo = Repo(
        jobs=jobs, protected=_words(row.pop("protected")), tests=_words(row.pop("tests")),
        readable=tuple(Path(path) for path in _words(row.pop("readable", []))), **row)
    for job in jobs:
        if (not _word(job.name) or not job.command or not all(map(_word, job.command))
                or type(job.seconds) is not int or job.seconds < 1):
            raise ValueError("a job needs a name, a command as a list, and whole seconds")
    if len({job.name for job in jobs}) != len(jobs) or not any(job.reports for job in jobs):
        raise ValueError(f"jobs need different names, and one must write its tests to "
                         f"{judging.REPORT}")
    if not repo.protected:
        raise ValueError("protected must name the files that decide how the tests run")
    if not _word(repo.remote) or repo.remote.startswith("-") or not _word(repo.base):
        raise ValueError("remote and base must be given")
    if not all(path.is_absolute() for path in repo.readable):
        raise ValueError("readable takes absolute paths")
    if not all(isinstance(text, str) for pair in repo.environment.items() for text in pair):
        raise ValueError("environment takes text")
    return repo


def _word(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _words(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(map(_word, value)):
        raise ValueError("expected a list of text")
    return tuple(value)


def service(settings: Settings, by: separation.Builders) -> Ask:
    """One request, with the token read for it and sent only to who is known to serve there.

    No proxy and no redirect is followed. Either would hand the token to another address."""
    host, port = settings.door
    prefix = urlsplit(settings.url).path.rstrip("/")
    owner = settings.plain and separation.ledger_account(settings.ledger_account or "", by)

    def serving() -> None:
        if settings.plain and not separation.listening(port, owner):
            raise Unanswered(f"no account is seen to serve port {port}")

    def ask(path: str, body: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        kind = http.client.HTTPConnection if settings.plain else http.client.HTTPSConnection
        connection = kind(host, port, timeout=defaults.SOCKET_TIMEOUT)
        try:
            # Before and after, so that nobody can have stepped in between.
            serving()
            connection.connect()
            serving()
            connection.request(
                "GET" if body is None else "POST", f"{prefix}/v1/{path}",
                None if body is None else json.dumps(body).encode(),
                {"Authorization": "Bearer " + settings.token_file.read_text().strip(),
                 "Content-Type": "application/json"})
            answered = connection.getresponse()
            status, answer = answered.status, json.loads(answered.read(MAX_ANSWER))
        except (OSError, ValueError, RecursionError, http.client.HTTPException) as error:
            raise Unanswered(type(error).__name__) from error
        finally:
            connection.close()
        if not isinstance(answer, dict):
            raise Unanswered("the answer is no JSON object")
        return status, answer

    return ask


@dataclass(frozen=True)
class Work:
    """One commit of one task, as far as it decides whether an earlier verdict still counts."""

    task: str
    repo: str
    commit: str
    builder: str
    # A new revision or a question asked again makes the ledger drop what was checked before.
    revision: int | None
    decisions: Mapping[str, int]


def work(task: dict[str, Any], builders: Collection[str]) -> tuple[Work | None, bool]:
    """The draft of a task, and whether somebody who doesn't build here has validated it."""
    receipts = task.get("receipts", [])
    drafts = [row for row in receipts if row["kind"] == "draft"]
    if not drafts or task["evidence"]:
        return None, False
    decisions = {row["decision"]: row["revision"] for row in task.get("decisions", [])}
    last = drafts[-1]
    found = Work(task["id"], task["repo"], last["commit"], last["by"], task.get("revision"),
                 decisions)
    return found, any(
        row["kind"] == "validated" and row["commit"] == found.commit
        and not among(row["by"], (found.builder, *builders))
        and all(row.get("decisions", {}).get(key, 0) >= at for key, at in decisions.items())
        for row in receipts)


def among(name: str, names: Iterable[str]) -> bool:
    return separation.plain(name) in map(separation.plain, names)


@dataclass
class Validator:
    settings: Settings
    home: Path
    ask: Ask
    # Raises unless this account is still separate. Asked before every new verdict and receipt.
    separate: Callable[[], None]
    judge: Callable[[Repo, str, Path, Path], Verdict] = judging.judge
    clock: Callable[[], datetime] = now
    told: dict[str, dict[str, Any]] = field(default_factory=dict)

    def tick(self) -> bool:
        """Look at every task once. False if the ledger left something refused or unanswered."""
        settled = True
        for name, repo in self.settings.repos.items():
            try:
                rows = self._ask(f"views/repo/{quote(name, safe='')}")["order"]
                tasks = [row["task"] for row in rows]
            except NotSeparate:
                raise
            except Exception as error:
                settled = self.tell(f"every task of {name}", {
                    "state": "not-recorded", "why": _why(error)})
                continue
            for task in tasks:
                settled &= self._look(task, name, repo)
        return settled

    def _look(self, task: str, name: str, repo: Repo) -> bool:
        try:
            shown = self._ask("task/show", task=task)["task"]
            found, validated = work(shown, self.settings.builders)
            if found is None or validated or found.repo != name:
                return True
            known = {"commit": found.commit, "revision": found.revision}
            if not among(found.builder, self.settings.builders):
                self.tell(task, {**known, "state": "held", "why": "unknown-builder",
                                 "detail": [found.builder]})
                return True
            if not COMMIT.fullmatch(found.commit):
                raise ValueError("the draft names no commit")
            if any(row["start"] is not True for row in shown.get("decisions", [])):
                self.tell(task, {**known, "state": "waiting", "why": "waits-on-decision"})
                return True
            verdict, folder = self._verdict(found, repo)
            told = {**known, "state": verdict.state, "why": verdict.reason,
                    "jobs": list(verdict.jobs), "detail": list(verdict.detail),
                    "kept": str(folder)}
            if verdict.passed:
                self._record(found, verdict)
                told["state"] = "validated"
            self.tell(task, told)
            return True
        except (NotSeparate, SandboxRefused):
            raise
        except Exception as error:
            # Whatever one commit brings about here, the next task still gets its turn.
            return self.tell(task, {"state": "not-recorded", "why": _why(error)})

    def _verdict(self, found: Work, repo: Repo) -> tuple[Verdict, Path]:
        """The kept verdict on this work under these checks, or a new one."""
        folder = self.home / "verdicts" / judging.digest(
            [self.settings.url, asdict(found), repo.digest])
        file = folder / "verdict.json"
        if file.exists():
            row = json.loads(file.read_bytes())["verdict"]
            return Verdict(row["state"], row["reason"], tuple(row["jobs"]),
                           tuple(row["detail"]), row["base"]), folder
        self.separate()
        folder.mkdir(mode=0o700, exist_ok=True)
        verdict = self._tried(found, repo, folder)
        save(file, dict(work=asdict(found), verdict=asdict(verdict), at=stamp(self.clock())))
        return verdict, folder

    def _tried(self, found: Work, repo: Repo, folder: Path) -> Verdict:
        """Judge it, unless it has already brought this program down as often as that is allowed.

        A commit can be made to exhaust whatever looks at it. Without a count it would be the
        first thing again after every restart, and nothing after it would get a turn."""
        file = folder / "tries.json"
        tries = json.loads(file.read_bytes())["tries"] if file.exists() else 0
        if tries >= TRIES:
            return Verdict("held", "never-finished", detail=(f"{tries} tries",))
        save(file, {"tries": tries + 1})
        try:
            verdict = self.judge(repo, found.commit, self.home, folder)
        except (FetchFailed, SandboxRefused, SystemExit, KeyboardInterrupt):
            save(file, {"tries": tries})  # The commit had no part in that.
            raise
        file.unlink()
        return verdict

    def _record(self, found: Work, verdict: Verdict) -> None:
        """Give the receipt if the ledger still asks for what was judged, and see that it is in."""
        self.separate()
        shown = self._ask("task/show", task=found.task)["task"]
        current, _ = work(shown, self.settings.builders)
        if current != found:
            raise Refused("the-task-moved-on")
        answer = self._ask("receipt/validated", task=found.task, by=self.settings.name,
                           commit=found.commit, jobs=json.dumps(verdict.jobs))
        receipt = answer.get("receipt")
        expected = {"kind": "validated", "commit": found.commit, "by": self.settings.name,
                    "jobs": list(verdict.jobs)}
        if not isinstance(receipt, dict) or expected != {key: receipt.get(key) for key in expected}:
            raise Unanswered("the ledger recorded something else")

    def _ask(self, path: str, **body: str) -> dict[str, Any]:
        status, answer = self.ask(path, body or None)
        if status == 200 and answer.get("ok") is True:
            return answer
        if isinstance(answer.get("reason"), str):
            raise Refused(answer["reason"])
        raise Unanswered(f"{status} {answer.get('error')} {answer.get('message', '')}".strip())

    def tell(self, about: str, row: dict[str, Any]) -> bool:
        """Say what changed, once, on standard output and in the log. Always False."""
        if self.told.get(about) != row:
            self.told[about] = row
            line = json.dumps({"at": stamp(self.clock()), "task": about, **row})
            print(line, flush=True)
            with (self.home / "events.jsonl").open("a") as log:
                log.write(line + "\n")
        return False


def _why(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def separate(settings: Settings, path: Path, home: Path) -> None:
    """Every check that this is not the builder. The first that fails or can't be made raises."""
    by = separation.builders(settings.builders.values())
    separation.keepers_are_known(by)
    separation.private(settings.token_file)
    repos = settings.repos.values()
    separation.own_program(
        by, [settings.token_file, path, home, program(),
             *(word for repo in repos for word in repo.programs)],
        {folder for repo in repos for folder in repo.folders})
    separation.identity(service(settings, by), settings.name, settings.builders)
    for name, repo in settings.repos.items():
        with judging.scratch(home) as folder:
            try:
                Sandbox(repo.readable, repo.environment).prove(
                    folder, settings.token_file, [settings.door], home / "events.jsonl")
            except SandboxRefused as error:
                raise SandboxRefused(f"{name}: {error}") from error


def prepare(home: Path) -> None:
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    for name in ("repos", "bases", "verdicts", "work"):
        (home / name).mkdir(mode=0o700, exist_ok=True)
    (home / "events.jsonl").touch(mode=0o600)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="factory commit-validator", description=__doc__)
    commands = root.add_subparsers(dest="action", required=True)
    for action, text in (("check", "show that this account is separate, and stop"),
                         ("run", "check that, then validate finished builds")):
        command = commands.add_parser(action, help=text)
        command.add_argument("--settings", type=Path, required=True)
        command.add_argument("--home", type=Path, default=DEFAULT_HOME)
        if action == "run":
            command.add_argument("--once", action="store_true")
            command.add_argument("--every", type=float, default=EVERY)
    return root


def _run(args: argparse.Namespace) -> int:
    os.umask(0o077)
    path = Path(os.path.abspath(args.settings.expanduser()))
    home = args.home.expanduser().resolve()
    settings = load(path)
    by = separation.builders(settings.builders.values())
    prepare(home)
    with locked(home / defaults.RUN_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB):
        for left in (home / "work").iterdir():
            judging.clear(left)
        separate(settings, path, home)
        print(json.dumps({"at": stamp(now()), "separate": True, "name": settings.name,
                          "builders": sorted(settings.builders)}), flush=True)
        if args.action == "check":
            return 0
        validator = Validator(settings, home, service(settings, by),
                              lambda: separate(settings, path, home))
        # Raising ends a job that is running. Its commit has no verdict yet and is judged again.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        while True:
            settled = validator.tick()
            if args.once:
                return 0 if settled else 75
            time.sleep(args.every)


def main(argv: list[str]) -> int:
    try:
        return _run(parser().parse_args(argv))
    except (NotSeparate, SandboxRefused) as error:
        print(f"factory commit-validator: refused: {error}", file=sys.stderr)
        return 77
    except Unanswered as error:
        print(f"factory commit-validator: the ledger did not answer: {error}", file=sys.stderr)
        return 75
    except BlockingIOError:
        print("factory commit-validator: one is already running there", file=sys.stderr)
        return 75
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as error:
        print(f"factory commit-validator: failed: {error}", file=sys.stderr)
        return 70


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
