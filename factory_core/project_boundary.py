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
* It is not a sandbox. Shell text is read for the paths and addresses it names, and for
  whether the command changes or only reads them, which a determined command can hide. A
  provider's own sandbox and the kernel boundary stay in force beside it; this decision adds
  the plain refusal and the ask to the Validator.

A refused request is a *need*: the caller records it for the Validator, the Orchestrator
diagnoses it (starting from the view that it was misunderstood or imagined), and the
Validator does it or declines it (``harness/lane_needs.py``).
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import urllib.parse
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
    "/opt/homebrew", "/opt/local", "/nix/store", "/Library/Developer",
)
#: Devices a command writes to without changing anything: ``2>/dev/null`` is not a request.
_SINKS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/fd"})

#: MCP servers that are part of the lane's own setup (its private Kindex). Any other MCP
#: server is outside the project.
DEFAULT_LANE_SERVERS: tuple[str, ...] = ("kindex", "lane-kindex")

#: Tools that change what they name. Every other tool with a path in its input is judged as a
#: reader, so a tool this list does not know is still held to the project.
_WRITE_TOOLS = frozenset({
    "write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "replace",
    "create_file", "delete_file", "delete", "str_replace_editor", "search_replace",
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
#: Tools that read what an MCP server holds, from the server their input names.
_RESOURCE_TOOLS = frozenset({"fetchmcpresource", "listmcpresources"})
#: Input keys that name a file or directory in any provider's tool input.
_PATH_KEYS = frozenset({
    "file_path", "path", "notebook_path", "dir_path", "directory", "target_file",
    "absolute_path", "filepath", "filename", "file", "paths", "absolute_paths",
    "target_directory", "cwd", "workdir", "working_directory",
})
#: Those of them that say where a command runs.
_RUN_IN = ("cwd", "workdir", "working_directory")
#: Input keys that say where a tool saves what it gets: a write, whatever else the tool does.
_SAVE_KEYS = frozenset({"downloadpath"})
#: Input keys that hand files to a sub-agent, in any of the forms ``_attached`` reads.
_ATTACH_KEYS = frozenset({"file_attachments"})
#: A path value written as an address. ``file:`` counts without its slashes too: what a program
#: makes of that is not known.
_ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|file:", re.IGNORECASE)
_FILE_ADDRESS = re.compile(r"file://(?:localhost)?(/[^?#]*)(?:[?#].*)?", re.IGNORECASE | re.DOTALL)
#: What a program may drop around a value before it reads it.
_BLANKS = re.compile(r"^[\s\x00-\x20\ufeff]+|[\s\x00-\x20\ufeff]+$")
_URL = re.compile(r"^(?:https?|ftp|ssh|git|s3|gs)://", re.IGNORECASE)
_SCP_LIKE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:")
#: This host's own loopback: a program of the project, under test, is not off the host.
_LOOPBACK = re.compile(
    r"^(?:https?|ftp)://(?:[^/@]*@)?(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[::1\])"
    r"(?=[:/?#]|$)", re.IGNORECASE)
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|//")
#: A host, and after its colon a port or the path of ``host:path``.
_HOST = re.compile(
    r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9_](?:[A-Za-z0-9._-]{0,252}[A-Za-z0-9_])?)(:.*)?", re.DOTALL)
_HOST_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*:")
_LOCAL_HOST = re.compile(
    r"^(?:[^/@]*@)?(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[?::1\]?)(?=[:/?#]|$)",
    re.IGNORECASE)
_HOME_WORD = re.compile(r"^(?:~|\$HOME\b|\$\{HOME\})")
_PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$")
#: Shell words that open a redirect; the word after them (or glued to them) is a path.
_REDIRECT = re.compile(r"^(?:[0-9]*>>?|[0-9]*<|&>>?|>\||<<<)(.*)$")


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

    #: "read", "write", "use" (shell: read or run), "network", "server", "unreadable": a value
    #: that names a place in a form not known here, or "move": a change of folder that only a
    #: real shell can follow. Those last two are always refused.
    kind: str
    target: str


@dataclass(frozen=True)
class Decision:
    allowed: bool
    #: The accesses that fell outside, in the order found; empty when allowed.
    outside: tuple[Access, ...] = ()
    tool: str = ""
    reasons: tuple[str, ...] = field(default=())

    def named(self) -> str:
        """What was reached for, without what an address can carry besides its place."""

        return "; ".join(f"{access.kind} {_place(access)}" for access in self.outside[:4])

    def refusal(self) -> str:
        """The plain text the model reads. It says no, says why, and says what to do next;
        it asks nobody to approve anything."""

        if self.allowed:
            return ""
        moves = [access.kind == "move" for access in self.outside]
        why = ("Where this command goes cannot be told from its text" if moves and all(moves)
               else "This is outside your project")
        return (
            f"No. {why}, so it is refused: {self.named()}. "
            + ("Name the folder to go to instead. " if any(moves) else "") +
            "You work only in this repository's working tree; if it is not in the code base "
            "here, it does not exist for this task. Nobody will approve it and nothing waits "
            "on it: carry on with the task inside the project. Put scratch files under "
            f"{SCRATCH_DIR}/ in the project (they stay out of commits). If you really need "
            "something from outside, ask the Validator in one line: FACTORY_NEED: <what you "
            "need and why>. The Validator is told of this request already."
        )


def _place(access: Access) -> str:
    """The target for a record. An address is cleaned whole and only then cut to length."""

    target = access.target
    if access.kind == "network" or _ADDRESS.match(target):
        target = _address(target) or "(an address not shown: it may hold a sign-in)"
    return target if len(target) <= 300 else target[:300] + "[...]"


def _address(text: str) -> str:
    """The host, port and path of an address, without its sign-in, parameters, query and
    fragment. Empty when its parts cannot be told apart for certain, since what looks like a
    host or a path could then be a piece of the sign-in."""

    before, *query = re.split(r"[?#]", text, maxsplit=1)
    scheme = _SCHEME.match(before)
    start = scheme.group() if scheme else ""
    authority, slash, rest = before[len(start):].partition("/")
    signed_in, _, place = authority.rpartition("@")
    host = _HOST.fullmatch(place)
    path = slash + rest
    if host is None or re.search(r"[\s\\]", authority + path):
        return ""
    name, after = host.group(1), host.group(2) or ""
    dotted = "." in name or ":" in name
    if after and not re.fullmatch(r":\d+", after) and (
            start or not (signed_in or after == ":" and path)):
        return ""  # neither a port nor the path of `host:path`
    if not start and (path.startswith("//") or "@" in signed_in
                      or ":" in signed_in and not dotted):
        return ""
    if "@" in path + "".join(query) and (after or not slash or not dotted):
        return ""  # the address may go on past what looks like its host
    if re.search(r"[^/]@|%40", path, re.IGNORECASE):
        return ""
    return start + name + after + path.split(";", 1)[0]


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _normal(path: str, cwd: str, resolve: Callable[[str], str]) -> str:
    """Where ``path`` lands. ``..`` is left for ``resolve``, which follows links before it goes
    up, as the filesystem does: ``link/../x`` is beside the link's target, not beside the link."""

    return posixpath.normpath(resolve(path if posixpath.isabs(path) else f"{cwd}/{path}"))


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _named(kind: str, value: str) -> Iterator[Access]:
    """The place one path value names. This is the only reading of a path value, so a path
    written as an address is held to the same rule under every key.

    An address is read only as ``file://``, for this host, with its escapes decoded and nothing
    from ``?`` or ``#`` on. Any other is unreadable, and so refused."""

    bare = _BLANKS.sub("", value)
    joined = re.sub(r"[\t\r\n]", "", bare)  # an address parser drops these wherever they are
    if not _ADDRESS.match(joined):
        yield Access(kind, value)
        return
    matched = _FILE_ADDRESS.fullmatch(joined)
    path = matched.group(1) if matched else ""
    # Parsers differ on a backslash and on a broken escape, so neither is guessed at.
    if not path or joined != bare or "\\" in path or re.search(r"%(?![0-9A-Fa-f]{2})", path):
        yield Access("unreadable", joined)
        return
    try:
        decoded = urllib.parse.unquote(path, errors="strict")
        # An address parser may take ".." away before it decodes or follows a link, and the
        # filesystem does so after. Each way must stay inside.
        early = urllib.parse.unquote(posixpath.normpath(
            re.sub("%2e", ".", path, flags=re.IGNORECASE)), errors="strict")
    except UnicodeDecodeError:
        yield Access("unreadable", joined)
        return
    places = [decoded]
    if ".." in decoded.split("/"):
        places += [posixpath.normpath(decoded), early]
    yield from (Access(kind, place) for place in dict.fromkeys(places))


def _once(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object that names each key once. Programs differ on which of two counts, so an
    object with a key twice is returned empty, which no reading allows."""

    found = dict(pairs)
    return found if len(found) == len(pairs) else {}


def _attached(value: object) -> Iterator[Access]:
    """The files an attachment value hands over, in every form a program may read: a text, a
    list, an object of path keys, or one of the last two written as JSON in a text.

    A value that is ``None``, an empty text or an empty list names no file. Inside a list or an
    object each text is a name, so there one that is not JSON, such as ``[id].tsx``, is a plain
    name. Any other form is unreadable, and so refused: a program may understand what this does
    not."""

    unreadable = Access("unreadable", "file_attachments value")
    if value is None:
        return
    left = [value]
    whole = True  # the value itself, and not something inside it
    while left:
        item = left.pop(0)
        bare = _BLANKS.sub("", item) if isinstance(item, str) else ""
        if bare.startswith(("[", "{")):
            try:
                item = json.loads(bare, object_pairs_hook=_once)
            except RecursionError:
                item = None
            except ValueError:
                item = None if whole else item
        whole = False
        if isinstance(item, (list, tuple)):
            left[:0] = item
        elif isinstance(item, Mapping):
            if item and all(isinstance(key, str) and key.lower() in _PATH_KEYS for key in item):
                left[:0] = item.values()
            else:
                yield unreadable
        elif isinstance(item, str):
            if bare.startswith(("'", '"', "`")):
                yield unreadable  # a program may take the quotes off and read what is in them
            elif item:
                for text in dict.fromkeys((item, bare)):
                    yield from _named("read", text)
        else:
            yield unreadable


#: Programs whose here-document is a script, so its body is read as commands.
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
#: Words before the command itself.
_PREFIXES = frozenset({
    "sudo", "env", "nohup", "time", "command", "exec", "builtin", "nice", "timeout", "xargs",
    "then", "do", "else", "elif", "if", "while", "until", "!", "{",
})
#: Commands that change every path they name.
_CHANGES_ALL = frozenset({
    "rm", "rmdir", "unlink", "shred", "mv", "tee", "touch", "mkdir", "chmod", "chown", "chgrp",
    "truncate", "mkfifo", "mknod",
})
#: Commands that read what they name and change only the last path, or ``-t DIRECTORY``.
_CHANGES_LAST = frozenset({"cp", "install", "rsync", "ln", "scp", "ditto"})
#: Commands whose first argument is a pattern or a script, not a path.
_PATTERN_FIRST = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "sed", "gsed", "awk", "gawk",
                            "mawk", "jq"})
#: Commands that read the content of what they name: a path of theirs inside the project can be
#: a link that leaves it. Any other command may run the project's own toolchain through one.
_READS = frozenset({
    "cat", "head", "tail", "less", "more", "bat", "nl", "tac", "od", "xxd", "hexdump",
    "strings", "base64", "sort", "uniq", "cut", "paste", "wc", "diff", "cmp", "comm",
    "cp", "scp", "rsync", "ditto", "tar", "zip", "sha256sum", "shasum", "md5sum",
}) | _PATTERN_FIRST
#: Commands that only print the words they are given.
_PRINTS = frozenset({"echo", "printf"})
#: Commands that open a connection to what they name, each with its one-letter options that
#: take a value. curl and wget name any number of addresses; the others name one host first.
_CONNECTS = {
    "curl": "AbcCdDeEFHKmoPQrtTuUwxXyYz", "wget": "aABDeiIloOPQRtTUwX",
    "ssh": "BbcDEeFIiJLlmOoPpQRSWw", "sftp": "BbcDFiJloPRSsX", "telnet": "belnSX",
    "nc": "IiMmOPpqsTVwXx", "ncat": "cegGiIoxpswm", "netcat": "IiMmOPpqsTVwXx",
}
_WEB = ("curl", "wget")
#: Their options whose value is an address, also one written without its scheme.
_ADDRESS_OPTIONS = frozenset({
    "--url", "--proxy", "-x", "--preproxy", "--referer", "-e", "--doh-url", "--base", "-B",
    "--socks4", "--socks4a", "--socks5", "--socks5-hostname", "--proxy1.0",
})
#: Their long options that take no value; any other takes the word after it.
_NO_VALUE = frozenset({
    "silent", "show-error", "fail", "fail-with-body", "fail-early", "location", "insecure",
    "verbose", "include", "head", "compressed", "get", "globoff", "remote-name",
    "remote-header-name", "remote-time", "no-buffer", "progress-bar", "no-progress-meter",
    "create-dirs", "ipv4", "ipv6", "http1.0", "http1.1", "http2", "http3", "location-trusted",
    "parallel", "path-as-is", "quiet", "no-verbose", "continue", "no-check-certificate",
    "recursive", "mirror", "no-parent", "no-clobber", "timestamping", "page-requisites",
    "convert-links", "spider", "content-disposition", "server-response",
})
_PATTERN_OPTIONS = ("-e", "--regexp", "--expression")
#: Git subcommands that change the repository or the working tree they run in.
_GIT_CHANGES = frozenset({
    "add", "am", "apply", "checkout", "cherry-pick", "clean", "clone", "commit", "fetch", "gc",
    "init", "merge", "mv", "notes", "prune", "pull", "push", "read-tree", "rebase", "reset",
    "restore", "revert", "rm", "sparse-checkout", "stash", "submodule", "switch",
    "update-index", "update-ref", "worktree",
})
#: A word that is plainly a sed script: an address with `d` or `p`, or one `s` that only edits.
_SED_SCRIPT = re.compile(
    r"(?!,|.*/\.\./)(?:(?:(?:^|,)(?:/(?:\\.|[^/\\\n])+/|[0-9]+|\$)){0,2}[dp]"
    r"|s([/|,#:@!%])(?:(?:\\.|(?!\1)[^\\\n])*\1){2}[gpiImM0-9]*)")
_MESSAGE_OPTION = re.compile(r"-[A-Za-z]*m|--message")
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_OPERATOR = re.compile(r"^[;&|()\n]+$")
#: Commands that move the shell to another folder, and the options of theirs, which name none.
_MOVES = frozenset({"cd", "chdir", "pushd", "popd"})
_MOVE_OPTION = re.compile(r"-[A-Za-z@]+")
#: One piece of command text. ``drop`` is no word of the command: a comment, or the number of a
#: redirected stream (the 2 of ``2>x``), also after joined lines. ``mark`` is the word that ends
#: a here-document.
_PIECE = re.compile(
    r"""(?<![^ \t\n;&|()])(?P<drop>(?:\\\n)*(?:\#[^\n]*|[0-9]+(?=[<>])))"""
    r"""|\\.(?:[#0-9]|\\\n)*|\$\$|\$'(?:\\.|[^'\\])*'|'[^']*'|\(\([^()\n]*\)\)|<<<"""
    r"""|<<(?P<tabs>-?)[ \t]*(?P<mark>(?:\\.|'[^'\n]*'|"(?:\\.|[^"\\\n])*"|[^\s;&|()<>'"\\])+)"""
    r"""|.""", re.DOTALL)
#: One piece of double-quoted text, where only ``$(`` starts command text again.
_QUOTED_PIECE = re.compile(r"\\.|\$\(\([^()\n]*\)\)|\$\(|.", re.DOTALL)
#: A word with its quoted parts. A `"` before a ``$(`` is left out: command text starts there.
_WORD = re.compile(
    r"""(?:\\.|'[^']*'|"(?:\\.|\$(?!\()|[^"\\$])*"|[^\s;&|()'"\\])+""", re.DOTALL)
#: The `$` of ``$'EOF'`` and ``$"EOF"``, where no quote, backslash or ``$$`` makes it text.
_MARK_DOLLAR = re.compile(
    r"""(\$\$|\\.|'[^']*'|"(?:\\.|[^"\\])*")|\$(?='[^'\\]*'|")""", re.DOTALL)


def _without_input(script: str) -> str:
    """``script`` without its comments, the numbers of its redirected streams and the bodies of
    its here-documents, save those a shell would run.

    Read once from left to right, since each of quotes, comments and here-documents can hold
    what looks like another."""

    kept: list[str] = []
    opened: list[str] = []  # the `"` and `(` not closed yet
    bodies: list[tuple[str, str, bool]] = []  # those that start after this line
    shell, since = False, 0  # whether this line names a shell, as read up to ``since``
    at = 0
    while at < len(script):
        quoted = opened[-1:] == ['"']
        piece = (_QUOTED_PIECE if quoted else _PIECE).match(script, at)
        assert piece is not None  # any one character is a piece
        text, start, at = piece[0], at, piece.end()
        if text == "\\":
            continue  # the last character, which no lexer reads; the command means the same without
        if text == '"':
            opened.pop() if quoted else opened.append(text)
        elif text == ("$(" if quoted else "("):
            opened.append("(")
        elif text == ")" and opened[-1:] == ["("]:
            opened.pop()
        elif not quoted and piece["drop"]:
            continue
        elif not quoted and piece["mark"]:
            line = script[since:start]
            bare = [re.sub(r"\\\n?|\$?['\"]", "", word) for word in _WORD.findall(line)]
            shell = shell or any(posixpath.basename(word) in _SHELLS for word in (
                *re.split(r"[\s;&|()]+", line), *(word for word in bare if " " not in word)))
            since = at
            # bash ends at the mark without that `$`, dash with it: the first of the two counts.
            marks = (_MARK_DOLLAR.sub(r"\1", piece["mark"]), piece["mark"])
            ends = "|".join(re.escape("".join(shlex.split(mark))) for mark in marks)
            bodies.append((f"(?:{ends})", r"\t*" if piece["tabs"] else "", shell))
        if not quoted and text.startswith("$'"):  # the lexer knows no \\' inside single quotes
            text = shlex.quote(re.sub(r"\\(['\"\\])", r"\1", text[2:-1]))
        kept.append(text)
        if text == "\n" and not quoted:
            for word, tabs, runs in bodies:
                # Without the exact end a shell reads on to the last line; a near one is enough.
                end = (re.compile(rf"^{tabs}{word}$", re.MULTILINE).search(script, at)
                       or re.compile(rf"^[ \t]*{word}[ \t]*$", re.MULTILINE).search(script, at))
                if runs or end is None:
                    break
                at = end.end()
            bodies.clear()
            shell, since = False, at
    return "".join(kept)


def _shell_commands(command: object) -> list[list[str]]:
    """The simple commands in ``command``, each as its words."""

    if isinstance(command, (list, tuple)):
        words = [str(part) for part in command]
        # ["bash", "-lc", "<script>"]: the script is the command.
        if len(words) >= 3 and words[-2] in ("-c", "-lc", "-ic"):
            return _shell_commands(words[-1])
        return [words]
    if not isinstance(command, str):
        return []
    script = _without_input(command).replace("\\\n", " ")
    lexer = shlex.shlex(script, posix=True, punctuation_chars=";&|()<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        # An unmatched quote spoils only its own part. `2>&1`, `&>` and `>|` do not end one.
        parts = re.split(r"[;\n]|(?<!>)\||(?<![<>])&(?!>)", script)
        if len(parts) == 1:
            return [script.split()] if script.strip() else []
        return [words for part in parts for words in _shell_commands(part)]
    commands: list[list[str]] = [[]]
    for word in words:
        if _OPERATOR.match(word):
            commands.append([])
        else:
            commands[-1].append(word)
    return [words for words in commands if words]


def _reaches_out(word: str) -> bool:
    return bool(word.startswith("/") or _HOME_WORD.match(word) or word == ".."
                or word.startswith("../") or "/../" in word or word.endswith("/.."))


def _from(moved: str, word: str) -> list[str]:
    """What ``word`` can name from ``moved``, where a `cd` earlier in the command line went:
    with the ``..`` in ``moved`` taken by where links lead, and by name, as shells do."""

    if word.startswith("/") or _HOME_WORD.match(word):
        return [word]
    named = posixpath.normpath(moved).rstrip("/") + "/"
    return list(dict.fromkeys((moved + word, named + word)))


def _command_start(words: Sequence[str]) -> int:
    """Where the command's own name is, past assignments and words such as ``env`` or ``do``."""

    index, prefixed = 0, False
    while index < len(words):
        word = words[index]
        if posixpath.basename(word) in _PREFIXES:
            prefixed = True
        elif not (_ASSIGNMENT.match(word)
                  or prefixed and (word.startswith("-") or word[:1].isdigit())):
            return index
        index += 1
    return index


def _changed(name: str, arguments: Sequence[str]) -> set[int]:
    """Which of ``arguments`` the command changes, rather than reads."""

    paths = [index for index, word in enumerate(arguments) if not word.startswith("-")]
    if name in _CHANGES_ALL:
        return set(paths)
    if name in _CHANGES_LAST:
        for index, word in enumerate(arguments):
            if word in ("-t", "--target-directory"):
                return {index + 1}
            if word.startswith("--target-directory="):
                return {index}
        return set(paths[-1:])
    if name == "dd":
        return {index for index, word in enumerate(arguments) if word.startswith("of=")}
    if name in ("sed", "gsed", "perl") and any(
            re.match(r"^-[a-zA-Z]*i|^--in-place", word) for word in arguments):
        return set(paths)
    if name == "find":
        runs = {posixpath.basename(after) for word, after in
                zip(arguments, arguments[1:], strict=False)
                if word in ("-exec", "-execdir", "-ok", "-okdir")}
        return set(paths) if "-delete" in arguments or runs & _CHANGES_ALL else set()
    if name == "git":
        if _git_subcommand(arguments) in _GIT_CHANGES:
            return set(range(len(arguments)))
    return set()


def _git_subcommand(arguments: Sequence[str]) -> str:
    options = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
    return next((word for index, word in enumerate(arguments) if not word.startswith("-")
                 and (index == 0 or arguments[index - 1] not in options)), "")


def _messages(arguments: Sequence[str]) -> set[int]:
    """Which of git's ``arguments`` are the text of a commit message, which git does not open."""

    if _git_subcommand(arguments) != "commit":
        return set()
    end = arguments.index("--") if "--" in arguments else len(arguments)  # then only files
    return {index for index, word in enumerate(arguments[:end])
            if "`" not in word and "$(" not in word and (
                word.startswith("--message=") or index and not word.startswith("-")
                and _MESSAGE_OPTION.fullmatch(arguments[index - 1]))}


def _hosts(name: str, arguments: Sequence[str]) -> Iterator[str]:
    """The places a connecting command names without an address's scheme (``curl host/path``,
    ``ssh host``). This host's loopback is none, nor is a name only the shell knows (``$URL``)."""

    valued, after, web = _CONNECTS[name], False, name in _WEB
    for word in arguments:
        if after:
            after = False
        elif word.startswith("--"):
            after = "=" not in word and word[2:] not in _NO_VALUE
        elif word.startswith("-") and len(word) > 1:
            letter = next((index for index, each in enumerate(word) if each in valued), None)
            after = letter == len(word) - 1  # otherwise its value is glued to it
        else:
            if not (_LOCAL_HOST.match(word) or _URL.match(word) or _SCP_LIKE.match(word)
                    or word.startswith(("$", "/", "."))
                    and not (web and word.startswith("//"))):
                yield word
            if not web:
                return


def _shell_targets(command: object, at: str) -> Iterator[Access]:
    """The paths and addresses a command line names, each as something it reads or changes.

    Read from the words alone: enough to keep an ordinary command to the project and to keep a
    readable run unchanged, and no more than that. A command can hide what it does. ``at`` is
    the folder it runs in."""

    # Where that, or a `cd` in the same command line, went, for the relative paths after it.
    moved = at.rstrip("/") + "/"
    before, stack = "", list[str]()  # where `cd -` and `popd` go back to
    physical = False  # after a move with -P, the folder that `..` leaves by name is not known
    for words in _shell_commands(command):
        start = _command_start(words)
        name = posixpath.basename(words[start]) if start < len(words) else ""
        plain: list[str] = list(words[:start + 1])
        redirected = False
        arguments: list[str] = []
        for index, word in enumerate(words[start + 1:], start + 1):
            if redirected:
                redirected = False
                continue
            redirect = _REDIRECT.match(word)
            if redirect is None:
                arguments.append(word)
                continue
            if word.startswith("<<"):
                redirected = word.strip("<-") == ""
                continue  # the word that ends a here-document, or the input itself
            glued = redirect.group(1).lstrip("&|")  # the rest of `>&` and `>|`
            target = glued or (words[index + 1] if index + 1 < len(words) else "")
            redirected = not glued
            if target and not (redirect.group(1).startswith("&")
                               and re.fullmatch(r"[0-9]*-?", target)):  # another open stream
                yield from (Access("write" if ">" in word else "use", path)
                            for path in _from(moved, target))
        hosts = list(_hosts(name, arguments)) if name in _CONNECTS else []
        yield from (Access("network", host) for host in hosts)
        if name in _PRINTS and not any("`" in word for word in arguments):
            arguments = []  # words to print, not places
        # A quoted `>` hides the option after it from ``arguments``: then neither reading is made.
        hidden = any(re.fullmatch("[<>&|]+", word) and after.startswith("-")
                     for word, after in zip(words, words[1:], strict=False))
        messages = _messages(arguments) if name == "git" and not hidden else set()
        suffix = arguments.index("") if name in ("sed", "gsed") and "" in arguments else 0
        named = [word for word in arguments[suffix:] if word[:1] not in ("", "-")]
        if suffix and not hidden and arguments[suffix - 1] == "-i" and len(named) > 1 and all(
                re.fullmatch("-i|-[Enr]+", word) for word in arguments if word[:1] == "-") and (
                _SED_SCRIPT.fullmatch(named[0])):  # GNU sed would take a path there as a file
            del arguments[suffix]  # the backup suffix of macOS; a pattern and a file follow
        changed = _changed(name, arguments)
        pattern: int | None = None
        if name in _PATTERN_FIRST and not any(
                word.startswith(_PATTERN_OPTIONS) for word in arguments):
            pattern = next((index for index, word in enumerate(arguments)
                            if not word.startswith("-")), None)
        for index, word in enumerate((*plain, *arguments), -len(plain)):
            if index == pattern or index in messages or (index > 0 and name in _PATTERN_FIRST
                                    and arguments[index - 1] in _PATTERN_OPTIONS):
                continue
            if word.startswith("//") and word in hosts:
                continue  # an address without its scheme, not a path
            kind = "write" if index in changed else "use"
            option = arguments[index - 1] if index > 0 else ""
            for part in (word, *word.split("=", 1)[1:]):
                if name in _WEB and part.startswith("//") and (
                        word.split("=", 1)[0] if part != word else option) in _ADDRESS_OPTIONS:
                    yield Access("network", part)
                elif _URL.match(part) or _SCP_LIKE.match(part) or (
                        name in ("scp", "rsync") and _HOST_PATH.match(part)):
                    if not (_LOOPBACK.match(part) or _LOCAL_HOST.match(part)):
                        yield Access("network", part)
                elif _reaches_out(part) or not word.startswith("-") and (
                        kind == "write" or index >= 0 and name in _READS):
                    yield from (Access(kind, path) for path in _from(moved, part))
        # `./bin/cd` is a program, which cannot move the shell, and `command -v cd` only asks.
        if name not in _MOVES or words[start] != name or {"-v", "-V"} & set(words[:start]):
            continue
        end = arguments.index("--") if "--" in arguments else len(arguments)  # of the options
        options = [word for word in arguments[:end] if _MOVE_OPTION.fullmatch(word)]
        folder = next(iter([word for word in arguments[:end] if word not in options]
                           + arguments[end + 1:]), None)
        if re.fullmatch(r"[-+][0-9]+", folder or "") or name in ("pushd", "popd") and (
                "-n" in options or name == "pushd" and folder is None):
            yield Access("move", "by the shell's folder stack")
            continue
        if physical and ".." in (folder or "").split("/"):
            yield Access("move", "up with `..` after a move with -P")
            continue
        if name == "popd" and not stack or folder == "-" and not before:
            yield Access("move", "back to a folder this command does not name")
            continue
        physical = physical or any("P" in word for word in options)
        if name == "popd":
            path = stack.pop()
        elif folder == "-":
            path = before
        else:
            places = _from(moved, "~" if folder is None else folder)
            path = places[0]
            # A shell goes up by name, or by where links lead: each way must stay inside.
            yield from (Access("use", place)
                        for place in dict.fromkeys((*places, posixpath.normpath(path))))
        if name == "pushd":
            stack.append(moved)
        before, moved = moved, path.rstrip("/") + "/"


def _patch_targets(value: object) -> Iterator[Access]:
    for text in _strings(value):
        for line in text.splitlines():
            matched = _PATCH_FILE.match(line.strip())
            if matched is not None:
                yield from _named("write", (matched.group(1) or matched.group(2)).strip())


def _accesses(tool_name: str, tool_input: Mapping[str, object], here: str) -> list[Access]:
    """Everything one tool request, made from the folder ``here``, reaches by its input."""

    name = tool_name.strip()
    lowered = name.lower()
    found: list[Access] = []
    if lowered.startswith("mcp__") or lowered.startswith("mcp:"):
        server = re.split(r"__|:", name, maxsplit=2)[1] if re.search(r"__|:", name) else ""
        found.append(Access("server", server or name))
    if lowered in _RESOURCE_TOOLS:
        named = tool_input.get("server")
        # Without a server it reaches all of them, and so some that are not the lane's.
        found.append(Access("server", named if isinstance(named, str) and named.strip()
                            else "(every server)"))
    if lowered in _NETWORK_TOOLS:
        target = str(tool_input.get("url") or "")
        if not _LOOPBACK.match(target):
            # A search's own words are the model's text, so the record names only the tool.
            found.append(Access("network", target or name))
    if lowered in _SHELL_TOOLS:
        # It is not known which of several folders a program uses, so each one counts.
        folders = dict.fromkeys(
            access.target for key, value in tool_input.items() if key.lower() in _RUN_IN
            for text in _strings(value) if text for access in _named("use", text))
        command = tool_input.get("command") or tool_input.get("cmd")
        for number, folder in enumerate(folders or [here]):
            at = _from(here.rstrip("/") + "/", folder)[0]
            found.extend([access for access in _shell_targets(command, at)
                          if number == 0 or access not in found])
    if lowered in _PATCH_TOOLS or (lowered in _SHELL_TOOLS and "apply_patch" in str(
            tool_input.get("command") or "")):
        found.extend(_patch_targets(tool_input.get("input") or tool_input.get("patch")
                                    or tool_input.get("command")))
    kind = "write" if lowered in _WRITE_TOOLS else "read"
    for key, value in tool_input.items():
        if key.lower() in _SAVE_KEYS:
            found.extend(access for text in _strings(value) if text
                         for access in _named("write", text))
        if key.lower() in _ATTACH_KEYS:
            found.extend(_attached(value))
        if key.lower() not in _PATH_KEYS:
            continue
        for text in _strings(value):
            if text:
                # A working-directory option is where a command runs: reading it is enough.
                found.extend(_named("use" if key.lower() in _RUN_IN else kind, text))
    if lowered in ("glob", "grep", "find", "file_search"):
        pattern = tool_input.get("pattern")
        if isinstance(pattern, str) and (pattern.startswith("/") or _HOME_WORD.match(pattern)):
            found.append(Access("read", pattern))
        elif isinstance(pattern, str) and lowered != "grep":  # whose pattern is text to look for
            plain = Access("read", pattern)
            found.extend(access for access in _named("read", pattern) if access != plain)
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
    project = _normal(boundary.project, "/", resolve)
    here = cwd if cwd and posixpath.isabs(cwd) else project
    readable = [_normal(root, "/", resolve) for root in boundary.readable]
    closed = [_normal(root, "/", resolve) for root in boundary.closed]
    system = [posixpath.normpath(root) for root in boundary.system]
    outside: list[Access] = []
    reasons: list[str] = []
    for access in _accesses(tool_name, tool_input, here):
        if access.kind == "server":
            if access.target not in boundary.lane_servers:
                outside.append(access)
                reasons.append(f"MCP server {access.target} is not part of the lane")
            continue
        if access.kind == "network":
            outside.append(access)
            reasons.append("a network address is outside the project")
            continue
        if access.kind == "unreadable":
            outside.append(access)
            reasons.append("what it names cannot be judged")
            continue
        if access.kind == "move":
            outside.append(access)
            reasons.append("where it goes cannot be told from its text")
            continue
        raw = _expand_home(access.target, home)
        if _HOME_WORD.match(raw):
            outside.append(access)
            reasons.append("the home folder is outside the project")
            continue
        try:
            path = _normal(raw, here, resolve)
        except ValueError:  # no file can have this name, such as one with a null character
            outside.append(Access("unreadable", "path"))
            reasons.append("what it names cannot be judged")
            continue
        # A system path is also taken as written (/bin and /dev/stdout are links on many
        # hosts), but only when nothing in it goes back up out of there.
        written = posixpath.normpath(raw) if ".." not in raw.split("/") else ""
        if _inside(path, project) or any(_inside(written, sink) for sink in _SINKS):
            continue
        if access.kind != "write":
            if any(_inside(path, root) for root in readable) and not any(
                    _inside(path, root) for root in closed):
                continue
            if any(_inside(path, root) or _inside(written, root)
                   for root in system):
                continue
        outside.append(Access(access.kind, path))
        reasons.append(f"{path} is outside {project}")
    return Decision(not outside, tuple(dict.fromkeys(outside)), tool_name, tuple(reasons))


def boundary_from(project: str, *, readable: Iterable[str] = (), closed: Iterable[str] = (),
                  system: Sequence[str] | None = None,
                  lane_servers: Iterable[str] = ()) -> Boundary:
    """A boundary from configuration values; empty entries are ignored."""

    return Boundary(project=project,
                    readable=tuple(root for root in readable if root),
                    closed=tuple(root for root in closed if root),
                    system=tuple(system) if system is not None else DEFAULT_SYSTEM_ROOTS,
                    lane_servers=tuple(lane_servers) or DEFAULT_LANE_SERVERS)
