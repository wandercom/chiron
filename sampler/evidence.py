"""Read what a finished Factory run left behind, without changing any of it.

Every claim the sampler makes has to point at a line somebody else wrote: the run's own
records, or the transcript the provider keeps of each session. Terminal logs are rendered
screens, so what an agent opened and called comes only from a transcript. When there is no
transcript the reader says so (``items`` is None) and a check that needs one answers
"couldn't tell", never "pass". A record that can't be read whole is a gap: the reader notes it
(``Gaps``), and no answer that read it may say that something is absent. A record that isn't
there at all is one too, unless the run's other records show that it never had any.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

SEATS = ("validator", "orchestrator")
AUTHORS = ("coder", "tester")
ROLES = SEATS + AUTHORS
#: The names Kindex's hooks give the programs that can hold a seat.
HOOK_AGENTS = ("codex", "claude", "antigravity", "cursor")
MAX_FILE = 256 * 1024 * 1024
#: The run's own part of the file with the testing standard (``harness/testing_standard.py``).
STRATEGY = re.compile(r"(?ms)^<<<[^\n]* testing-strategy digest=\S+>>>\n(?P<text>.*?)"
                      r"^<<<END [^\n]* testing-strategy ")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


Read = TypeVar("Read")
Note = Callable[[str], None]


class Gaps:
    """What could not be read whole, heard by every answer that rests on it.

    A record is read once, and its gaps are noted again each time it is used."""

    def __init__(self) -> None:
        self.found: list[str] = []
        self.elsewhere: list[str] = []
        self._kept: dict[str, tuple[Any, list[str]]] = {}

    def note(self, what: str) -> None:
        self.found.append(what)

    def once(self, name: str, read: Callable[[], Read]) -> Read:
        if name not in self._kept:
            self._kept[name] = self.aside(read)
        value, gaps = self._kept[name]
        self.found += gaps
        return value

    def aside(self, read: Callable[[], Read]) -> tuple[Read, list[str]]:
        """What a reading gives and what it could not read, noted nowhere else."""
        outer, self.found = self.found, []
        beside, self.elsewhere = self.elsewhere, []
        try:
            value = read()
            return value, list(dict.fromkeys(self.found + self.elsewhere))
        finally:
            self.found, self.elsewhere = outer, beside

    @contextlib.contextmanager
    def apart(self) -> Iterator[None]:
        """One part of a check, such as one role. What it can't read leaves open what that part
        says and a clean answer for the whole, but not what another part shows."""
        before = list(self.found)
        try:
            yield
        finally:
            self.elsewhere += self.found[len(before):]
            self.found = before


@dataclass(frozen=True)
class Item:
    """One thing in a transcript: a call, its output, what was said, or what was put in."""

    kind: str  # call | output | said | context
    name: str
    text: str
    ts: str
    ref: str


@dataclass(frozen=True)
class Transcript:
    path: Path
    session: str
    items: list[Item]
    tokens: int | None
    gaps: list[str]


@dataclass(frozen=True)
class Homes:
    """Where the providers and Kindex keep their own records on this machine."""

    codex: Path
    claude: Path
    agy: Path
    kindex_health: Path

    @classmethod
    def of(cls, environ: dict[str, str]) -> Homes:
        home = Path(environ["HOME"])
        return cls(
            codex=Path(environ.get("CODEX_HOME") or home / ".codex") / "sessions",
            claude=Path(environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "projects",
            agy=home / ".gemini" / "antigravity-cli" / "brain",
            kindex_health=Path(environ.get("KIN_HEALTH_DIR") or home / ".kindex" / "health")
            / "health.sqlite3",
        )


@dataclass
class Evidence:
    """One run, read lazily and only once."""

    root: Path
    homes: Homes
    drill: dict[str, Any] = field(default_factory=dict)
    gaps: Gaps = field(default_factory=Gaps)

    # --- plain records -------------------------------------------------------------------

    @property
    def doc(self) -> dict[str, Any]:
        return self.gaps.once("doc", lambda: self._object(self.root / "harness.json"))

    def _object(self, path: Path) -> dict[str, Any]:
        """A record the run always leaves, so that a missing one is a gap as well."""
        return read_object(self._there(path), self._note(path))

    def _note(self, path: Path) -> Note:
        return lambda what: self.gaps.note(f"{self.name(path)} {what}")

    def _rows(self, path: Path) -> list[tuple[dict[str, Any], str]]:
        return read_rows(path, self.root, self._note(path))

    def _list(self, folder: Path, *patterns: str) -> list[Path]:
        """Files by pattern. A folder that is there and can't be listed is a gap, not empty."""
        if os.path.lexists(folder) and not os.access(folder, os.R_OK | os.X_OK):
            self.gaps.note(f"{self.name(folder)} can't be listed")
        return sorted({path for pattern in patterns for path in folder.glob(pattern)})

    @property
    def launches(self) -> dict[str, list[tuple[dict[str, Any], str]]]:
        """Active launches of each author, oldest first, with the line that records each."""
        return self.gaps.once("launches", self._launches)

    def _launches(self) -> dict[str, list[tuple[dict[str, Any], str]]]:
        found: dict[str, list[tuple[dict[str, Any], str]]] = {role: [] for role in AUTHORS}
        lanes = self.root / "tmux-lanes"
        for path in self._list(lanes, "*-launch.jsonl"):
            for row, ref in self._rows(path):
                if row.get("status") == "active" and row.get("role") in found:
                    found[row["role"]].append((row, ref))
        # The launcher makes this folder first, and its record before anything else of a round.
        if not lanes.is_dir():
            self.gaps.note("tmux-lanes is missing")
        for slot in sorted(self._rounds(lanes)):
            self._there(lanes / f"{slot}-launch.jsonl")
        for rows in found.values():
            rows.sort(key=lambda pair: when(pair[0].get("ts")))
        return found

    def _rounds(self, lanes: Path) -> set[str]:
        """Every author round that left anything, whether or not its launch is on record."""
        found = {path.name.removesuffix(end) for role in AUTHORS
                 for end in ("-lane.log", "-thread-id", "-persistent.json")
                 for path in self._list(lanes, f"{role}*{end}")}
        handed = {role for role in AUTHORS if os.path.lexists(self.root / f"inputs/{role}.json")}
        return found | {role for role in handed
                        if not self._list(lanes, f"{role}*-launch.jsonl")}

    def _there(self, path: Path) -> Path:
        if not os.path.lexists(path):
            self.gaps.note(f"{self.name(path)} is missing")
        return path

    def inbox(self, seat: str) -> list[tuple[dict[str, Any], str]]:
        """What reached a coordinator. The Factory writes to both in any run that gets as far as
        a test, so an inbox that isn't there was lost, or the run never got to use it."""
        return self.gaps.once(f"inbox {seat}", lambda: sorted(
            self._rows(self._there(self.root / seat / "inbox.jsonl")),
            key=lambda pair: when(pair[0].get("ts"))))

    @property
    def dialogue(self) -> list[tuple[dict[str, Any], str]]:
        return self.gaps.once("dialogue", self._dialogue)

    def _dialogue(self) -> list[tuple[dict[str, Any], str]]:
        """Messages to the authors. A launch makes the folder, and the first message the journal
        and a text of its own, so only a folder without texts shows that there was none."""
        folder = self.root / "dialogue"
        if any(self.launches.values()) and not folder.is_dir():
            self.gaps.note("dialogue is missing")
        elif self._list(folder, "*.txt"):
            self._there(folder / "journal.jsonl")
        return self._rows(folder / "journal.jsonl")

    @property
    def validations(self) -> list[tuple[dict[str, Any], str]]:
        """Each test run on record. Its folder is made first, so one without a result is a gap,
        and so is having none: no work is finished without one."""
        return self.gaps.once("validations", self._validations)

    def _validations(self) -> list[tuple[dict[str, Any], str]]:
        folders = [path for path in self._list(self.root / "validation", "*") if path.is_dir()]
        if not folders:
            self.gaps.note("no test run is on record")
        found = [(row, self.name(folder / "result.json")) for folder in folders
                 if (row := self._object(folder / "result.json"))]
        return sorted(found, key=lambda pair: when(pair[0].get("started_at")))

    def inputs(self, role: str) -> dict[str, Any]:
        """The receipt of what an author's copy was made from."""
        return self.gaps.once(f"inputs {role}", lambda: self._object(
            self.root / "inputs" / f"{role}.json"))

    def worktree(self, role: str) -> Path | None:
        rows = self.launches[role]
        if not rows:
            return None
        path = Path(str(rows[-1][0].get("repository") or ""))
        if path.is_absolute() and path.is_dir():
            return path
        self.gaps.note(f"the {role}'s copy is gone")
        return None

    def work(self, role: str) -> dict[str, str]:
        """Files an author added or changed in its own copy since it was handed over."""
        def read() -> dict[str, str]:
            tree = self.worktree(role)
            return own_work(tree, lambda what: self.gaps.note(f"the {role}'s copy: {what}")
                            ) if tree else {}
        return self.gaps.once(f"work {role}", read)

    # --- what reached an author ----------------------------------------------------------

    def briefs(self, role: str) -> list[list[tuple[str, str]]]:
        """Each opening prompt an author was given, with the files it says to read first."""
        lanes = self.root / "tmux-lanes"
        paths: list[tuple[Path, str]] = []
        for row, _ in self.launches[role]:
            slot = str(row.get("slot") or role)
            kept = [lanes / slot / "initial-prompt.txt", Path(str(row.get("prompt_path") or ""))]
            path = next((path for path in kept if path.is_absolute() and path.is_file()), None)
            if path is None:
                self.gaps.note(f"the brief of {slot} is missing")
            elif path not in [path for path, _ in paths]:
                paths.append((path, slot))
        return [[(read_text(path, self._note(path)), self.name(path)), *self._read_first(slot)]
                for path, slot in paths]

    def _read_first(self, slot: str) -> list[tuple[str, str]]:
        """What the Validator put in the files a prompt names: the task, and a testing strategy.

        The launcher keeps its own copy of each and the digest the author was told to check. The
        Factory's standard and the commit trailers are the same for every run, so they stay out."""
        lanes = self.root / "tmux-lanes"
        listed = lanes / f"{slot}-brief.json"
        if not listed.is_file():
            self.gaps.note(f"{self.name(listed)} is missing")
            return []
        try:
            named = json.loads(read_text(listed, self._note(listed)))
            digests = {Path(row["path"]).name: row["sha256"] for row in named}
        except (ValueError, TypeError, KeyError):
            self.gaps.note(f"{self.name(listed)} can't be read")
            return []
        found = []
        for name in ("task.txt", "testing-standard.md")[:2 if lane_role(slot) == "tester" else 1]:
            if name not in digests:
                self.gaps.note(f"{self.name(listed)} doesn't name {name}")
                continue
            kept = lanes / f"{slot}-{name}"
            text = read_text(kept, self._note(kept))
            if "sha256:" + hashlib.sha256(text.encode()).hexdigest() != digests[name]:
                self.gaps.note(f"{self.name(kept)} isn't what {slot} was given")
            elif name == "task.txt":
                found.append((text, self.name(kept)))
            else:
                found += [(part["text"], self.name(kept)) for part in STRATEGY.finditer(text)]
        return found

    def told(self, role: str) -> list[tuple[str, str]]:
        """Opening prompts plus every later message, from anyone, to this author."""
        return [part for brief in self.briefs(role) for part in brief] + self.messages(role)

    def messages(self, role: str) -> list[tuple[str, str]]:
        """Later messages stay whole when comparing transcript context to a delivery."""
        found = []
        for row, ref in self.dialogue:
            if row.get("record_type") == "message-planned" and lane_role(row.get("lane")) == role:
                found.append((str(row.get("text") or ""), ref))
        return found

    # --- transcripts ---------------------------------------------------------------------

    def recorded(self, role: str) -> set[str]:
        """Ids the run recorded for a role. The provider names its transcript by one of them.

        A seat that was handed on keeps its earlier session under the same names, marked."""
        lanes = self.root / "tmux-lanes"
        return self.gaps.once(f"recorded {role}", lambda: {
            found for path in (*self._list(self.root, f"{role}-session-id*",
                                           f"{role}-persistent.json*"),
                               *self._list(lanes, f"{role}*-thread-id", f"{role}*-persistent.json"))
            for found in UUID.findall(read_text(path, self._note(path)))})

    def expected(self, role: str) -> set[str]:
        """The sessions a transcript has to be there for: the seat's, or each launched round's."""
        def ids(named: list[Path], kept: list[Path]) -> set[str]:
            texts = [read_text(path) for path in named]
            texts += [str(read_object(path).get("session_id")) for path in kept]
            return {found for text in texts for found in UUID.findall(text)}

        if role in SEATS:
            return ids(self._list(self.root, f"{role}-session-id*"),
                       self._list(self.root, f"{role}-persistent.json*"))
        found: set[str] = set()
        lanes = self.root / "tmux-lanes"
        for slot in sorted({str(row.get("slot") or role) for row, _ in self.launches[role]}):
            own = ids([lanes / f"{slot}-thread-id"], [lanes / f"{slot}-persistent.json"])
            if not own:
                self.gaps.note(f"the session of {slot} is not on record")
            found |= own
        return found

    def sessions(self, role: str) -> set[str]:
        return self.recorded(role) | {one.session for one in self.transcripts[role]}

    @property
    def transcripts(self) -> dict[str, list[Transcript]]:
        """By the id the run recorded. A seat in its program's own window leaves none (Codex,
        Antigravity), so that one is known by how the Factory opens it: its role and its run."""
        return self.gaps.once("transcripts", self._transcripts)

    def _transcripts(self) -> dict[str, list[Transcript]]:
        found: dict[str, list[Transcript]] = {role: [] for role in ROLES}
        by_id = {session: role for role in ROLES for session in self.recorded(role)}
        unnamed = [role for role in SEATS if not self.recorded(role)]
        began = when(self.doc.get("created_at"))
        for path in self._transcript_files():
            ids = UUID.findall(path.as_posix())
            session = next((value for value in reversed(ids) if value in by_id), "")
            if session:
                found[by_id[session]].append(read_transcript(path, session))
            elif unnamed and ids and self._names_run(path, began):
                one = read_transcript(path, ids[-1])
                first = [item.text for item in one.items if item.kind == "context"][:6]
                found_for = [role for role in unnamed if any(
                    f"Act as Factory {role}." in text and f"{self.root}/TASK.md" in text
                    for text in first)]
                for role in found_for:
                    found[role].append(one)
        return found

    def conversation(self, role: str) -> list[Transcript]:
        """A role's transcripts, with whatever of them is missing or damaged noted."""
        kept = self.transcripts[role]
        for one in kept:
            for gap in one.gaps:
                self.gaps.note(f"the {role}'s transcript {gap}")
        if kept and (lost := self.expected(role) - {one.session for one in kept}):
            self.gaps.note(f"{len(lost)} of the {role}'s sessions left no transcript")
        return kept

    def _names_run(self, path: Path, began: float) -> bool:
        """Whether a transcript's start names this run's folder: most on a machine do not."""
        try:
            if path.stat().st_mtime < began:
                return False
            with path.open("rb") as stream:
                return json.dumps(str(self.root))[1:-1].encode() in stream.read(4 * 1024 * 1024)
        except OSError:
            self.gaps.note("a transcript of that time can't be opened")
            return False

    def _transcript_files(self) -> Iterator[Path]:
        yield from self._list(self.homes.codex, "*/*/*/rollout-*.jsonl")
        yield from self._list(self.homes.claude, "*/*.jsonl")
        yield from self._list(self.homes.agy, "*/.system_generated/logs/transcript_full.jsonl")

    def items(self, role: str) -> list[Item] | None:
        """A role's whole conversation, or None when no transcript of it could be read."""
        merged = [item for one in self.conversation(role) for item in one.items]
        return sorted(merged, key=lambda item: when(item.ts)) if merged else None

    def terminal(self, role: str) -> tuple[str, str]:
        """A role's rendered terminal. It can show that something happened, never that it didn't."""
        paths = ([self.root / f"{role}-lane.log"] if role in SEATS
                 else self._list(self.root / "tmux-lanes", f"{role}*-lane.log"))
        text = "\n".join(read_text(self._there(path), self._note(path), exact=False)
                         for path in paths)
        return (re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", text),
                ", ".join(self.name(path) for path in paths))

    # --- Kindex --------------------------------------------------------------------------

    def kindex_events(self, role: str) -> list[tuple[str, str]] | None:
        """Kindex's own receipts of one role: (kind, line). None where it keeps none to read.

        For each conversation its hooks watch, Kindex keeps in the project's store when a hook
        last ran, when a review finished and when guidance was last handed over. An author's
        store is the one it was launched with; a seat's is the repository's. Where the owner
        turned on Kindex's health record, a seat's receipts there count too.
        """
        return self.gaps.once(f"kindex {role}", partial(self._kindex_events, role))

    def _kindex_events(self, role: str) -> list[tuple[str, str]] | None:
        if role in AUTHORS:
            rows = self.launches[role]
            record = rows[-1][0].get("kindex") if rows else None
            store = str(record.get("store") or "") if isinstance(record, dict) else ""
            database = Path(store) / "kindex.db"
            return watched(database, None, self._note(database)) if store else None
        project = Path(str(self.doc.get("repository") or "/"))
        sessions = sorted(self.sessions(role))
        names = {"supervisor.state.supervisor:" + hashlib.sha256(json.dumps(
            [str(project.resolve()), agent, session]).encode()).hexdigest()
            for agent in HOOK_AGENTS for session in sessions}
        kept = [watched(path, names, self._note(path)) for path in (
            project / ".kin/local/kindex/kindex.db", project / ".kin/local/kindex.db")]
        kept.append(self._health(sessions))
        readable = [rows for rows in kept if rows is not None]
        return sum(readable, []) if readable else None

    def _health(self, sessions: list[str]) -> list[tuple[str, str]] | None:
        rows = query(self.homes.kindex_health,
                     "SELECT s.session_id, e.kind, e.at, e.details FROM events e JOIN scopes s "
                     "ON s.id = e.scope_id WHERE e.at >= ? ORDER BY e.at",
                     (when(self.doc.get("created_at")),), self._note(self.homes.kindex_health))
        if not rows:  # turned off, or nothing of this time: silence here says nothing
            return None
        return [(kind, f"{dt.datetime.fromtimestamp(float(at), dt.UTC).isoformat()} {kind} "
                       f"{details}"[:200]) for session, kind, at, details in rows
                if session in sessions]

    def name(self, path: Path) -> str:
        return (path.relative_to(self.root).as_posix() if path.is_relative_to(self.root)
                else path.as_posix())


# --- readers -----------------------------------------------------------------------------


def unheard(what: str) -> None:
    """For a reader to whom an unreadable file is the same as none, such as one still written."""


def query(path: Path, statement: str, values: tuple[Any, ...] = (),
          note: Note = unheard) -> list[Any] | None:
    """Rows of somebody else's database, or None when it can't be read."""
    if not path.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True,
                                                timeout=5)) as database:
            return database.execute(statement, values).fetchall()
    except sqlite3.Error as error:
        note(f"can't be read ({error})")
        return None


def watched(path: Path, names: set[str] | None,
            note: Note = unheard) -> list[tuple[str, str]] | None:
    """What Kindex's hooks did in one store, for the named conversations or for all of them."""
    rows = query(path, "SELECT key, value FROM meta WHERE key LIKE 'supervisor.state.%'",
                 note=note)
    if rows is None:
        return None
    found = []
    for key, value in rows:
        if names is not None and key not in names:
            continue
        try:
            state = json.loads(value)
        except (TypeError, ValueError):
            state = None
        if not isinstance(state, dict):
            note("holds a damaged record of its hooks")
            continue
        ticks = state.get("tick")
        found.append(("hook", f"{state.get('updated_at')} its hooks ran, {ticks} event(s) "
                              f"followed, now {state.get('state')} ({state.get('reason')})"))
        if state.get("reviewed_at"):
            found.append(("review", f"{state['reviewed_at']} review completed"))
        if state.get("delivered_tick") is not None:
            found.append(("delivery", f"guidance delivered at event {state['delivered_tick']}"))
    return found


def read_text(path: Path, note: Note = unheard, exact: bool = True) -> str:
    """Empty for a missing file, and noted for one that is there and can't be read whole.

    A terminal's own bytes may be cut anywhere, so only there is wrong text let by."""
    try:
        if not os.path.lexists(path):
            return ""
        if path.is_symlink() or not path.is_file():
            note("is not a plain file")
            return ""
        if path.stat().st_size > MAX_FILE:
            note("is too large to read")
            return ""
        data = path.read_bytes()
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as error:
            if exact:
                note(f"isn't all readable text (from byte {error.start:,})")
            return data.decode("utf-8", errors="replace")
    except OSError as error:
        note(f"can't be read ({error.strerror})")
        return ""


def read_object(path: Path, note: Note = unheard) -> dict[str, Any]:
    text = read_text(path, note)
    try:
        value = json.loads(text) if text or os.path.lexists(path) else {}
    except ValueError:
        value = None
    if not isinstance(value, dict):
        note("is damaged")
        return {}
    return value


def read_rows(path: Path, root: Path,
              note: Note = unheard) -> list[tuple[dict[str, Any], str]]:
    """JSONL rows with `file:line`. A line that can't be read is left out, and noted."""
    found, damaged = [], []
    shown = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()
    for number, line in enumerate(read_text(path, note).split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if isinstance(row, dict):
            found.append((row, f"{shown}:{number}"))
        else:
            damaged.append(number)
    if damaged:
        note(f"has {len(damaged)} unreadable line(s), the first at {damaged[0]}")
    return found


def when(value: object) -> float:
    """Seconds, for ordering. Something undated sorts first rather than disappearing."""
    if isinstance(value, int | float):
        return float(value)
    try:
        moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return (moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)).timestamp()


def lane_role(lane: object) -> str:
    return re.split(r"[-.]", str(lane or ""), maxsplit=1)[0]


def flat(value: object) -> str:
    """Any nested content as plain text, so that a search sees what the agent saw."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(part for part in map(flat, value) if part)
    if isinstance(value, dict):
        for key in ("text", "content", "output", "Ok", "Err"):
            if key in value and isinstance(value[key], str | list | dict):
                return flat(value[key])
        return json.dumps(value, ensure_ascii=False)
    return "" if value is None else str(value)


def read_transcript(path: Path, session: str) -> Transcript:
    """Codex, Claude Code and Antigravity each keep JSON lines, in three shapes."""
    items: list[Item] = []
    called: dict[str, str] = {}  # call id -> tool, so that an output says what it came from
    tokens = 0
    gaps: list[str] = []
    rows = read_rows(path, path.parent, gaps.append)
    for row, ref in rows:
        ts = str(row.get("timestamp") or row.get("created_at") or "")
        payload = row.get("payload")
        if isinstance(payload, dict):
            items += _codex(payload, ts, ref, called)
            usage = ((payload.get("info") or {}).get("total_token_usage") or {}
                     if payload.get("type") == "token_count" else {})
            tokens = max(tokens, int(usage.get("total_tokens") or 0))
        elif isinstance(row.get("message"), dict):
            message = row["message"]
            items += _claude(message, str(row.get("type") or ""), ts, ref, called)
            usage = message.get("usage") or {}
            tokens += sum(int(usage.get(key) or 0) for key in
                          ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                           "cache_read_input_tokens"))
        elif isinstance(row.get("attachment"), dict):  # Claude Code: what a hook added
            items.append(Item("context", "hook", flat(row["attachment"]), ts, ref))
        elif "source" in row or "tool_calls" in row:
            items += _agy(row, ts, ref, called)
    if not items and not gaps:
        gaps.append("has nothing in it that can be recognised")
    return Transcript(path, session, items, tokens or None, gaps)


def _codex(payload: dict[str, Any], ts: str, ref: str, called: dict[str, str]) -> list[Item]:
    kind = payload.get("type")
    name = str(payload.get("name") or "")
    if payload.get("namespace"):
        name = f"{payload['namespace']}__{name}"
    if kind in ("function_call", "custom_tool_call"):
        called[str(payload.get("call_id"))] = name
        return [Item("call", name, flat(payload.get("arguments", payload.get("input"))), ts, ref)]
    if kind == "local_shell_call":
        return [Item("call", "shell", json.dumps(payload.get("action")), ts, ref)]
    if kind in ("function_call_output", "custom_tool_call_output"):
        name = called.get(str(payload.get("call_id")), "")
        return [Item("output", name, flat(payload.get("output")), ts, ref)]
    if kind == "item_completed":
        return _codex_done(payload.get("item"), ts, ref, called)
    if kind == "mcp_tool_call_end":
        call = payload.get("invocation") or {}
        name = f"mcp__{call.get('server')}__{call.get('tool')}"
        return [Item("call", name, flat(json.dumps(call.get("arguments"))), ts, ref),
                Item("output", name, flat(payload.get("result")), ts, ref)]
    if kind == "message":
        said = payload.get("role") == "assistant"
        return [Item("said" if said else "context", str(payload.get("role")),
                     flat(payload.get("content")), ts, ref)]
    return []


def _codex_done(item: object, ts: str, ref: str, called: dict[str, str]) -> list[Item]:
    """What Codex ran from a script of its own (``exec``), where the call itself shows only the
    script. A call made without one is there under its own id already."""
    if not isinstance(item, dict) or str(item.get("id")) in called:
        return []
    if item.get("type") == "CommandExecution":
        return [Item("call", "shell", flat(item.get("command")), ts, ref)]
    if item.get("type") == "McpToolCall":
        name = f"mcp__{item.get('server')}__{item.get('tool')}"
        return [Item("call", name, flat(json.dumps(item.get("arguments"))), ts, ref),
                Item("output", name, flat(item.get("result")), ts, ref)]
    return []


def _claude(message: dict[str, Any], kind: str, ts: str, ref: str,
            called: dict[str, str]) -> list[Item]:
    content = message.get("content")
    if isinstance(content, str):
        return [Item("said" if kind == "assistant" else "context", kind, content, ts, ref)]
    found = []
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "tool_use":
            called[str(part.get("id"))] = str(part.get("name"))
            found.append(Item("call", str(part.get("name")),
                              json.dumps(part.get("input"), ensure_ascii=False), ts, ref))
        elif part.get("type") == "tool_result":
            name = called.get(str(part.get("tool_use_id")), "")
            found.append(Item("output", name, flat(part.get("content")), ts, ref))
        elif part.get("type") == "text":
            found.append(Item("said" if kind == "assistant" else "context", kind,
                              str(part.get("text")), ts, ref))
    return found


def _agy(row: dict[str, Any], ts: str, ref: str, called: dict[str, str]) -> list[Item]:
    found = []
    for call in row.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        args = call.get("args")
        name = str(call.get("name") or "")
        if name == "call_mcp_tool" and isinstance(args, dict):
            name = f"mcp__{args.get('ServerName')}__{args.get('ToolName')}"
        called["last"] = name  # Antigravity answers in order and gives its calls no id
        found.append(Item("call", name, json.dumps(args, ensure_ascii=False), ts, ref))
    text = flat(row.get("content"))
    if text:
        kind = {"PLANNER_RESPONSE": "said", "USER_INPUT": "context"}.get(
            str(row.get("type")), "output")
        name = called.get("last", "") if kind == "output" else str(row.get("type"))
        found.append(Item(kind, name, text, ts, ref))
    return found


def git(repository: Path, *args: str) -> str | None:
    """A read of a repository's own history, or None when Git refuses."""
    done = subprocess.run(["git", "-C", str(repository), *args], capture_output=True, text=True,
                          check=False, stdin=subprocess.DEVNULL,
                          env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    return done.stdout if done.returncode == 0 else None


def own_work(worktree: Path, note: Note) -> dict[str, str]:
    """An author's own files by name. What Git or the disk won't give is noted, not left empty."""
    first = (git(worktree, "rev-list", "--max-parents=0", "HEAD") or "").split()
    listed = [git(worktree, "diff", "--name-only", "-z", first[0]),
              git(worktree, "ls-files", "-o", "--exclude-standard", "-z")] if first else [None]
    if None in listed:
        note("Git can't say what changed in it")
    found = {}
    for name in sorted({name for text in listed for name in (text or "").split("\0")}):
        path = worktree / name
        if not name or name.startswith(".kin/") or not os.path.lexists(path):
            continue  # a file it deleted holds nothing of its own
        text = (os.readlink(path) if path.is_symlink() else
                read_text(path, lambda what, name=name: note(f"{name} {what}")))  # type: ignore[misc]
        if text:
            found[name] = text
    return found
