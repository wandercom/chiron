"""Only a verified run record can select the private socket and process tree to retire."""

import codecs
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from factory_runtime.host_git import run_host_git
from harness import (
    agents,
    keeper_pull,
    keeper_validation,
    lane_dialogue,
    lane_watchdog,
    model_settings,
    run_lifecycle,
    run_record,
    seat_attention,
)
from harness import keeper_settings as defaults
from harness.keeper_prepare import remember, remembered, seen_path
from harness.keeper_source import read
from harness.native_session import EVENT_LIMIT


class StartBlocked(Exception):
    """No run can start on this machine now: `sign-in`, `validator-unsupported`, or
    `setup-refused` from a driver whose own setup has to be put right first."""

    def __init__(self, kind: str, **detail: str) -> None:
        self.kind, self.detail = kind, detail
        super().__init__(kind)


@dataclass(frozen=True)
class Observation:
    alive: bool
    final: bool
    progress: str
    question: str | None
    usage_limit: bool
    completed: str | None = None
    completed_commit: str | None = None
    completion_issue: str | None = None
    # Whether the Validator can have explained the job back. None if the driver can't tell.
    explained: bool | None = None
    # Whether the Validator's own session says that its turn is over, and that none of its own
    # background work is left to start the next one.
    turn_over: bool = False
    idle: bool = False


@dataclass(frozen=True)
class Completion:
    evidence: str | None
    commit: str | None
    issue: str | None = None


def completion(root: Path) -> Completion | None:
    """Only green required checks complete a run. Being closed or exiting proves nothing."""
    terminal = read(root / run_lifecycle.TERMINAL, {})
    if terminal.get("outcome") == "ci-green":
        found = terminal.get("evidence")
    else:
        # A close can beat the watcher's next look at the checks.
        found = run_lifecycle.green(root)
    if not isinstance(found, dict):
        if terminal.get("outcome") == "ci-green":
            return Completion(None, None, "completion-evidence-invalid")
        return None
    # This is CI evidence, not an independent Synedrion validation. The ledger
    # decides whether its own draft and validation receipts qualify this commit.
    pr = found.get("pr")
    if not isinstance(pr, dict):
        return Completion(None, None, "completion-evidence-invalid")
    url, head = pr.get("url"), pr.get("head")
    if not isinstance(url, str) or not isinstance(head, str):
        return Completion(None, None, "completion-evidence-invalid")
    evidence = f"required checks green on {url} at {head}"
    # An older local source may have only the descriptive terminal evidence,
    # before either the track file or the structured check list existed.
    # Contradictory present metadata must never be treated as that legacy case.
    track_path = root / run_lifecycle.TRACK
    if "checks" not in found and not track_path.exists():
        return Completion(evidence, None)
    track = read(track_path, {})
    checks = found.get("checks")
    if (
        not run_lifecycle.PR_URL.fullmatch(url) or not run_lifecycle.SHA.fullmatch(head)
        or not isinstance(track, dict) or track.get("url") != url or track.get("head") != head
        or not isinstance(checks, list) or not checks
        or any(not isinstance(check, dict) or not check.get("name")
               or check.get("state") != "SUCCESS" for check in checks)
    ):
        return Completion(None, None, "completion-evidence-invalid")
    return Completion(evidence, head)


def final(root: Path) -> bool:
    if (root / defaults.INBOX_STOP).exists():
        return True
    terminal = read(root / run_lifecycle.TERMINAL, {})
    return bool(
        terminal
        and (
            terminal.get("reason") != "validator-exited" or terminal.get("outcome") != "incomplete"
        )
    )


def _turns(root: Path) -> int:
    """Only a completed turn counts, even when hooks append unrelated notifications."""
    try:
        descriptor = os.open(root / defaults.VALIDATOR_EVENTS,
                             os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return 0
    with os.fdopen(descriptor, "rb") as stream:
        return sum(_completed_turn(stream, part)
                   for part in iter(lambda: stream.readline(EVENT_LIMIT), b""))


def _completed_turn(stream: BinaryIO, part: bytes) -> bool:
    if not part.endswith(b"\n"):
        part = _compact_event(stream, part)
    if not part:
        return False
    try:
        row = json.loads(part)
    except ValueError:
        return False
    return isinstance(row, dict) and row.get("event") == "Stop"


# Native hook rows have a fixed set of fields, but string values and JSON padding
# can span any number of reads. Only "event" and "Stop" need exact string content.
_STRING_BODY = re.compile(r'(?:[^"\\\x00-\x1f]++|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*+')
_OUTSIDE_STRING = re.compile(r'[^"]*')


def _compact_event(stream: BinaryIO, part: bytes) -> bytes:
    """Drain through LF even if the row is malformed. Never accept a partial tail."""
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    row = bytearray()
    quoted = False
    carry = ""
    valid = True
    while part:
        complete = part.endswith(b"\n")
        if valid:
            try:
                text = carry + decoder.decode(part, final=complete)
                fragment, quoted, carry = _compact_fragment(text, quoted)
                row.extend(fragment.encode())
                valid = len(row) <= EVENT_LIMIT
            except ValueError:
                valid = False
        if complete:
            return bytes(row) if valid and not carry else b""
        part = stream.readline(EVENT_LIMIT)
    return b""


def _compact_fragment(text: str, quoted: bool) -> tuple[str, bool, str]:
    """Keep JSON structure and enough encoded characters to distinguish event names."""
    pieces: list[str] = []
    start = 0
    while start < len(text):
        pattern = _STRING_BODY if quoted else _OUTSIDE_STRING
        match = pattern.match(text, start)
        assert match is not None
        end = match.end()
        if quoted:
            # Five characters can occupy up to thirty bytes as unicode escapes.
            pieces.append(text[start:end] if end - start <= 30 else "......")
        else:
            pieces.append(re.sub(r"[ \t\r\n]+", " ", text[start:end]))
        if end == len(text):
            break
        if text[end] != '"':
            if text[end] == "\\" and len(text) - end < 6:
                return "".join(pieces), quoted, text[end:]
            raise ValueError("Invalid journal string")
        pieces.append('"')
        quoted = not quoted
        start = end + 1
    return "".join(pieces), quoted, ""


def _progress(root: Path, doc: dict) -> str:
    digest = hashlib.sha256(f"turns={_turns(root)};".encode())
    if doc.get("repository"):
        digest.update(run_host_git(Path(doc["repository"]), ["rev-parse", "HEAD"]))
    for watch in sorted(root.glob(defaults.LANE_WATCH)):
        for commit in read(watch, {}).get("commits", []):
            digest.update(commit["sha"].encode())
    for pattern in defaults.PROGRESS_FILES:
        for file in sorted(root.glob(pattern)):
            digest.update(f"{file.relative_to(root)}:{file.stat().st_size}".encode())
    return digest.hexdigest()


_SIGN_IN = re.compile(
    r"\b(?:not signed in|sign[ -]?in required|not logged in|please (?:log|sign) in|"
    r"authentication required|did not report a signed-in account)\b",
    re.I,
)


_SIGN_IN_PROMPT = re.compile(
    r"^\s*(?:[>❯›]\s*)?(?:(?:sign|log) in(?: to\b.*)?|select (?:a )?login method[:?]?)\s*$",
    re.I,
)


def _screen_dialogs(doc: dict, name: str, role: str) -> set[str]:
    """Check the pane on both sides of capture. A missing window can resolve to another."""
    target = f"={name}:={role}"
    generation = run_lifecycle._screen_generation(doc, target, role)
    if generation is None:
        return set()
    shown = run_lifecycle._tmux(doc, "capture-pane", "-pJ", "-t", generation[3])
    if shown.returncode or run_lifecycle._screen_generation(doc, target, role) != generation:
        return set()
    dialog = lane_watchdog.LaneWatch._dialog(shown.stdout, generation[-1]) or {}
    kinds = set(dialog.get("kinds", []))
    tail = shown.stdout.rstrip().splitlines()[-seat_attention.TAIL_LINES :]
    if _SIGN_IN.search("\n".join(tail)) or any(_SIGN_IN_PROMPT.match(line) for line in tail):
        kinds.add("sign-in")
    return kinds


def _seat_attention(root: Path, doc: dict) -> tuple[str | None, bool]:
    """Expose only seat names and recognized kinds, never prompts or screen contents."""
    questions = []
    limited = False
    for role in defaults.COORDINATORS:
        kinds = _screen_dialogs(doc, root.name, role)
        if "usage_limit" in kinds:
            limited = True
            continue
        coverage, report = run_lifecycle._native_asking(root, role)
        if coverage == "reported" and report:
            kinds.add(report[-1])
        if kinds:
            labels = ", ".join(kind.replace("_", " ") for kind in sorted(kinds))
            questions.append(f"{role.capitalize()} shows a dialog ({labels}).")
    return " ".join(questions) or None, limited


def _startup_tail(path: Path, offset: int) -> str:
    """Read only this attempt. The final wrapper line can be just the remediation."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return ""
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("invalid coordinator log")
        stream.seek(max(offset, info.st_size - defaults.STARTUP_TAIL_BYTES))
        return stream.read(defaults.STARTUP_TAIL_BYTES).decode(errors="replace")


def _start(runs: Path, name: str) -> None:
    # Seat exit records carry rc and signal only. The wrapper's diagnostic crosses
    # tmux as text, and run_record.start wraps SeatStartFailed in ValueError.
    root = run_record.run_root(runs, name)
    logs = [root / filename for filename in defaults.COORDINATOR_LOGS]
    offsets = {p: p.lstat().st_size if p.exists() else 0 for p in logs}
    try:
        decision = run_record.start(runs, name)
        if decision is not None:
            raise RuntimeError("capacity preview did not launch a Validator")
    except (run_record.SeatStartFailed, ValueError, RuntimeError) as exc:
        if _SIGN_IN.search(str(exc)) or any(
            _SIGN_IN.search(_startup_tail(path, offset)) for path, offset in offsets.items()
        ):
            raise StartBlocked("sign-in") from exc
        raise


def _require_validator() -> None:
    configured = model_settings.resolve("validator")
    if not agents.coordinator_wake_resume(configured["agent"]):
        raise StartBlocked("validator-unsupported", agent=configured["agent"])


class FactoryDriver:
    def __init__(self, home: Path) -> None:
        self.runs = home.resolve() / defaults.RUNS

    def check(self) -> None:
        _require_validator()

    def start(self, name: str, *, task_file: Path, repo: Path) -> None:
        _require_validator()
        root = run_record.run_root(self.runs, name)
        if not root.exists():
            run_record.create(self.runs, name, repo, task_file.read_bytes())
            remember(root, [])  # From here on a missing record means a deleted one.
        else:
            _, doc = run_record.load(self.runs, name)
            if (
                doc["repository"] != str(repo.resolve())
                or (root / defaults.TASK).read_bytes() != task_file.read_bytes()
            ):
                raise ValueError("run already exists")
        self.resume(name)

    def resume(self, name: str) -> None:
        root = run_record.run_root(self.runs, name)
        if final(root):
            raise ValueError("this run is retiring or stopped; create a new run")
        if not root.exists():
            # A keeper can die after recording the launch intent, before create.
            _require_validator()
            home = self.runs.parent
            run_record.create(
                self.runs,
                name,
                home / defaults.REPOS / name,
                (home / defaults.TASKS / name).read_bytes(),
            )
            remember(root, [])
        _start(self.runs, name)

    def observe(self, name: str) -> Observation:
        root = run_record.run_root(self.runs, name)
        if final(root):
            done = completion(root)
            return Observation(
                False, True, "", None, False,
                done.evidence if done else None, done.commit if done else None,
                done.issue if done else None,
            )
        identity = run_lifecycle._validator(root)
        table = lane_watchdog.process_snapshot() if identity else {}
        if table is None:
            raise RuntimeError("cannot verify Validator identity")
        alive = bool(identity and run_lifecycle._alive(identity, table))
        doc: dict = {}
        limited = False
        question = None
        if (root / defaults.RECORD).exists():
            _, doc = run_record.load(self.runs, name)
            if alive:
                question, limited = _seat_attention(root, doc)
        if not question and (root / defaults.DIALOGUE).exists():
            questions = lane_dialogue.pending_questions(root)
            if questions:
                question = questions[0]["text"]
        coverage, report = run_lifecycle._native_asking(root, "validator")
        asked = coverage == "reported" and report and report[-1] in defaults.EXPLAINING
        explained = bool(asked) or _turns(root) > 0
        seat = run_record.seat_status(root, "validator")
        turn_over = alive and seat.get("phase") in lane_watchdog.TURN_END_PHASES
        return Observation(
            alive, False, _progress(root, doc), question, limited, explained=explained,
            turn_over=turn_over, idle=turn_over and not seat.get("background"),
        )

    def pull_request(self, name: str) -> keeper_pull.PullRequest | None:
        """What a run that is over left on GitHub, or `Undecided` if GitHub does not say."""
        root = run_record.run_root(self.runs, name)
        found = None
        if keeper_pull.lost(root) or not (root / run_lifecycle.TRACK).exists():
            found = self._adopt(name)
        found = found or keeper_pull.recorded(root)
        if not found or found.draft or found.state == "CLOSED":
            return found
        completed = completion(root)
        if completed and completed.issue:
            raise keeper_pull.Undecided(completed.issue, found.url)
        if completed and completed.commit and completed.commit != found.head:
            raise keeper_pull.Undecided("completion-evidence-invalid", found.url)
        if found.state == "MERGED" and not completed:
            raise keeper_pull.Undecided("merged-without-green-checks", found.url)
        return replace(
            found, completed=completed.evidence if completed else None,
            completed_commit=(
                completed.commit if completed and completed.commit == found.head else None
            ),
        )

    def validation(self, name: str, commit: str) -> keeper_validation.Validation:
        return keeper_validation.recorded(run_record.run_root(self.runs, name), commit)

    def draft(self, name: str) -> keeper_pull.PullRequest | None:
        """The open draft of a run that still goes on, without changing the run's record."""
        root = run_record.run_root(self.runs, name)
        found = None
        if keeper_pull.lost(root) or not (root / run_lifecycle.TRACK).exists():
            found = self._adopt(name, keep=False)
        found = found or keeper_pull.recorded(root)
        return found if found and found.draft and found.state == "OPEN" else None

    def _adopt(self, name: str, *, keep: bool = True) -> keeper_pull.PullRequest | None:
        if not (run_record.run_root(self.runs, name) / defaults.RECORD).exists():
            return None
        root, doc = run_record.load(self.runs, name)
        return keeper_pull.adopt(root, doc, defaults.BRANCH_PREFIX + name, keep=keep)

    def recover(self, name: str) -> keeper_pull.PullRequest | None:
        """Look for a pull request only if the run asked for one and lost the answer."""
        lost = keeper_pull.lost(run_record.run_root(self.runs, name))
        return self._adopt(name) if lost else None

    def left(self, name: str, url: str | None) -> keeper_pull.PullRequest | None:
        """Check receipts and unanswered requests without adopting or pinning a head."""
        root = run_record.run_root(self.runs, name)
        tracked = read(root / run_lifecycle.TRACK, {}).get("url")
        closed = None
        failure = None
        for link in dict.fromkeys((tracked, url)):
            if not link:
                continue
            try:
                shown = keeper_pull.github("view", link, "--json", "headRefOid,isDraft,state",
                                           url=link)
                pull = keeper_pull.PullRequest(link, shown["headRefOid"], shown["state"],
                                               shown["isDraft"])
                if pull.state in {"OPEN", "MERGED"}:
                    return pull
                if pull.state != "CLOSED":
                    raise keeper_pull.Undecided(keeper_pull.UNREACHABLE, link)
                closed = pull
            except (keeper_pull.Undecided, KeyError, TypeError):
                failure = keeper_pull.Undecided(keeper_pull.UNREACHABLE, link)
        if keeper_pull.lost(root):
            # The request can name a different branch, even in a different repository.
            asked = run_record.read_json(root / run_lifecycle.ASKED)
            try:
                found = keeper_pull.on_branch(asked["github_repo"], asked["head"])
                if found:
                    row = found[0]
                    return keeper_pull.PullRequest(
                        row["url"], row["headRefOid"], row["state"], row["isDraft"]
                    )
            except (keeper_pull.Undecided, KeyError, TypeError) as exc:
                raise keeper_pull.Undecided(keeper_pull.UNREACHABLE) from exc
        if failure:
            raise failure
        return closed

    def built(self, repo: Path, branch: str) -> str | None:
        """A pull request from this branch that an earlier build of the task left on GitHub."""
        name = keeper_pull.github_repo(repo)
        found = keeper_pull.on_branch(name, branch) if name else []
        return found[0]["url"] if found else None

    def deliver(self, name: str, text: str) -> None:
        run_record.message(run_record.run_root(self.runs, name), "validator", "founder", text)

    def stop(self, name: str) -> None:
        root = run_record.run_root(self.runs, name)
        if not (root / defaults.RECORD).exists():
            # Nothing launches before the record is written, but a record can also be deleted.
            table = run_lifecycle._processes()
            if any(run_lifecycle._alive(p, table) for p in run_lifecycle._recorded(root)):
                raise ValueError("the run's record is gone, but not its processes")
            if seen_path(root).is_file() and not remembered(root):
                raise ValueError("the run's record is gone, and nothing shows what it ran")
            return
        root, doc = run_record.load(self.runs, name)
        with keeper_pull.alone(root):
            run_lifecycle.stop_unfinished(root, doc)

    def foreign(self) -> int:
        # Read the kernel socket list without connecting to another run's server.
        if defaults.LINUX_SOCKETS.is_file():
            listing = defaults.LINUX_SOCKETS.read_text(errors="replace")
        elif shutil.which("netstat"):
            result = subprocess.run(
                ["netstat", "-an", "-f", "unix"],
                capture_output=True,
                text=True,
                timeout=defaults.SOCKET_TIMEOUT,
            )
            if result.returncode:
                return self._configured_foreign()
            listing = result.stdout
        else:
            return self._configured_foreign()
        sockets = set(
            re.findall(
                rf"/tmux-{os.getuid()}/(factory-[0-9a-f]{{{defaults.SOCKET_DIGEST_LENGTH}}})\b",
                listing,
            )
        )
        from harness.keeper_prepare import hold_state

        own = {
            "factory-"
            + hashlib.sha256(str(p.parent).encode()).hexdigest()[: defaults.SOCKET_DIGEST_LENGTH]
            for p in self.runs.glob(f"*/{defaults.RECORD}")
            if hold_state(p.parent) != "none"
        }
        return len(sockets - own)

    def _configured_foreign(self):
        runs = Path(os.getenv("FACTORY_RUNS_DIR") or defaults.DEFAULT_RUNS).resolve()
        if runs == self.runs:
            return 0
        table = lane_watchdog.process_snapshot() or {}
        return sum(
            1
            for path in runs.glob(f"*/{defaults.VALIDATOR_PROCESS}")
            if (identity := run_lifecycle._validator(path.parent))
            and run_lifecycle._alive(identity, table)
        )
