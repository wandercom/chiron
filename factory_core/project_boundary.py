"""factory_core.project_boundary — the Coder and Tester work in their own project, and nowhere else.

The rule this module decides: for an author role (the Coder, the Tester, or a parallel
instance of either), the run's own repository working tree is the whole world. A request
that reaches outside it is refused with plain text the model reads and carries on from. It
is never an approval question and never a reason to end the run. Reading other runs' work
(the configured ``readable`` roots) stays allowed; writing there does not. The system
directories a toolchain lives in (``system``) may be read and executed, never written.

What this module is and is not:

* It is one decision over a tool request already received by a client hook or a session
  protocol: a tool name and its input, as Claude Code, Codex, Cursor and Muse name them.
  Every provider adapter translates into this one call, so the rule is the same for every
  model and on every machine.
* It reads nothing but path names (``resolve`` defaults to ``os.path.realpath``, so a link
  inside the project that points outside it is judged by where it lands). It writes
  nothing, records nothing and notifies nobody; the caller does that.
* It is not a sandbox. Shell text is read for the paths and addresses it names, which a
  determined command can hide. A provider's own sandbox and the kernel boundary stay in
  force beside it; this decision adds the plain refusal and the ask to the Validator.

A refused request is a *need*: the caller records it for the Validator, the Orchestrator
diagnoses it (starting from the view that it was misunderstood or imagined), and the
Validator does it or declines it (``harness/lane_needs.py``).
"""

from __future__ import annotations

import os
import posixpath
import re
import shlex
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

#: The project-local scratch folder. It lives inside the project, so the boundary allows
#: it, and it is excluded from commits by the lane's own ``.git/info/exclude``.
SCRATCH_DIR = ".factory-scratch"

#: An author lane: a role with an optional parallel instance (``tester-b``), as the lane
#: launcher names its window.
_AUTHOR = re.compile(r"^(?:coder|tester)(?:-[a-z0-9][a-z0-9-]{0,15})?$")

#: Where a toolchain lives on a POSIX host: readable and executable, never writable. A
#: target may replace this with its own list; nothing here names a machine or a person.
DEFAULT_SYSTEM_ROOTS: tuple[str, ...] = (
    "/usr", "/bin", "/sbin", "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom",
    "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/fd",
)

#: MCP servers that are part of the lane's own setup (its private Kindex). Any other MCP
#: server is outside the project.
DEFAULT_LANE_SERVERS: tuple[str, ...] = ("kindex", "lane-kindex")

_READ_TOOLS = frozenset({
    "read", "glob", "grep", "ls", "notebookread", "view", "read_file", "list_dir",
    "list_directory", "search", "find", "read_many_files", "codebase_search", "file_search",
})
_WRITE_TOOLS = frozenset({
    "write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "replace",
    "create_file", "delete_file", "str_replace_editor", "search_replace",
})
_SHELL_TOOLS = frozenset({
    "bash", "shell", "exec_command", "local_shell", "run_shell_command", "unified_exec",
    "run_terminal_cmd", "container.exec",
})
_PATCH_TOOLS = frozenset({"apply_patch"})
_NETWORK_TOOLS = frozenset({
    "webfetch", "websearch", "web_search", "web_fetch", "fetch", "google_web_search",
    "web_search_preview",
})
#: Input keys that name a file or directory in any provider's tool input.
_PATH_KEYS = frozenset({
    "file_path", "path", "notebook_path", "dir_path", "directory", "target_file",
    "absolute_path", "filepath", "filename", "file", "paths", "absolute_paths",
    "target_directory", "cwd", "workdir", "working_directory",
})
_URL = re.compile(r"^(?:https?|ftp|ssh|git|s3|gs)://", re.IGNORECASE)
_SCP_LIKE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:")
_HOME_WORD = re.compile(r"^(?:~|\$HOME\b|\$\{HOME\})")
_PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$")
#: Shell words that open a redirect; the word after them (or glued to them) is a path.
_REDIRECT = re.compile(r"^(?:\d*>>?|\d*<|&>>?|>\||<<<)(.*)$")


def is_author(role: str) -> bool:
    """True for the Coder, the Tester and their parallel instances: the roles held to the
    project boundary. The Validator and the Orchestrator coordinate across the run."""

    return isinstance(role, str) and _AUTHOR.fullmatch(role) is not None


@dataclass(frozen=True)
class Boundary:
    """One author lane's world: its project, and what it may read beside it."""

    project: str
    #: Other runs' work, readable and never writable.
    readable: tuple[str, ...] = ()
    #: Paths under ``readable`` that are still closed (this run's own coordination record,
    #: which holds the other author's work and the Validator's inbox).
    closed: tuple[str, ...] = ()
    system: tuple[str, ...] = DEFAULT_SYSTEM_ROOTS
    lane_servers: tuple[str, ...] = DEFAULT_LANE_SERVERS

    def __post_init__(self) -> None:
        for value in (self.project, *self.readable, *self.closed):
            if not isinstance(value, str) or not posixpath.isabs(value):
                raise ValueError("boundary paths must be absolute")


@dataclass(frozen=True)
class Access:
    """One thing a request reaches: a path to read or write, or an address off the host."""

    kind: str  # "read", "write", "use" (shell: read or run), "network" or "server"
    target: str


@dataclass(frozen=True)
class Decision:
    allowed: bool
    #: The accesses that fell outside, in the order found; empty when allowed.
    outside: tuple[Access, ...] = ()
    tool: str = ""
    reasons: tuple[str, ...] = field(default=())

    def refusal(self) -> str:
        """The plain text the model reads. It says no, says why, and says what to do next;
        it asks nobody to approve anything."""

        if self.allowed:
            return ""
        named = "; ".join(f"{access.kind} {access.target}" for access in self.outside[:4])
        return (
            "No. This is outside your project, so it is refused: " + named + ". "
            "You work only in this repository's working tree; if it is not in the code base "
            "here, it does not exist for this task. Nobody will approve it and nothing waits "
            "on it: carry on with the task inside the project. Put scratch files under "
            f"{SCRATCH_DIR}/ in the project (they stay out of commits). If you really need "
            "something from outside, ask the Validator in one line: FACTORY_NEED: <what you "
            "need and why>. The request has been recorded for the Validator already."
        )


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _normal(path: str, cwd: str, resolve: Callable[[str], str]) -> str:
    joined = path if posixpath.isabs(path) else posixpath.join(cwd, path)
    return resolve(posixpath.normpath(joined))


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _shell_words(command: object) -> list[str]:
    if isinstance(command, (list, tuple)):
        words = [str(part) for part in command]
        # ["bash", "-lc", "<script>"]: the script is the command.
        if len(words) >= 3 and words[-2] in ("-c", "-lc", "-ic"):
            return _shell_words(words[-1])
        return words
    if not isinstance(command, str):
        return []
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return command.split()


def _shell_targets(command: object) -> Iterator[Access]:
    words = _shell_words(command)
    for index, word in enumerate(words):
        redirect = _REDIRECT.match(word)
        if redirect is not None:
            glued = redirect.group(1)
            if glued:
                yield Access("write" if ">" in word else "use", glued)
            elif index + 1 < len(words):
                yield Access("write" if ">" in word else "use", words[index + 1])
            continue
        for part in (word, *word.split("=", 1)[1:]):
            if _URL.match(part) or _SCP_LIKE.match(part):
                yield Access("network", part)
            elif (part.startswith("/") or _HOME_WORD.match(part)
                  or part == ".." or part.startswith("../") or "/../" in part
                  or part.endswith("/..")):
                yield Access("use", part)


def _patch_targets(value: object) -> Iterator[Access]:
    for text in _strings(value):
        for line in text.splitlines():
            matched = _PATCH_FILE.match(line.strip())
            if matched is not None:
                yield Access("write", (matched.group(1) or matched.group(2)).strip())


def _accesses(tool_name: str, tool_input: Mapping[str, object]) -> list[Access]:
    """Everything one tool request reaches, as named by its input."""

    name = tool_name.strip()
    lowered = name.lower()
    found: list[Access] = []
    if lowered.startswith("mcp__") or lowered.startswith("mcp:"):
        server = re.split(r"__|:", name, maxsplit=2)[1] if re.search(r"__|:", name) else ""
        found.append(Access("server", server or name))
    if lowered in _NETWORK_TOOLS:
        target = tool_input.get("url") or tool_input.get("query") or name
        found.append(Access("network", str(target)[:200]))
    if lowered in _SHELL_TOOLS:
        found.extend(_shell_targets(tool_input.get("command") or tool_input.get("cmd")))
    if lowered in _PATCH_TOOLS or (lowered in _SHELL_TOOLS and "apply_patch" in str(
            tool_input.get("command") or "")):
        found.extend(_patch_targets(tool_input.get("input") or tool_input.get("patch")
                                    or tool_input.get("command")))
    kind = "write" if lowered in _WRITE_TOOLS else "read"
    for key, value in tool_input.items():
        if key.lower() not in _PATH_KEYS:
            continue
        for text in _strings(value):
            if text:
                # A working-directory option is where a command runs: reading it is enough.
                found.append(Access("use" if key.lower() in ("cwd", "workdir",
                                                             "working_directory") else kind,
                                    text))
    if lowered in ("glob", "grep", "find", "file_search"):
        pattern = tool_input.get("pattern")
        if isinstance(pattern, str) and (pattern.startswith("/") or _HOME_WORD.match(pattern)):
            found.append(Access("read", pattern))
    return found


def _expand_home(target: str, home: str) -> str:
    if home and _HOME_WORD.match(target):
        return _HOME_WORD.sub(home.replace("\\", "\\\\"), target, count=1)
    return target


def decide(boundary: Boundary, tool_name: str, tool_input: Mapping[str, object], *,
           cwd: str | None = None, home: str = "",
           resolve: Callable[[str], str] = os.path.realpath) -> Decision:
    """Allow a request that stays inside the project (or reads other runs' work or the
    system toolchain); refuse one that reaches anywhere else."""

    if not isinstance(tool_name, str) or not isinstance(tool_input, Mapping):
        return Decision(False, (Access("use", "an unreadable tool request"),), str(tool_name))
    project = resolve(posixpath.normpath(boundary.project))
    here = cwd if cwd and posixpath.isabs(cwd) else project
    readable = [resolve(posixpath.normpath(root)) for root in boundary.readable]
    closed = [resolve(posixpath.normpath(root)) for root in boundary.closed]
    system = [posixpath.normpath(root) for root in boundary.system]
    outside: list[Access] = []
    reasons: list[str] = []
    for access in _accesses(tool_name, tool_input):
        if access.kind == "server":
            if access.target not in boundary.lane_servers:
                outside.append(access)
                reasons.append(f"MCP server {access.target} is not part of the lane")
            continue
        if access.kind == "network":
            outside.append(access)
            reasons.append("a network address is outside the project")
            continue
        raw = _expand_home(access.target, home)
        if _HOME_WORD.match(raw):
            outside.append(access)
            reasons.append("the home folder is outside the project")
            continue
        path = _normal(raw, here, resolve)
        if _inside(path, project):
            continue
        if access.kind != "write":
            if any(_inside(path, root) for root in readable) and not any(
                    _inside(path, root) for root in closed):
                continue
            if any(_inside(path, root) or _inside(posixpath.normpath(raw), root)
                   for root in system):
                continue
        outside.append(Access(access.kind, path))
        reasons.append(f"{path} is outside {project}")
    return Decision(not outside, tuple(outside), tool_name, tuple(reasons))


def boundary_from(project: str, *, readable: Iterable[str] = (), closed: Iterable[str] = (),
                  system: Sequence[str] | None = None,
                  lane_servers: Iterable[str] = ()) -> Boundary:
    """A boundary from configuration values; empty entries are ignored."""

    return Boundary(project=project,
                    readable=tuple(root for root in readable if root),
                    closed=tuple(root for root in closed if root),
                    system=tuple(system) if system is not None else DEFAULT_SYSTEM_ROOTS,
                    lane_servers=tuple(lane_servers) or DEFAULT_LANE_SERVERS)
