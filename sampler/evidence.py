"""Read what a finished Factory run left behind, without changing any of it.

Every claim the sampler makes has to point at a line somebody else wrote: the run's own
records, or the transcript the provider keeps of each session. Terminal logs are rendered
screens, so what an agent opened and called comes only from a transcript. When there is no
transcript the reader says so (``transcript`` is None) and a check that needs one answers
"couldn't tell", never "pass".
"""

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import hashlib
import json
import os
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SEATS = ("validator", "orchestrator")
AUTHORS = ("coder", "tester")
ROLES = SEATS + AUTHORS
#: The names Kindex's hooks give the programs that can hold a seat.
HOOK_AGENTS = ("codex", "claude", "antigravity", "cursor")
MAX_FILE = 256 * 1024 * 1024
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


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

    # --- plain records -------------------------------------------------------------------

    @functools.cached_property
    def doc(self) -> dict[str, Any]:
        return read_object(self.root / "harness.json")

    @functools.cached_property
    def launches(self) -> dict[str, list[tuple[dict[str, Any], str]]]:
        """Active launches of each author, oldest first, with the line that records each."""
        found: dict[str, list[tuple[dict[str, Any], str]]] = {role: [] for role in AUTHORS}
        for path in sorted((self.root / "tmux-lanes").glob("*-launch.jsonl")):
            for row, ref in read_rows(path, self.root):
                if row.get("status") == "active" and row.get("role") in found:
                    found[row["role"]].append((row, ref))
        for rows in found.values():
            rows.sort(key=lambda pair: when(pair[0].get("ts")))
        return found

    @functools.cached_property
    def messages(self) -> list[tuple[dict[str, Any], str]]:
        """Everything put in either coordinator's inbox, with `to` naming whose it was."""
        found = []
        for role in SEATS:
            for row, ref in read_rows(self.root / role / "inbox.jsonl", self.root):
                found.append(({**row, "to": role}, ref))
        return sorted(found, key=lambda pair: when(pair[0].get("ts")))

    @functools.cached_property
    def dialogue(self) -> list[tuple[dict[str, Any], str]]:
        return read_rows(self.root / "dialogue" / "journal.jsonl", self.root)

    @functools.cached_property
    def validations(self) -> list[tuple[dict[str, Any], str]]:
        found = []
        for path in sorted((self.root / "validation").glob("*/result.json")):
            found.append((read_object(path), self.name(path)))
        return sorted(found, key=lambda pair: when(pair[0].get("started_at")))

    def inputs(self, role: str) -> dict[str, Any]:
        """The receipt of what an author's copy was made from."""
        return read_object(self.root / "inputs" / f"{role}.json")

    def worktree(self, role: str) -> Path | None:
        rows = self.launches[role]
        path = Path(str(rows[-1][0].get("repository") or "")) if rows else None
        return path if path is not None and path.is_dir() and path.is_absolute() else None

    # --- what reached an author ----------------------------------------------------------

    def briefs(self, role: str) -> list[tuple[str, str]]:
        """Each opening prompt an author was given."""
        found = []
        for path in sorted((self.root / "tmux-lanes").glob(f"{role}*/initial-prompt.txt")):
            found.append((read_text(path), self.name(path)))
        if not found:
            for row, _ in self.launches[role]:
                path = Path(str(row.get("prompt_path") or ""))
                if path.is_absolute() and path.is_file():
                    found.append((read_text(path), self.name(path)))
        return found

    def told(self, role: str) -> list[tuple[str, str]]:
        """Opening prompts plus every later message, from anyone, to this author."""
        found = self.briefs(role)
        for row, ref in self.dialogue:
            if row.get("record_type") == "message-planned" and lane_role(row.get("lane")) == role:
                found.append((str(row.get("text") or ""), ref))
        return found

    # --- transcripts ---------------------------------------------------------------------

    def recorded(self, role: str) -> set[str]:
        """Ids the run recorded for a role. The provider names its transcript by one of them."""
        patterns = (f"{role}-session-id", f"{role}-persistent.json",
                    f"tmux-lanes/{role}*-thread-id", f"tmux-lanes/{role}*-persistent.json")
        found: set[str] = set()
        for pattern in patterns:
            for path in self.root.glob(pattern):
                found.update(UUID.findall(read_text(path)))
        return found

    def sessions(self, role: str) -> set[str]:
        return self.recorded(role) | {one.session for one in self.transcripts[role]}

    @functools.cached_property
    def transcripts(self) -> dict[str, list[Transcript]]:
        """By the id the run recorded. A seat in its program's own window leaves none (Codex,
        Antigravity), so that one is known by how the Factory opens it: its role and its run."""
        found: dict[str, list[Transcript]] = {role: [] for role in ROLES}
        by_id = {session: role for role in ROLES for session in self.recorded(role)}
        unnamed = [role for role in SEATS if not self.recorded(role)]
        began = when(self.doc.get("created_at"))
        for path in self._transcript_files():
            ids = UUID.findall(path.as_posix())
            session = next((value for value in reversed(ids) if value in by_id), "")
            if session:
                found[by_id[session]].append(read_transcript(path, session))
            elif unnamed and ids and path.stat().st_mtime >= began and self._names_run(path):
                one = read_transcript(path, ids[-1])
                first = [item.text for item in one.items if item.kind == "context"][:6]
                found_for = [role for role in unnamed if any(
                    f"Act as Factory {role}." in text and f"{self.root}/TASK.md" in text
                    for text in first)]
                for role in found_for:
                    found[role].append(one)
        return found

    def _names_run(self, path: Path) -> bool:
        """Whether a transcript's start names this run's folder: most on a machine do not."""
        with path.open("rb") as stream:
            return json.dumps(str(self.root))[1:-1].encode() in stream.read(4 * 1024 * 1024)

    def _transcript_files(self) -> Iterator[Path]:
        yield from self.homes.codex.glob("*/*/*/rollout-*.jsonl")
        yield from self.homes.claude.glob("*/*.jsonl")
        yield from self.homes.agy.glob("*/.system_generated/logs/transcript_full.jsonl")

    def items(self, role: str) -> list[Item] | None:
        """A role's whole conversation, or None when no transcript of it could be read."""
        merged = [item for one in self.transcripts[role] for item in one.items]
        return sorted(merged, key=lambda item: when(item.ts)) if merged else None

    def terminal(self, role: str) -> tuple[str, str]:
        """A role's rendered terminal. It can show that something happened, never that it didn't."""
        names = ([f"{role}-lane.log"] if role in SEATS
                 else [p.relative_to(self.root).as_posix()
                       for p in sorted(self.root.glob(f"tmux-lanes/{role}*-lane.log"))])
        text = "\n".join(read_text(self.root / name) for name in names)
        return re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", text), ", ".join(names)

    # --- Kindex --------------------------------------------------------------------------

    @functools.cached_property
    def kindex_events(self) -> dict[str, list[tuple[str, str]] | None]:
        """Kindex's own receipts per role: (kind, line). None where it keeps none to read.

        For each conversation its hooks watch, Kindex keeps in the project's store when a hook
        last ran, when a review finished and when guidance was last handed over. An author's
        store is the one it was launched with; a seat's is the repository's. Where the owner
        turned on Kindex's health record, a seat's receipts there count too.
        """
        found: dict[str, list[tuple[str, str]] | None] = {}
        for role in AUTHORS:
            rows = self.launches[role]
            record = rows[-1][0].get("kindex") if rows else None
            store = str(record.get("store") or "") if isinstance(record, dict) else ""
            found[role] = watched(Path(store) / "kindex.db", None) if store else None
        project = Path(str(self.doc.get("repository") or "/"))
        for role in SEATS:
            sessions = sorted(self.sessions(role))
            names = {"supervisor.state.supervisor:" + hashlib.sha256(json.dumps(
                [str(project.resolve()), agent, session]).encode()).hexdigest()
                for agent in HOOK_AGENTS for session in sessions}
            kept = [watched(project / ".kin/local" / name, names)
                    for name in ("kindex/kindex.db", "kindex.db")]
            kept.append(self._health(sessions))
            readable = [rows for rows in kept if rows is not None]
            found[role] = sum(readable, []) if readable else None
        return found

    def _health(self, sessions: list[str]) -> list[tuple[str, str]] | None:
        rows = query(self.homes.kindex_health,
                     "SELECT s.session_id, e.kind, e.at, e.details FROM events e JOIN scopes s "
                     "ON s.id = e.scope_id WHERE e.at >= ? ORDER BY e.at",
                     (when(self.doc.get("created_at")),))
        if not rows:  # turned off, or nothing of this time: silence here says nothing
            return None
        return [(kind, f"{dt.datetime.fromtimestamp(float(at), dt.UTC).isoformat()} {kind} "
                       f"{details}"[:200]) for session, kind, at, details in rows
                if session in sessions]

    def name(self, path: Path) -> str:
        return (path.relative_to(self.root).as_posix() if path.is_relative_to(self.root)
                else path.as_posix())


# --- readers -----------------------------------------------------------------------------


def query(path: Path, statement: str, values: tuple[Any, ...] = ()) -> list[Any] | None:
    """Rows of somebody else's database, or None when it can't be read."""
    if not path.is_file():
        return None
    try:
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True,
                                                timeout=5)) as database:
            return database.execute(statement, values).fetchall()
    except sqlite3.Error:
        return None


def watched(path: Path, names: set[str] | None) -> list[tuple[str, str]] | None:
    """What Kindex's hooks did in one store, for the named conversations or for all of them."""
    rows = query(path, "SELECT key, value FROM meta WHERE key LIKE 'supervisor.state.%'")
    if rows is None:
        return None
    found = []
    for key, value in rows:
        if names is not None and key not in names:
            continue
        try:
            state = json.loads(value)
        except ValueError:
            continue
        ticks = state.get("tick")
        found.append(("hook", f"{state.get('updated_at')} its hooks ran, {ticks} event(s) "
                              f"followed, now {state.get('state')} ({state.get('reason')})"))
        if state.get("reviewed_at"):
            found.append(("review", f"{state['reviewed_at']} review completed"))
        if state.get("delivered_tick") is not None:
            found.append(("delivery", f"guidance delivered at event {state['delivered_tick']}"))
    return found


def read_text(path: Path) -> str:
    """Bounded, and empty for anything missing or not a plain file."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(read_text(path) or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def read_rows(path: Path, root: Path) -> list[tuple[dict[str, Any], str]]:
    """JSONL rows with `file:line`. An unreadable line is skipped: the run may have been cut off."""
    found = []
    shown = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()
    for number, line in enumerate(read_text(path).split("\n"), 1):
        try:
            row = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(row, dict):
            found.append((row, f"{shown}:{number}"))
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
    for row, ref in read_rows(path, path.parent):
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
    return Transcript(path, session, items, tokens or None)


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


def own_work(worktree: Path) -> dict[str, str]:
    """Files an author added or changed in its own copy since it was handed over."""
    first = (git(worktree, "rev-list", "--max-parents=0", "HEAD") or "").split()
    if not first:
        return {}
    names = set((git(worktree, "diff", "--name-only", "-z", first[0]) or "").split("\0"))
    names |= set((git(worktree, "ls-files", "-o", "--exclude-standard", "-z") or "").split("\0"))
    return {name: read_text(worktree / name) for name in sorted(names)
            if name and not name.startswith(".kin/") and read_text(worktree / name)}
