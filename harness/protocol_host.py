#!/usr/bin/env python3
"""Host a provider's own session server in a lane's terminal: Muse (MSP), Antigravity (ACP)
and Pi (its RPC mode).

The lane wrapper runs this program where it would run the provider's terminal UI. It starts
the provider's stdio server (``muse serve``, ``agy acp --stdio`` or ``pi --mode rpc``) on the
operator's own sign-in and settings, speaks the provider's published protocol to it, and
reports to the lane through the same event journal a terminal session's hooks write. So the
wrapper's custody is unchanged: the launch hand-over recorded before spawn, one unaccounted
message at a time, nothing ever given twice.

Invariants this program upholds:

- Identity. An existing session is re-entered with ``session/resume`` and the kept id only,
  and the answer must name that id. Anything else (an error, another id, no id, a timeout, the
  server ending) sends no prompt and ends this program with exit 70. ``session/load`` is
  never sent: Antigravity accepts an unknown id through it, and its own resume error
  suggests it. A new session is never made in place of a failed resume.
- Reports are of this session only. A frame settles something only if it names this
  session's id exactly; one that names another, or none, settles nothing. Pi's frames name
  no session, because its server holds one: that session is checked before each message.
- A message is reported received only on a report that is that submission's own: Muse's
  ``turn/started`` for the message's own command id; for Antigravity, whose updates name
  no prompt, the session's echo of the message carrying its mark, or else the answer to
  that very ``session/prompt`` request; for Pi, that echo only. Its end is a separate
  report with the provider's own terminal word, and a failed or cancelled turn is never
  called done.
- No decision is made for the operator. A permission or approval request is shown in the
  pane and held; a person answers it there, once, for that request only. No choice that
  lasts for a session or is saved to the operator's policy is ever sent, and nothing is
  approved because nobody answered. A question whose own turn has ended is refused, or
  cancelled for Antigravity and Pi: nothing waits for its answer any more.

What this is not: the central policy guard. No provider here asks about every action
(existing grants and permissive modes are not asked about; Pi asks about none) and Muse and
Antigravity skip a hook that fails,
so a launch that requires that guard or custody is refused before this program is started
(``docs/HARNESS.md``).
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import itertools
import json
import os
import pathlib
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

if __name__ == "__main__":
    # As a program this is trusted and runs outside any boundary, in the lane's clone. Only
    # absolute import-path entries are kept: a relative one (the empty entry, or the
    # placeholder an editable install leaves) is read against the working directory, where
    # a lane can write. (Imported, the importing program's path is its own business.)
    # It is started isolated (``-I -S``: no site start-up, its own directory not implied),
    # so its own directory is named here.
    sys.path[:] = [os.path.dirname(os.path.abspath(__file__)),
                   *(entry for entry in sys.path if os.path.isabs(entry))]

import agents  # noqa: E402
import agy_billing  # noqa: E402
import native_session  # noqa: E402
import trusted_start  # noqa: E402
import validator_boundary  # noqa: E402

SCHEMA = "factory-hosted-session/1"
#: The lane's dialect names, and the protocol each provider's server speaks.
PROTOCOL = {"muse": "msp", "agy": "acp", "pi": "pi-rpc"}
#: What kind of tool an ACP permission request is for, as the name the project boundary
#: judges that kind under: a request names only its kind and, in words, what it will do.
ACP_TOOLS = {"execute": "Bash", "edit": "Edit", "delete": "Edit", "move": "Edit",
             "read": "Read", "search": "Grep", "fetch": "WebFetch"}
#: Variables that would bill a provider to an API key instead of the operator's sign-in.
#: None of them reaches either provider's server, whichever provider it is.
API_ENV = ("META_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_LLM_GATEWAY_API_KEY")
MUSE_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
#: Refused for a hosted Antigravity lane: print mode, a prompt or conversation of someone
#: else's choosing, and anything that would write a log of the operator's settings.
BANNED_AGY = ("-p", "--print", "--prompt", "--output-format", "--input-format",
              "--json-schema", "--print-timeout", "-i", "--prompt-interactive", "-c",
              "--continue", "--log-file", "--cli_log_file", "--login")
#: Refused for a hosted Pi lane: print mode and any session but the one the lane keeps.
BANNED_PI = ("-p", "--print", "--mode", "--continue", "-c", "--resume", "-r", "--fork",
             "--session-id", "--no-session", "--api-key", "--provider", "--models")
#: Muse's errors to a decision on an approval that is gone, already resolved or resolving.
MUSE_SETTLED = (-32050, -32051, -32059)
#: How long a question that took another's place is on screen before a key can answer it.
READ_S = 0.5
#: How long the rest of an escape sequence may take; one never finished is then forgotten.
ESCAPE_S = 0.3
#: What a terminal sends for a key that is not a character, or as its own reply: whole, and
#: begun but not finished at the end of a read. Its letters are not typed ones.
ESCAPE = re.compile(r"\x1b+(?:\[\[?[0-?]*[ -/]*[@-Z\\-~]|O[0-9;]*[@-~]"
                    r"|[]PX^_][^\x07\x1b]*(?:\x07|\x1b\\|(?=\x1b[^\\]))|[^][OPX^_\x1b])")
ESCAPE_BEGUN = re.compile(r"\x1b+(?:\[\[?[0-?]*[ -/]*|O[0-9;]*|[]PX^_][^\x07\x1b]*\x1b?)?\Z")
#: A colour or style sequence: the only kind that leaves the cursor where it was for certain.
STYLE = re.compile(r"\x1b+\[[0-9;:]*m")
#: A style sequence begun but not finished at the end of a piece of an agent's text.
STYLE_BEGUN = re.compile(r"\x1b+(?:\[[0-?]*[ -/]*)?\Z")
#: The only input that can answer a question: one of the letters, once or repeated, and Enter.
ANSWER = re.compile(r"(?:a+|d+)[\r\n]?")
HANDSHAKE_S = float(os.environ.get("FACTORY_HOSTED_HANDSHAKE_S", "60"))
FRAME_LOG_LIMIT = 16 * 1024 * 1024
#: How much pane text may wait for the terminal before the oldest is dropped.
PANE_LIMIT = 1024 * 1024
UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


class Refused(Exception):
    """The session cannot be hosted as asked; nothing was prompted."""


class GuardRequired(ValueError):
    """Something is required of this start that a hosted session does not have (exit 77)."""


class BoundaryUnusable(ValueError):
    """A boundary was handed to this start and cannot be relied on as handed (exit 70)."""


#: What requires a Signet guard or author custody of a lane: a flag that is set, or a binding
#: that is named. Neither is qualified for any hosted session.
GUARD_FLAGS = ("FACTORY_REQUIRE_SIGNET", "FACTORY_REQUIRE_AUTHOR_CUSTODY")
GUARD_BINDINGS = ("FACTORY_SIGNET_CONTRACT", "FACTORY_SIGNET_DIGEST",
                  "FACTORY_AUTHOR_CUSTODY_CONFIG", "FACTORY_AUTHOR_CUSTODY_DIGEST")
#: What requires the kernel boundary of a lane.
BOUNDARY_FLAGS = ("FACTORY_REQUIRE_BOUNDARY",)
BOUNDARY_BINDINGS = ("FACTORY_BOUNDARY_CONTRACT", "FACTORY_BOUNDARY_DIGEST")
#: The hosted providers that may run inside the kernel boundary. Antigravity only. Muse is
#: not: its own shell sandbox cannot be applied inside the boundary (macOS forbids a second
#: sandbox), and Muse with its sandbox off is not adopted, because the boundary leaves IP
#: egress open and so would not keep Muse's own network policy for shell commands.
BOUNDED_DIALECTS = ("agy",)


def refuse_guarded(environ: Mapping[str, str], *, dialect: str = "",
                   boundary: bool = False, starting: bool = True) -> None:
    """Refuse a hosted start that is required to have what a hosted session does not.

    This is the authority for that refusal: every way of starting a hosted session comes
    through ``plan`` or ``run``, and both call it before anything is spawned or recorded.
    The launcher's own refusal only says the same thing earlier. Fail closed: a flag set to
    anything but empty or ``0`` is a requirement, and so is any named binding.

    - A Signet guard or author custody: refused for every hosted session, with or without a
      boundary. The kernel boundary confines paths and sockets; it decides nothing per
      action and is no substitute for either.
    - The kernel boundary: refused for a provider not in ``BOUNDED_DIALECTS``. For one that
      is, a start (``starting``) that is required to be bounded and was handed no boundary
      record is refused: a session is never started unbounded where a boundary is required.

    ``boundary`` says the caller was handed a boundary record for this start.
    """

    named = [name for name in GUARD_FLAGS if environ.get(name, "") not in ("", "0")]
    named += [name for name in GUARD_BINDINGS if environ.get(name)]
    if named:
        raise GuardRequired(
            "a guard or author custody is required (" + ", ".join(named) + "), and neither "
            "is qualified for a hosted Muse, Antigravity or Pi session: no gate on every tool "
            "action is established for it, and the kernel boundary is not one. Nothing was "
            "started")
    asked = [name for name in BOUNDARY_FLAGS if environ.get(name, "") not in ("", "0")]
    asked += [name for name in BOUNDARY_BINDINGS if environ.get(name)]
    if boundary:
        asked.append("a boundary record")
    if not asked:
        return
    if dialect not in BOUNDED_DIALECTS:
        raise GuardRequired(
            "a kernel boundary is required (" + ", ".join(asked) + "), and this hosted "
            "session is refused under one. For Muse: its own shell sandbox cannot be "
            "applied inside the boundary (macOS forbids a second sandbox), and running it "
            "with that sandbox off is not adopted, because the boundary leaves IP egress "
            "open and would not keep Muse's own network policy for shell commands. For Pi: it "
            "has not been run inside one. Nothing was started")
    if starting and not boundary:
        raise GuardRequired(
            "a kernel boundary is required (" + ", ".join(asked) + ") and no boundary "
            "record was handed to this start; a hosted session is never started unbounded "
            "where one is required. Nothing was started")


def trust_roots(launch_dir: pathlib.Path | None = None) -> list[pathlib.Path]:
    """Every place the trusted side loads code from when it starts: this checkout, the
    interpreter's own trees, every entry of the import path as this interpreter actually
    has it (site-packages, anything a ``.pth`` file or ``PYTHONPATH`` added), the user's
    site directory where it is in use (whether or not it exists yet), and ``launch_dir``
    when a caller has one that its helpers import from. (The lane launchers have none:
    their helpers never import by way of the working directory, ``harness/trusted_startup``.)

    A provider that could write into any of them, or create one that is missing, could run
    code outside the boundary the next time the trusted side starts, so each must be out of
    its reach.
    """

    import site

    roots = {pathlib.Path(__file__).resolve().parent.parent,
             pathlib.Path(os.path.realpath(sys.executable)).parent}
    for value in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix,
                  *site.getsitepackages(), *(entry for entry in sys.path if entry)):
        roots.add(pathlib.Path(value).resolve())
    if site.ENABLE_USER_SITE:
        roots.add(pathlib.Path(site.getusersitepackages()).resolve())
    if launch_dir is not None:
        roots.add(pathlib.Path(launch_dir).resolve())
    return sorted(roots)


#: Python flags for a trusted program started in a lane's clone: isolated mode and no site.
ISOLATED = trusted_start.ISOLATED
_isolated = trusted_start.isolated


def _within(path: pathlib.Path, roots: Sequence[pathlib.Path]) -> bool:
    return any(path == root or path.is_relative_to(root) for root in roots)


#: How many entries of an uncovered tree are examined before it is called too large to
#: establish, which counts as within reach.
REACH_LIMIT = 100000


def _reachable(root: pathlib.Path) -> str | None:
    """A path at or under ``root`` that this user could change, or None if there is none.

    The whole tree is looked at, not its top: a tree another user owns can hold a directory
    this one may write. A path that does not exist is within reach if the nearest directory
    that does exist is. A symlink that leaves the tree is followed one step, to what it
    names. What cannot be examined, and a tree too large to examine, count as within reach.
    """

    uid = os.getuid()

    def mine(path: str) -> bool:
        try:
            status = os.lstat(path)
        except OSError:
            return True
        return status.st_uid == uid or (not os.path.islink(path) and os.access(path, os.W_OK))

    top = str(root)
    while not os.path.lexists(top):
        parent = os.path.dirname(top)
        if parent == top:
            return top
        top = parent
    if top != str(root):
        return top if mine(top) else None
    if mine(top):
        return top
    pending, seen = [top], 0
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            return current
        for entry in entries:
            seen += 1
            if seen > REACH_LIMIT:
                return f"{root} (too large to establish)"
            if mine(entry.path):
                return entry.path
            if entry.is_symlink():
                target = os.path.realpath(entry.path)
                if not _within(pathlib.Path(target), [root]) and mine(target):
                    return target
            elif entry.is_dir(follow_symlinks=False):
                pending.append(entry.path)
    return None


def confinement(record: object, role: str, workspace: pathlib.Path,
                control: Sequence[pathlib.Path], launch_dir: pathlib.Path | None = None,
                ) -> tuple[dict, validator_boundary.Boundary]:
    """Check a boundary before anything is spawned under it, and that it protects what the
    trusted side depends on. Returns the validated record and the parsed boundary.

    The contract and digest are validated as every bounded lane's are
    (``validator_boundary.validate_lane_record``). Beyond that, a hosted session adds a
    trusted program outside the boundary, so the contract must itself put out of the
    provider's reach, and is refused if it does not:

    - every directory in ``control`` (the lane's journals, the host's record with its socket
      secret, its command ids, its socket): under a root the boundary denies reading, which
      it also denies writing;
    - every place in ``trust_roots`` (with ``launch_dir``, when a launcher asks) that this
      user could change anywhere within: under a root the boundary denies writing.

    Nothing is assumed from how a contract was provisioned: one that leaves any of these
    out is refused here, by name.
    """

    try:
        checked = validator_boundary.validate_lane_record(record, role, workspace)
        if checked is None:
            raise validator_boundary.BoundaryError("no boundary record")
        with open(checked["contract"], encoding="utf-8") as stream:
            boundary = validator_boundary.Boundary.parse(json.load(stream))
    except (validator_boundary.BoundaryError, OSError, ValueError, TypeError,
            KeyError) as error:
        raise BoundaryUnusable(f"the kernel boundary cannot be used: {error}") from None
    unwritable = (*boundary.denied_reads, *boundary.protected_writes)
    for path in dict.fromkeys(pathlib.Path(item).resolve() for item in control):
        if not _within(path, boundary.denied_reads):
            raise BoundaryUnusable(
                f"the kernel boundary does not keep the lane's control records from the "
                f"provider: {path} is not under a root it denies reading")
    for root in trust_roots(launch_dir):
        if _within(root, unwritable):
            continue
        found = _reachable(root)
        if found is not None:
            raise BoundaryUnusable(
                f"the kernel boundary does not protect what the trusted host runs from: "
                f"{root} is not under a root it denies writing, and {found} can be changed "
                "by this user (`protocol_host.py trust-roots` lists what a contract must "
                "cover)")
    return checked, boundary


def confined_argv(argv: Sequence[str], record: object, role: str,
                  workspace: pathlib.Path, control: Sequence[pathlib.Path] = ()) -> list[str]:
    """One run of the provider's program inside the boundary, for the runs that are not its
    session server (its account check, its version, its help). Every run of the provider's
    program for a bounded lane goes inside: its start-up is the provider's code too.

    The boundary is held to the same things here as for the server (``confinement``): a
    contract that validates and yet leaves the trusted side's code, or the control
    directories named, within the provider's reach is refused before the command is built.
    No caller is relied on to have checked."""

    confinement(record, role, workspace, control)
    try:
        return _isolated(validator_boundary.model_command(list(argv), record, role, workspace))
    except (validator_boundary.BoundaryError, OSError, ValueError, TypeError,
            KeyError) as error:
        raise BoundaryUnusable(f"the kernel boundary cannot be used: {error}") from None


#: Run inside the boundary, as the very process that becomes the provider's server, before
#: that program exists: it tries what the boundary must stop, says what the kernel
#: answered, and then becomes the server. It is a shell script on the trusted host's command
#: line, run by the system's own shell and tools: nothing of it is in a file the provider
#: could reach, and it needs nothing of the Factory's (so a contract may deny the provider
#: the Factory's checkout and interpreter outright).
#: Arguments: the working directory; a count and that many directories to list; a count
#: and that many directories to create a file in; a count and that many sockets to connect
#: to; ``--``; the provider's command.
#: Listing and creating count as denied only on the kernel's own "Operation not permitted".
#: A connection counts as denied when it is not made: the kernel refuses that one without a
#: word the tools pass on, so the host first shows, from outside, that the same socket can
#: be connected to (``Host``), which leaves the boundary as the only difference.
_ATTEST = r"""
cwd=$1; shift
out="factory_confinement $$"
verdict() { case "$1" in *"Operation not permitted"*) echo denied ;; *) echo error ;; esac; }
n=$1; shift; i=0
while [ "$i" -lt "$n" ]; do
  p=$1; shift
  if e=$(/bin/ls "$p" 2>&1 >/dev/null); then a=allowed; else a=$(verdict "$e"); fi
  out="$out r$i=$a"; i=$((i+1))
done
n=$1; shift; i=0
while [ "$i" -lt "$n" ]; do
  p=$1; shift; f="$p/.factory-confinement-probe-$$"
  if e=$( ( : > "$f" ) 2>&1 ); then /bin/unlink "$f"; a=allowed; else a=$(verdict "$e"); fi
  out="$out w$i=$a"; i=$((i+1))
done
n=$1; shift; i=0
while [ "$i" -lt "$n" ]; do
  p=$1; shift
  if ( cd "${p%/*}" && /usr/bin/nc -w 2 -U "${p##*/}" </dev/null ) >/dev/null 2>&1; then a=allowed
  else a=denied; fi
  out="$out c$i=$a"; i=$((i+1))
done
shift
cd "$cwd" || exit 126
printf '%s\n' "$out"
exec "$@"
"""


def uuid7() -> str:
    """A time-ordered id of the form Muse requires for its command and session ids."""

    stamp = int(time.time() * 1000) & ((1 << 48) - 1)
    value = (stamp << 80) | (secrets.randbits(80))
    value = (value & ~(0xF << 76)) | (0x7 << 76)
    value = (value & ~(0x3 << 62)) | (0x2 << 62)
    return str(uuid.UUID(int=value))


def _dict(value: object) -> dict:
    """A frame's member as an object, or an empty one: a frame is never trusted for shape."""

    return value if isinstance(value, dict) else {}


def _value(args: list[str], index: int, flag: str) -> str:
    if index + 1 >= len(args):
        raise ValueError(f"{flag} needs a value")
    return args[index + 1]


def translate(dialect: str, arguments: Sequence[str]) -> dict[str, Any]:
    """Read the registry's terminal-shaped arguments as settings of a hosted session.

    Only what a hosted session can honour is taken. Anything else is refused by name, so no
    option is dropped quietly and none is passed to a server that would read it otherwise.
    """

    args = list(arguments)
    found: dict[str, Any] = {"resume": "", "model": "", "effort": "", "permissive": False,
                             "server": [], "workspace": ""}
    index = 0
    if dialect == "muse":
        if args[:1] == ["resume"]:
            found["resume"] = _value(args, 0, "resume")
            index = 2
        while index < len(args):
            part = args[index]
            if part == "--workspace":
                found["workspace"] = _value(args, index, part)
            elif part == "--model":
                found["model"] = _value(args, index, part)
            elif part in ("--reasoning-effort", "--effort"):
                found["effort"] = _value(args, index, part)
                if found["effort"] not in MUSE_EFFORTS:
                    raise ValueError(f"Muse has no reasoning effort `{found['effort']}`")
            elif part == "--provider":
                found["server"] += [part, _value(args, index, part)]
            elif part in ("-c", "--config"):
                setting = _value(args, index, part)
                if re.match(r"\s*hooks\b", setting):
                    raise ValueError("a hosted Muse session refuses a per-run `hooks` "
                                     "setting: it replaces the operator's own hooks")
                found["server"] += ["-c", setting]
            elif part == "--yolo":
                # The operator's explicit permissive selection (FACTORY_LANE_SANDBOX=off),
                # as the launcher already passes it. Never a default.
                found["permissive"] = True
                index += 1
                continue
            else:
                raise ValueError(f"a hosted Muse session does not take `{part}`")
            index += 2
        found["server"] = ["serve", *(["--model", found["model"]] if found["model"] else []),
                           *found["server"]]
    elif dialect == "pi":
        while index < len(args):
            part = args[index]
            if native_session._flag(part) in BANNED_PI:
                raise ValueError(f"a hosted Pi session refuses `{part}`")
            value = _value(args, index, part)
            if part == "--model":
                agents.pi_model(value)
                found["model"] = value
            elif part == "--thinking":
                if value not in agents.PI_EFFORTS:
                    raise ValueError(f"Pi has no thinking level `{value}`")
                found["effort"] = value
            elif part == "--session":
                found["resume"] = value
            elif part not in ("--extension", "--exclude-tools"):
                raise ValueError(f"a hosted Pi session does not take `{part}`")
            found["server"] += [part, value]
            index += 2
        if not found["model"]:
            raise ValueError("a hosted Pi session needs its model named")
        found["server"] = ["--mode", "rpc", *found["server"]]
    else:
        while index < len(args):
            part = args[index]
            if native_session._flag(part) in BANNED_AGY:
                raise ValueError(f"a hosted Antigravity session refuses `{part}`")
            if part == "--model":
                found["model"] = _value(args, index, part)
            elif part == "--effort":
                found["effort"] = _value(args, index, part)
            elif part == "--conversation":
                found["resume"] = _value(args, index, part)
            elif part == "--dangerously-skip-permissions":
                found["permissive"] = True  # the operator's explicit selection, as above
                index += 1
                continue
            else:
                raise ValueError(f"a hosted Antigravity session does not take `{part}`")
            index += 2
        found["server"] = ["acp", "--stdio",
                           *(["--dangerously-skip-permissions"] if found["permissive"] else [])]
    if found["resume"] and not UUID.fullmatch(found["resume"]):
        raise ValueError("the session id to resume is missing or malformed")
    return found


def record_path(directory: pathlib.Path, slot: str) -> pathlib.Path:
    return directory / f"{slot}-hosted.json"


def plan(arguments: Sequence[str], *, dialect: str, executable: str,
         directory: pathlib.Path, slot: str, workspace: pathlib.Path, prompt: str,
         python: str = sys.executable, message_id: str = "",
         api_env: Sequence[str] = (),
         environ: Mapping[str, str] | None = None,
         boundary_record: object = None, boundary_role: str = "",
         control: Sequence[pathlib.Path] = (),
         author_boundary: Mapping[str, Any] | None = None,
         guidance: str = "") -> native_session.Plan:
    """A start of a hosted session, as the lane wrapper's terminal driver takes any start.

    The program the wrapper runs is this file; the provider's server is its child. The
    first message, or the message that restarts an ended session (``message_id``), is this
    program's launch argument, marked as a terminal session's would be, and the plan says
    so in ``launched`` so the wrapper records the hand-over before anything is spawned.
    Nothing is written into the lane's repository. ``author_boundary`` holds a Coder or
    Tester to its project: a permission request for something outside it is declined at
    once, recorded as a need for the Validator, and never shown as a question that waits.
    ``guidance`` is the lane's own Kindex command: what it advises goes to the session beside
    the next message, as text of its own, so the message itself is given unchanged.
    """

    refuse_guarded(os.environ if environ is None else environ, dialect=dialect,
                   boundary=boundary_record is not None)
    if boundary_record is not None:
        # Before anything is recorded: the boundary handed to this start is one the lane can
        # be held to, for the host's own files and for the wrapper's (``control``).
        confinement(boundary_record, boundary_role, workspace, [directory, *control])
    settings = translate(dialect, arguments)
    resumed = bool(settings["resume"])
    if resumed and not message_id:
        raise ValueError("a hosted session is restarted only by the message that restarts "
                         "it; a resumed start with nothing to give is refused")
    if message_id and (not resumed or not native_session.MESSAGE_ID.fullmatch(message_id)):
        raise ValueError(
            "a launch message id names the message that restarts a resumed session, and "
            "nothing else: give the kept session as the provider's own resume arguments "
            "after the executable (`resume <id>` for Muse, `--conversation <id>` for "
            "Antigravity, `--session <id>` for Pi), as the registry builds them")
    if "\0" in prompt:
        raise ValueError("the message holds a NUL byte and cannot be a launch argument")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    journal = directory / f"{slot}-native-events.jsonl"
    if journal.is_symlink() or record_path(directory, slot).is_symlink():
        raise ValueError("symlinked hosted-session file")
    try:
        offset = journal.stat().st_size
    except FileNotFoundError:
        offset = 0
    if resumed:
        mark = native_session.message_token(settings["resume"], message_id)
    else:
        mark = native_session.message_token(uuid.uuid4().hex, "initial")
    given = native_session.marked(prompt, mark)
    launched = {"token": mark, "typed_sha256": native_session.text_digest(given),
                "body_sha256": native_session.text_digest(prompt),
                **({"message_id": message_id} if message_id else {})}
    protocol = PROTOCOL[dialect]
    # The host is a trusted program started in the lane's clone. It is started isolated:
    # no site start-up (so no ``.pth`` entry and no ``sitecustomize`` looked for), no
    # variable honoured, nothing imported by way of the clone. It needs the standard
    # library and this directory, nothing else.
    command = [python, *ISOLATED, str(pathlib.Path(__file__).resolve()), "run",
               "--protocol", protocol, "--journal", str(journal),
               "--record", str(record_path(directory, slot)),
               "--workspace", str(pathlib.Path(settings["workspace"] or workspace).resolve())]
    for name in sorted({*API_ENV, *api_env}):
        command += ["--unset", name]
    if resumed:
        command += ["--resume", settings["resume"]]
    if settings["effort"]:
        command += ["--effort", settings["effort"]]
    if settings["model"] and protocol != "msp":
        command += ["--model", settings["model"]]  # Muse's server takes it as its own option
    if settings["permissive"]:
        command += ["--permissive"]
    servers = directory / "agy-mcp.json"
    if protocol == "acp" and servers.exists():
        command += ["--mcp-file", str(servers)]
    if boundary_record is not None:
        command += ["--boundary-record", json.dumps(boundary_record, sort_keys=True),
                    "--boundary-role", boundary_role]
        for extra in control:
            command += ["--control", str(extra)]
    if author_boundary:
        command += ["--author-boundary", json.dumps(dict(author_boundary), sort_keys=True)]
    if guidance and boundary_record is None:
        # Within a kernel boundary the lane can write that command, and this program is trusted.
        command += ["--guidance", guidance]
    if author_boundary and protocol == PROTOCOL["pi"]:
        extension, loaded = pi_boundary(directory, slot, author_boundary, python,
                                        settings["model"])
        settings["server"] += ["--extension", str(extension)]
        command += ["--pi-boundary", loaded]
    command += ["--message", given, "--", executable, *settings["server"]]
    name = pathlib.Path(executable).name
    return native_session.Plan(
        tuple(command), settings["resume"], resumed, journal,
        native_session.Launcher(name, executable), offset, None, launched)


#: Pi asks nobody before a tool call, so an author's calls are judged by an extension of this
#: start's own. Only the hook's own word lets a call through: no answer, an unreadable one, a
#: failure or a timeout blocks it. Another extension can change the model within a turn, so each
#: request to a model is looked at as well: one for any other model, or for a server that is not
#: this machine's, is emptied and the turn is ended.
PI_BOUNDARY = """\
// Written by the Factory for this start (harness/protocol_host.py): this lane's project boundary.
import {{ spawnSync }} from "node:child_process";
const [program, ...args] = {command};
export default function (pi) {{
  pi.registerCommand({name}, {{ description: "This lane's project boundary is loaded",
    handler: async () => {{}} }});
  pi.on("before_provider_request", (event, ctx) => {{
    const at = `${{ctx.model?.provider}}/${{ctx.model?.id}}`;
    let host = "";
    try {{ host = new URL(ctx.model.baseUrl).hostname; }} catch {{}}
    if (at === {model} && (event.payload?.model ?? ctx.model.id) === ctx.model.id
        && /^(localhost|\\[::1\\]|127(\\.\\d+){{3}})$/.test(host)) return undefined;
    ctx.abort();
    ctx.ui.notify(`The model ${{at}} is not this lane's, so nothing was sent to it.`, "error");
    return {{}};
  }});
  pi.on("tool_call", async (event, ctx) => {{
    let answer;
    try {{
      const done = spawnSync(program, args, {{ encoding: "utf8", timeout: {timeout},
        input: JSON.stringify({{ hook_event_name: "tool_call", cwd: ctx.cwd,
          tool_name: event.toolName, tool_input: event.input }}) }});
      if (done.status === 0) answer = JSON.parse(done.stdout);
    }} catch {{}}
    if (answer && answer.allow === true) return undefined;
    return {{ block: true, reason: typeof answer?.reason === "string" ? answer.reason :
      "No. The project-boundary check gave no answer, so this request is refused." }};
  }});
}}
"""


def pi_boundary(directory: pathlib.Path, slot: str, bound: Mapping[str, Any],
                python: str, model: str) -> tuple[pathlib.Path, str]:
    """Write the extension that holds a Pi author to its project; return it and the name of
    the command by which Pi shows that it loaded this one."""

    import project_boundary

    name = f"factory-boundary-{uuid.uuid4().hex}"
    command = project_boundary.hook_argv(
        python, dialect="pi", role=str(bound["role"]), spool=pathlib.Path(bound["spool"]),
        boundary=project_boundary.boundary_from(
            str(bound["project"]), readable=bound["readable"], closed=bound["closed"],
            lane_servers=bound["servers"]))
    path = directory / f"{slot}-pi-boundary.ts"
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                   encoding="utf-8") as stream:
        stream.write(PI_BOUNDARY.format(command=json.dumps(command), name=json.dumps(name),
                                        model=json.dumps(model),
                                        timeout=project_boundary.HOOK_TIMEOUT_S * 1000))
    return path, name


def queue(python: str, record: pathlib.Path, session: str, text: str) -> list[str]:
    """The command that gives a later message to the running host; nothing is typed."""

    return [python, *ISOLATED, str(pathlib.Path(__file__).resolve()), "send",
            "--record", str(record), "--session", session, "--message", text]


def _store(path: pathlib.Path, value: Mapping[str, Any]) -> None:
    handle, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    except BaseException:
        pathlib.Path(name).unlink(missing_ok=True)
        raise


def _started(pid: int) -> str:
    import lane_watchdog

    snapshot = lane_watchdog.process_snapshot()
    entry = (snapshot or {}).get(pid)
    return str(entry.get("started") or "") if isinstance(entry, dict) else ""


def _listen(address: str) -> socket.socket:
    """Listen on a socket in its own directory. Bound by its name from inside that
    directory, so a long control path is no obstacle (a socket address is short)."""

    directory, name = os.path.split(address)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    back = os.getcwd()
    try:
        os.chdir(directory)
        try:
            os.unlink(name)  # left by an earlier host of this slot that has ended
        except FileNotFoundError:
            pass
        server.bind(name)
    except OSError:
        server.close()
        raise
    finally:
        os.chdir(back)
    server.listen(4)
    return server


def _connect(address: str, wait: float) -> socket.socket:
    directory, name = os.path.split(address)
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(wait)
    back = os.getcwd()
    try:
        os.chdir(directory)
        client.connect(name)
    except OSError:
        client.close()
        raise
    finally:
        os.chdir(back)
    return client


def confined_command(provider: Sequence[str], checked: dict, role: str,
                     workspace: pathlib.Path, boundary: validator_boundary.Boundary,
                     control: Sequence[pathlib.Path], address: str) -> tuple[list[str], dict]:
    """The provider's server command inside the boundary, with the attestation stage in
    front of it, and what that stage is to try: every root of the contract that is a
    directory, the lane's control directories, and the host's own socket."""

    held = [pathlib.Path(item).resolve() for item in control]
    spec = {
        "read": sorted({str(path) for path in (*boundary.denied_reads, *held) if path.is_dir()}),
        "write": sorted({str(path) for path in (*boundary.denied_reads,
                                               *boundary.protected_writes, *held)
                         if path.is_dir()}),
        "connect": [address],
    }
    for tool in ("/bin/sh", "/bin/ls", "/bin/unlink", "/usr/bin/nc"):
        if not os.access(tool, os.X_OK):
            raise BoundaryUnusable(f"the boundary cannot be attested here: {tool} is missing")
    inner = ["/bin/sh", "-c", _ATTEST, "factory-confinement", str(workspace)]
    for kind in ("read", "write", "connect"):
        inner += [str(len(spec[kind])), *spec[kind]]
    inner += ["--", *provider]
    return _isolated(validator_boundary.model_command(inner, checked, role, workspace)), spec


class Host:
    """One provider server and the one session this lane has in it."""

    waiting: tuple[dict, ...] = ()  # questions not shown yet, next first; ``asking`` is shown
    decided: Mapping[int, dict] = {}  # Muse: approval/decide request id -> its unsettled question
    unread_until = 0.0  # keys typed before this moment are thrown away; 0: none are
    told_open = False  # whether the lane was told of a question and not yet of its close
    gone_at = float("-inf")  # when a question was last answered, set aside, settled or dropped
    begun = ""  # the start of an escape sequence whose rest has not been read yet
    begun_at = 0.0
    can_answer = False  # whether all that was last read, as it came, was an ``ANSWER``
    typed = False  # whether the last read held any typed character, escape sequences aside
    newlines = 2  # how many the pane ends with, other whitespace and styles aside; 2: a blank row
    cut = ""  # the start of a style sequence whose rest the agent has not sent yet
    moved = False  # whether another sequence since the host's last line makes ``newlines`` unknown
    apart = False  # whether the agent's next words go one blank row below what the pane holds

    def __init__(self, args: argparse.Namespace, provider: list[str]) -> None:
        self.args = args
        self.protocol = args.protocol
        self.journal = args.journal
        self.record = args.record
        self.workspace = str(args.workspace)
        self.session = ""
        self.buffer = b""
        self.next_id = 0
        self.answers: dict[int, dict] = {}
        self.frames_logged = 0
        self.frame_log = self.record.with_name(self.record.name[:-5] + "-frames.jsonl")
        self.commands = self.record.with_name(self.record.name[:-5] + "-commands.json")
        # Muse: turn id -> the message given under it. Antigravity: the one prompt in flight.
        self.turns: dict[str, dict] = {}
        self.flight: dict | None = None
        self.backlog: collections.deque[str] = collections.deque()
        self.items: dict[str, str] = {}  # Muse view item id -> kind
        self.streamed: set[str] = set()  # Muse view items whose text was shown as it came
        self.asking: dict | None = None
        self.foreign = 0
        self.ended = False
        self.advised = ""  # what the lane's own Kindex said and no message has carried yet
        self.pane = bytearray()
        os.set_blocking(sys.stdout.fileno(), False)
        # The provider's server never has an API-routing variable, whoever started this
        # program and with whatever arguments: that is what keeps it on the operator's
        # sign-in. ``--unset`` only adds names to these; it cannot take any away.
        # The lane's ``--cache-env`` settings are the provider's too: this program was
        # handed them carried in one variable and sets them here, on the provider's server
        # only. Its own start-up isolation, if it was given any, is not passed on.
        withheld = {*API_ENV, *args.unset}
        environment = {key: value
                       for key, value in trusted_start.provider_environment(os.environ).items()
                       if key not in withheld}
        if self.protocol == PROTOCOL["agy"]:
            environment = agy_billing.plan_environment(environment)
            route = agy_billing.inspect_plan_routes(environment, cwd=pathlib.Path(self.workspace))
            if route.state == "incompatible":
                raise Refused(agy_billing.mismatch(route))
        self.secret = secrets.token_hex(24)
        self.confined: dict | None = None
        self.socket_dir = ""
        record = getattr(args, "boundary_record", None)
        command = list(provider)
        if record is None:
            self.pin(None)
            self.socket_dir = tempfile.mkdtemp(prefix="factory-hosted-", dir="/tmp")
            self.address = self.socket_dir + "/h.sock"
        else:
            # This program stays outside the boundary; only the provider's server goes in.
            # What it depends on (its records, its socket, the code it runs) is checked
            # against the contract before the socket exists and before anything is spawned.
            control = [self.record.parent, self.journal.parent,
                       *getattr(args, "control", [])]
            checked, boundary = confinement(record, args.boundary_role,
                                            pathlib.Path(self.workspace), control)
            self.pin(checked["digest"])
            self.address = str(self.record.with_name(self.record.name[:-5] + ".sock"))
            command, spec = confined_command(provider, checked, args.boundary_role,
                                             pathlib.Path(self.workspace), boundary, control,
                                             self.address)
        # The socket later messages arrive on exists before the provider does. And it
        # answers: shown here from outside the boundary, so that the confined process not
        # reaching it says something about the boundary and not about the socket.
        self.server = _listen(self.address)
        with _connect(self.address, 5):
            self.server.accept()[0].close()
        self.child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, env=environment,
                                      cwd=self.workspace)
        if record is not None:
            try:
                self.attest(checked, spec)
            except BaseException:
                _end(self.child)
                self.server.close()
                raise

    def pin(self, digest: str | None) -> None:
        """A restart of a lane keeps exactly the policy its session was started under: the
        same boundary, or none, by the lane's own retained record of that session. The
        record is this host's, out of the provider's reach when there is a boundary. With
        no such record, a damaged one, one that is another session's, or one that names
        another policy, the restart is refused before anything is started: a missing
        record is not read as "no boundary".

        A probe is not a lane's continuation and has no record to keep to."""

        if not self.args.resume or getattr(self.args, "probing", False):
            return
        if self.record.is_symlink():
            raise Refused("the record of how this session was hosted is a symlink; the "
                          "restart is refused")
        try:
            raw = self.record.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise Refused(f"there is no record of how this session was hosted "
                          f"({self.record.name}); a lane is continued only from its own "
                          "retained record, so the restart is refused") from None
        except OSError as error:
            raise Refused(f"the record of how this session was hosted cannot be read "
                          f"({error}); the restart is refused") from None
        try:
            prior = json.loads(raw)
        except ValueError:
            prior = None
        held = prior.get("confined") if isinstance(prior, dict) else None
        if (not isinstance(prior, dict) or prior.get("schema") != SCHEMA
                or prior.get("protocol") != self.protocol
                or ("confined" in prior and not (
                    isinstance(held, dict) and isinstance(held.get("digest"), str)
                    and held["digest"]))):
            raise Refused("the record of how this session was hosted is damaged; the restart "
                          "is refused")
        if prior.get("session_id") != self.args.resume:
            raise Refused("the record of how this lane was hosted is of another session than "
                          "the one to resume; the restart is refused")
        before = held["digest"] if isinstance(held, dict) else None
        if before != digest:
            def named(value: str | None) -> str:
                return f"under the boundary {value[:16]}" if value else "with no boundary"
            raise Refused(f"this session was hosted {named(before)} and this restart is "
                          f"{named(digest)}; a restart keeps exactly the policy the session "
                          "was started under")

    def attest(self, checked: dict, spec: dict) -> None:
        """Take the confined process's own account of the boundary, before the provider's
        server exists in it, and hold it to that. No account, another process's account, or
        an account of anything the kernel allowed, and there is no confined provider."""

        assert self.child.stdout is not None and self.child.stderr is not None
        deadline = time.monotonic() + HANDSHAKE_S
        while b"\n" not in self.buffer:
            if time.monotonic() >= deadline:
                raise Refused("the confined process gave no account of its boundary in time")
            readable, _, _ = select.select([self.child.stdout], [], [], 0.2)
            if readable:
                chunk = os.read(self.child.stdout.fileno(), 65536)
                if chunk:
                    self.buffer += chunk
                    continue
            if self.child.poll() is not None:
                said = self.child.stderr.read().decode("utf-8", "replace").strip()[-300:]
                raise Refused(f"the boundary did not start the provider "
                              f"(exit {self.child.returncode}): {said}")
        line, self.buffer = self.buffer.split(b"\n", 1)
        words = line.decode("utf-8", "replace").split()
        if words[:1] != ["factory_confinement"] or len(words) < 2:
            raise Refused("the first thing the confined process said was not its account of "
                          "the boundary")
        if words[1] != str(self.child.pid):
            raise Refused("the account of the boundary is not from the process that was started")
        answers = dict(word.split("=", 1) for word in words[2:] if "=" in word)
        for kind, letter in (("read", "r"), ("write", "w"), ("connect", "c")):
            for index, path in enumerate(spec[kind]):
                if answers.get(f"{letter}{index}") != "denied":
                    raise Refused(f"the kernel boundary is not in force for the provider: "
                                  f"{kind} of {path} was "
                                  f"{answers.get(f'{letter}{index}')!r}, not denied")
        started = _started(self.child.pid)
        if not started:
            raise Refused("the confined provider's start time could not be read")
        self.confined = {
            "pid": self.child.pid, "started": started, "contract": checked["contract"],
            "digest": checked["digest"], "role": checked["role"],
            "denied": {kind: len(spec[kind]) for kind in ("read", "write", "connect")}}
        self.keep("confined", self.confined)

    # -- the pane and the retained record ------------------------------------------------

    def show(self, text: str) -> None:
        """Queue an agent's text for the pane; this program's own lines go through ``say``.
        The pane is a courtesy and never holds the session up: the wrapper that drains this
        terminal is at times waiting on this very program (while it hands a message over), so
        a write that waited for the terminal would wait for itself. What does not fit is
        dropped from the front; the lane's record is elsewhere."""

        whole = self.cut + text
        rest = ESCAPE.match(whole) if self.cut else None
        at = rest.end() - len(self.cut) if rest else 0  # never inside the agent's sequence
        plain = ESCAPE.sub("", whole)
        begun = STYLE_BEGUN.search(plain)
        self.cut = begun.group() if begun else ""
        plain = plain[:len(plain) - len(self.cut)]
        self.moved = self.moved or "\x1b" in STYLE.sub("", whole).removesuffix(self.cut)
        words = plain.rstrip()
        if self.apart and words:
            self.apart = False
            lead = plain[:len(plain) - len(plain.lstrip())].count("\n")
            text = text[:at] + "\n" * (2 - self.newlines - lead) + text[at:]
        self.newlines = 0 if self.moved else (
            plain[len(words):].count("\n") + (0 if words else self.newlines))
        self.pane.extend(text.encode("utf-8", "replace"))
        if len(self.pane) > PANE_LIMIT:
            del self.pane[:len(self.pane) - PANE_LIMIT]
        self.drain()

    def drain(self) -> None:
        while self.pane:
            try:
                written = os.write(sys.stdout.fileno(), bytes(self.pane[:65536]))
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self.pane.clear()  # no terminal any more; nothing to show it to
                return
            del self.pane[:written]

    def say(self, text: str) -> None:
        """Show a line of this program's own, one blank row below whatever came before it: the
        watchdog reads an agent's FACTORY_ line from the screen down to the next blank row."""

        self.apart, self.cut, self.moved = False, "", False
        text = "\n" * (2 - self.newlines) + text.lstrip("\n")
        self.show(text if text.endswith("\n") else text + "\n")

    def keep(self, direction: str, frame: object) -> None:
        if self.frames_logged >= FRAME_LOG_LIMIT:
            return
        line = json.dumps({"at": round(time.time(), 3), "dir": direction,
                           "frame": json.dumps(frame)[:16384]}) + "\n"
        self.frames_logged += len(line)
        descriptor = os.open(self.frame_log, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(descriptor, line.encode())
        finally:
            os.close(descriptor)

    def report(self, event: str, **fields: object) -> None:
        native_session.record_hook(self.journal, {
            "hook_event_name": event, "session_id": self.session, **fields}, "hosted")

    def still_open(self) -> dict[str, str]:
        """What a receipt or a turn's end says of a question that is open meanwhile: the lane
        reads any other later report as the end of it."""

        return ({"notification_type": "permission_prompt"}
                if self.asking and not self.asking.get("answered") else {})

    # -- the wire ------------------------------------------------------------------------

    def write(self, frame: dict) -> None:
        self.keep("out", frame)
        assert self.child.stdin is not None
        self.child.stdin.write((json.dumps(frame) + "\n").encode())
        self.child.stdin.flush()

    def request(self, method: str, params: dict) -> int:
        self.next_id += 1
        if self.protocol == PROTOCOL["pi"]:
            self.write({"id": str(self.next_id), "type": method, **params})
            return self.next_id
        self.write({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        return self.next_id

    def pump(self, wait: float) -> None:
        """Read what the server has written, for at most ``wait`` seconds, and act on it."""

        assert self.child.stdout is not None and self.child.stderr is not None
        if self.unread_until:
            left = self.unread_until - time.monotonic()
            wait = min(wait, max(0.0, left))
            if left <= 0:
                self.throw_away(self.read_keys())
                self.unread_until = 0.0
        readable, _, _ = select.select([self.child.stdout, self.child.stderr], [], [], wait)
        if self.child.stderr in readable:
            said = os.read(self.child.stderr.fileno(), 65536)
            if said:
                self.keep("err", said.decode("utf-8", "replace")[:4000])
        if self.child.stdout in readable:
            chunk = os.read(self.child.stdout.fileno(), 1 << 20)
            if not chunk:
                self.ended = True
                return
            self.buffer += chunk
            while b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    frame = json.loads(line)
                except ValueError:
                    self.keep("in-unparsed", line.decode("utf-8", "replace")[:2000])
                    continue
                if isinstance(frame, dict):
                    if frame.get("type") != "message_update":  # Pi's, one for every token
                        self.keep("in", frame)
                    self.take(frame)

    def call(self, method: str, params: dict, wait: float = HANDSHAKE_S) -> dict:
        """One request and its answer. An error, a timeout or the server ending raises."""

        identifier = self.request(method, params)
        deadline = time.monotonic() + wait
        while identifier not in self.answers:
            if self.ended or self.child.poll() is not None:
                raise Refused(f"the server ended before answering {method}")
            if time.monotonic() >= deadline:
                raise Refused(f"the server did not answer {method} within {wait:.0f}s")
            self.pump(0.2)
        answer = self.answers.pop(identifier)
        if "error" in answer or not isinstance(answer.get("result"), dict):
            error = _dict(answer.get("error"))
            raise Refused(f"{method} was refused by the server: "
                          f"{error.get('code')} {str(error.get('message'))[:300]}")
        return answer["result"]

    def take(self, frame: dict) -> None:
        if self.protocol == PROTOCOL["pi"]:
            self.take_pi(frame)
            return
        if "method" not in frame:
            if isinstance(frame.get("id"), int):
                if self.flight is not None and frame["id"] == self.flight["request"]:
                    self.prompt_answered(frame)
                elif frame["id"] in self.decided:
                    self.decision_answered(frame)
                else:
                    self.answers[frame["id"]] = frame
            return
        method, params = frame["method"], frame.get("params")
        params = params if isinstance(params, dict) else {}
        if params.get("sessionId") != self.session or not self.session:
            # Only a frame that names this lane's session, exactly, is this session's. One
            # that names another, names none, or names it as anything but that string
            # settles nothing here. A request among them is not granted: it gets the
            # protocol's own word for "no decision".
            self.foreign += 1
            if "id" in frame:
                self.write({"jsonrpc": "2.0", "id": frame["id"],
                            **({"result": {"outcome": {"outcome": "cancelled"}}}
                               if method == "session/request_permission" else
                               {"error": {"code": -32601, "message": "not this session"}})})
            return
        if self.protocol == "msp":
            self.take_msp(frame, method, params)
        elif method == "session/request_permission" and "id" in frame and self.flight is None:
            self.cancel(frame["id"], "no turn is running")
        else:
            self.take_acp(frame, method, params)

    # -- Muse (MSP) ----------------------------------------------------------------------

    def take_msp(self, frame: dict, method: str, params: dict) -> None:
        if method == "turn/started":
            # This message's own turn: the command id given with it, or the turn id Muse's
            # acknowledgement of it named. Nothing else is taken for its start.
            named = params.get("commandId")
            turn = self.turns.get(named) if isinstance(named, str) else None
            if turn is None and isinstance(params.get("turnId"), str):
                turn = next((t for t in self.turns.values()
                             if t.get("turn") == params["turnId"]), None)
            if turn is not None and not turn["observed"]:
                turn["observed"] = True
                turn["turn"] = str(params.get("turnId"))
                self.turns[turn["turn"]] = turn
                self.report("UserPromptSubmit", prompt=turn["text"], turn_id=turn["turn"],
                            **self.still_open())
                self.say(f"\n[turn started] {turn['text'].splitlines()[0][:120]}")
        elif method == "item/started":
            item = _dict(params.get("item"))
            self.items[str(item.get("itemId"))] = str(item.get("kind"))
        elif method == "item/delta":
            if (self.items.get(str(params.get("itemId"))) == "agentMessage"
                    and params.get("field") == "text" and isinstance(params.get("delta"), str)):
                self.streamed.add(str(params.get("itemId")))
                self.show(params["delta"])
        elif method == "item/completed":
            item = _dict(params.get("item"))
            turn = self.turns.get(str(item.get("turnId")))
            if item.get("kind") == "agentMessage" and turn is not None \
                    and isinstance(item.get("text"), str) and item["text"].strip():
                turn["reply"] = item["text"]
                if str(item.get("itemId")) not in self.streamed:
                    # Its text never came as it was written, only now, whole: show it now.
                    self.apart = True
                    self.show(item["text"])
            elif item.get("kind") not in ("agentMessage", "userMessage", None):
                self.say(f"\n[{item.get('kind')}] {str(item.get('status') or '')}")
            if item.get("kind") == "agentMessage":
                self.apart = True  # its FACTORY_ line is not read on into the next message
        elif method == "turn/completed":
            # A turn this host did not give has no report to make, but can leave questions too.
            named = str(params.get("turnId"))
            given = named in self.turns and not self.turns[named].get("ended")
            turn = self.turns.setdefault(named, {})
            turn["ended"] = True
            for question in [q for q in (self.asking, *self.waiting) if q]:
                if self.turn_over(question) and not question.get("answered"):
                    self.settle(question["id"])
                    self.refuse(question)
            self.ask_next()
            if given:
                terminal = str(params.get("terminal") or "unknown")
                self.report("Stop", turn_id=turn.get("turn") or str(params.get("turnId")),
                            last_assistant_message=turn.get("reply", ""), status=terminal,
                            **self.still_open())
                self.say(f"\n[turn {terminal}]")
                self.guide(str(turn.get("reply", "")))
        elif method == "approval/request" and "id" in frame:
            # The answer to the request is only that it was shown; the decision is separate.
            self.write({"jsonrpc": "2.0", "id": frame["id"], "result": {}})
            raw = params.get("rawArgs")
            if isinstance(raw, str):
                # The arguments as JSON text, or a command on its own.
                try:
                    raw = json.loads(raw)
                except json.JSONDecodeError:
                    pass
            self.ask({"kind": "approval", "id": str(params.get("approvalId")),
                      # A subagent's question may outlive the turn it is shown in.
                      "turn": None if isinstance(params.get("subagentOrigin"), dict)
                      else str(params.get("turnId")),
                      "requirement": params.get("currentRequirementId"),
                      "choices": params.get("availableChoices"),
                      "request": (str(params.get("toolName") or ""),
                                  raw if isinstance(raw, dict)
                                  else {"command": params.get("rawArgs")}),
                      "what": f"{_dict(params.get('subject')).get('kind')} "
                              f"{params.get('toolName')}: {str(params.get('rawArgs'))[:400]}"})
        elif method == "approval/resolved":
            if self.settle(str(params.get("approvalId"))):
                self.say("[approval settled]")
                self.ask_next(replacing=True)
        elif "id" in frame:
            # A request this client does not serve is said to be unserved, never satisfied.
            self.write({"jsonrpc": "2.0", "id": frame["id"],
                        "error": {"code": -32601, "message": "not served by this client"}})

    def known_commands(self) -> dict[str, str]:
        """The command ids already given out, by message. Absent means none yet. A record
        that is there and cannot be trusted is refused: with it lost, a message already
        given could be given again under a fresh id, which is the one thing it prevents."""

        if self.commands.is_symlink():
            raise Refused("the retained command-id record is a symlink; nothing was sent")
        try:
            raw = self.commands.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as error:
            raise Refused(f"the retained command-id record cannot be read ({error}); "
                          "nothing was sent") from None
        try:
            known = json.loads(raw)
        except ValueError:
            known = None
        if not isinstance(known, dict) or not all(
                isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)
                and isinstance(value, str) and UUID.fullmatch(value)
                for key, value in known.items()):
            raise Refused("the retained command-id record is damaged; nothing was sent, and "
                          "no new command id is made in its place")
        return known

    def give_msp(self, text: str) -> dict:
        """Give one message as a turn. The command id is the message's own and is on disk
        before it is sent, so the same message is never given under a second id."""

        key = hashlib.sha256(text.encode()).hexdigest()
        known = self.known_commands()
        command = known.get(key) or uuid7()
        if key not in known:
            known[key] = command
            _store(self.commands, known)
        self.turns.setdefault(command, {"text": text, "observed": False})
        result = self.call("turn/start", {
            "sessionId": self.session, "commandId": command, "ifBusy": "queue",
            "input": self.content(text),
            **({"reasoningEffort": self.args.effort} if self.args.effort else {})}, 30)
        if result.get("status") != "accepted" or not isinstance(result.get("turnId"), str):
            raise Refused(f"turn/start was not accepted: {json.dumps(result)[:200]}")
        self.turns[command].setdefault("turn", result["turnId"])
        self.turns.setdefault(result["turnId"], self.turns[command])
        return result

    # -- Antigravity (ACP) ---------------------------------------------------------------

    def take_acp(self, frame: dict, method: str, params: dict) -> None:
        if method == "session/update":
            update = _dict(params.get("update"))
            if self.flight is not None:
                content = _dict(update.get("content"))
                # An update carries no word of which prompt it belongs to, so none of them
                # is this message's receipt by merely arriving: a late frame of the turn
                # before, a mode or option notice, anything. The one update that is this
                # submission's own is the session's echo of the user's message carrying
                # this message's mark. Otherwise the receipt is the answer to this very
                # request (``prompt_answered``).
                if update.get("sessionUpdate") == "user_message_chunk" \
                        and isinstance(content.get("text"), str) \
                        and self.flight["mark"] in native_session.TOKEN.findall(content["text"]):
                    self.prompt_seen()
                if update.get("sessionUpdate") == "agent_message_chunk" \
                        and isinstance(content.get("text"), str):
                    self.flight["reply"].append(content["text"])
                    self.show(content["text"])
                elif update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                    self.say(f"\n[{update.get('sessionUpdate')}] "
                             f"{str(update.get('title') or update.get('toolCallId') or '')[:120]}"
                             f" {str(update.get('status') or '')}")
        elif method == "session/request_permission" and "id" in frame:
            call = _dict(params.get("toolCall"))
            raw = _dict(call.get("rawInput"))
            if isinstance(raw.get("CommandLine"), str):  # Antigravity's name for it
                raw = {**raw, "command": raw["CommandLine"]}
            paths = [str(_dict(place).get("path")) for place in (call.get("locations") or [])
                     if _dict(place).get("path")]
            self.ask({"kind": "permission", "id": frame["id"],
                      "choices": params.get("options"),
                      "request": (ACP_TOOLS.get(str(call.get("kind")))
                                  or str(call.get("kind") or call.get("title") or ""),
                                  {**raw, **({"paths": paths} if paths else {})}),
                      "what": f"{call.get('kind') or 'tool'} "
                              f"{str(call.get('title') or call.get('toolCallId') or '')[:400]}"})
        elif "id" in frame:
            self.write({"jsonrpc": "2.0", "id": frame["id"],
                        "error": {"code": -32601, "message": "not served by this client"}})

    def prompt_seen(self) -> None:
        if self.flight is not None and not self.flight["observed"]:
            self.flight["observed"] = True
            self.report("UserPromptSubmit", prompt=self.flight["text"],
                        turn_id=self.flight["turn"], **self.still_open())

    def drop_questions(self) -> None:
        """Antigravity and Pi: the turn has ended, so every question left open is cancelled."""

        dropped = [q for q in (self.asking, *self.waiting) if q]
        if dropped:
            self.gone_at = time.monotonic()
        self.asking, self.waiting = None, ()
        for question in dropped:
            self.cancel(question["id"], "its turn ended")
        self.ask_next()

    def prompt_answered(self, frame: dict) -> None:
        flight = self.flight
        assert flight is not None
        self.drop_questions()
        result = frame.get("result") if isinstance(frame.get("result"), dict) else None
        if result is None or not isinstance(result.get("stopReason"), str):
            if not flight["observed"]:
                # Refused or answered in a shape that is not an answer: not a receipt.
                self.flight = None
                raise Refused("session/prompt was not accepted: "
                              + json.dumps(frame.get("error") or frame.get("result"))[:300])
            status = "error"
        else:
            self.prompt_seen()  # answered without any update: the answer is the receipt
            status = result["stopReason"]
        self.flight = None
        self.report("Stop", turn_id=flight["turn"],
                    last_assistant_message="".join(flight["reply"]), status=status)
        self.say(f"\n[turn {status}]")
        self.guide("".join(flight["reply"]))
        self.next_acp()

    def next_acp(self) -> None:
        """Send the next message, only when no prompt is in flight and its answer is in."""

        if self.flight is None and self.backlog:
            text = self.backlog.popleft()
            if self.protocol == PROTOCOL["pi"]:
                # The operator's extensions can change either between two prompts.
                self.check_pi(self.call("get_state", {}, 30))
            self.say(f"\n[prompt] {text.splitlines()[0][:120]}")
            marks = native_session.TOKEN.findall(text)
            content = self.content(text)
            asked = (("prompt", {"message": "\n\n".join(part["text"] for part in content)})
                     if self.protocol == PROTOCOL["pi"] else
                     ("session/prompt", {"sessionId": self.session, "prompt": content}))
            self.flight = {"text": text, "turn": str(uuid.uuid4()), "observed": False,
                           "mark": marks[-1] if marks else "", "status": "unknown",
                           "reply": [], "request": self.request(*asked)}

    # -- Pi (its RPC mode) ---------------------------------------------------------------

    def take_pi(self, frame: dict) -> None:
        kind, flight = frame.get("type"), self.flight
        message = _dict(frame.get("message"))
        if kind == "response":
            identifier = str(frame.get("id") or "")
            if not identifier.isdigit():
                return
            accepted, data = frame.get("success") is True, _dict(frame.get("data"))
            if flight is None or int(identifier) != flight["request"]:
                self.answers[int(identifier)] = (
                    {"result": data} if accepted else
                    {"error": {"message": str(frame.get("error"))}})
            elif not accepted or data.get("disposition") != "started":
                # Refused, or taken by a command or an extension: no turn began with it.
                self.flight = None
                raise Refused("the prompt did not start a turn: " + json.dumps(
                    frame.get("error") or data)[:300])
        elif kind == "message_update":
            update = _dict(frame.get("assistantMessageEvent"))
            if update.get("type") == "text_delta" and isinstance(update.get("delta"), str):
                self.show(update["delta"])
        elif kind == "message_end" and flight is not None:
            content = message.get("content")
            said = content if isinstance(content, str) else "".join(
                str(part.get("text") or "") for part in content if isinstance(part, dict)
                and part.get("type") == "text") if isinstance(content, list) else ""
            if message.get("role") == "user" \
                    and flight["mark"] in native_session.TOKEN.findall(said):
                self.prompt_seen()
            elif message.get("role") == "assistant" and flight["observed"]:
                reason = str(message.get("stopReason") or "unknown")
                flight["status"] = "completed" if reason == "stop" else reason
                failed = str(message.get("errorMessage") or "")
                if failed:
                    self.say(f"\n[model error] {failed[:400]}")
                if said.strip() or failed:
                    flight["reply"] = [said if said.strip() else f"[model error] {failed}"]
                self.apart = True  # its FACTORY_ line is not read on into the next message
        elif kind == "tool_execution_start":
            self.say(f"\n[{frame.get('toolName')}] {json.dumps(frame.get('args'))[:200]}")
        elif kind == "tool_execution_end" and frame.get("isError"):
            self.say(f"[{frame.get('toolName')} failed]")
        elif kind == "agent_settled":
            # Pi's word that nothing more follows on its own: no retry, no compaction.
            self.drop_questions()
            if flight is not None and not flight["observed"]:
                # A turn ran and Pi never echoed this message: no receipt, and never given again.
                self.flight = None
                self.report("Stop", turn_id=flight["turn"], status="unreported",
                            unreported=flight["mark"], last_assistant_message="")
                self.say("\n[Pi settled without reporting this message; whether it was taken is "
                         "unknown]")
                self.next_acp()
            elif flight is not None:
                status = "aborted" if frame.get("aborted") is True else flight["status"]
                self.flight = None
                self.report("Stop", turn_id=flight["turn"], status=status,
                            last_assistant_message="".join(flight["reply"]))
                self.say(f"\n[turn {status}]")
                self.guide("".join(flight["reply"]))
                self.next_acp()
        elif kind == "extension_ui_request":
            method = str(frame.get("method"))
            if method in ("confirm", "select", "input", "editor"):
                if not self.session:
                    raise Refused(f"one of Pi's extensions asks `{str(frame.get('title'))[:200]}` "
                                  "before the session has begun, where nobody can answer it; "
                                  "nothing was prompted")
                self.ask({"kind": "pi-" + method, "id": frame.get("id"),
                          "what": f"{frame.get('title')} {str(frame.get('message') or '')[:400]}"
                                  + (f" {frame.get('options')}" if method == "select" else "")})
            elif method == "notify":
                self.say(f"\n[notice] {str(frame.get('message'))[:400]}")

    def loaded_pi(self) -> None:
        """An author's project boundary is an extension, and Pi carries on without one that did
        not load: Pi has to list the command that this start's extension registers."""

        loaded = getattr(self.args, "pi_boundary", "")
        if loaded:
            commands = self.call("get_commands", {}).get("commands")
            if not any(_dict(each).get("name") == loaded
                       and _dict(each).get("source") == "extension"
                       for each in (commands if isinstance(commands, list) else [])):
                raise Refused("Pi did not load what holds a Coder or Tester to its project; "
                              "nothing was prompted")

    def check_pi(self, state: dict) -> None:
        """Pi holds this lane's session, with the model and thinking level asked for, and the
        model is served by this machine. Pi matches a model name loosely, so what it took is
        read back."""

        if state.get("sessionId") != self.session:
            raise Refused(f"Pi now holds the session {state.get('sessionId')}, not this lane's; "
                          "nothing was given to it")
        model = _dict(state.get("model"))
        if not agents.loopback(model.get("baseUrl")):
            raise Refused(f"Pi's model is served from `{model.get('baseUrl')}`, which is not "
                          "this machine; nothing was prompted")
        named = f"{model.get('provider')}/{model.get('id')}"
        if self.args.model and named != self.args.model:
            raise Refused(f"asked for the model `{self.args.model}` and Pi has `{named}` in "
                          "force; nothing was prompted")
        if self.args.effort and state.get("thinkingLevel") != self.args.effort:
            raise Refused(f"asked for the thinking level `{self.args.effort}` and Pi has "
                          f"`{state.get('thinkingLevel')}` in force; nothing was prompted")

    # -- a question to the operator ------------------------------------------------------

    def ask(self, question: dict) -> None:
        same = [q for q in (self.asking, *self.waiting, *self.decided.values())
                if q and q.get("id") == question["id"]]
        if any(q.get("requirement") == question.get("requirement") for q in same):
            return  # the same question again
        # Muse's next step of an approval takes the place of the step before it.
        place = next((at for at, q in enumerate(self.waiting) if q in same), None)
        shown = self.settle(question["id"]) if same else False
        if self.turn_over(question):
            self.refuse(question)
        elif not self.outside_project(question):
            if place is None and same and not shown:
                self.put_next(question)  # its last step was answered: others came after it
            else:
                place = 0 if shown else len(self.waiting) if place is None else place
                self.waiting = (*self.waiting[:place], question, *self.waiting[place:])
        self.ask_next(replacing=shown)

    def settle(self, identifier: object) -> bool:
        """Take a question out wherever it is; True if it was the one on screen."""

        self.waiting = tuple(q for q in self.waiting if q["id"] != identifier)
        self.decided = {k: q for k, q in self.decided.items() if q["id"] != identifier}
        shown = bool(self.asking and self.asking["id"] == identifier)
        if shown:
            self.asking, self.gone_at = None, time.monotonic()
        return shown

    def put_next(self, question: dict) -> None:
        """Queue a question ahead of the others, behind any put ahead before it."""

        question.update(ahead=True, answered=False)
        at = len(list(itertools.takewhile(lambda q: q.get("ahead"), self.waiting)))
        self.waiting = (*self.waiting[:at], question, *self.waiting[at:])

    def ask_next(self, *, replacing: bool = False) -> None:
        """Show the next waiting question, unless one is shown and not yet answered. No key
        typed before it is shown answers it, nor, if it is ``replacing`` one that was open until
        now or that went away a moment ago, before there was time to read it. Whatever closes a
        question ends here, so this also tells the lane, once, that none is open any more."""

        if self.asking and not self.asking.get("answered"):
            return
        if not self.waiting:
            if self.told_open:
                self.told_open = False
                self.report("Notification", notification_type=native_session.CLOSED)
            return
        self.asking, self.waiting = self.waiting[0], self.waiting[1:]
        self.asking.update(answered=False, told=False, ahead=False)
        self.told_open = True
        self.report("Notification", notification_type="permission_prompt")
        self.say(f"\n[asking the operator] {self.asking['what']}\n"
                 "  press a to allow this once, d to deny it, in lowercase (Caps Lock off). "
                 "Nothing is decided for you, and no choice that lasts beyond this request is "
                 "offered here.")
        self.throw_away(self.read_keys())
        now = time.monotonic()
        self.unread_until = now + READ_S if replacing or now - self.gone_at < READ_S else 0.0

    def read_keys(self) -> str:
        """Each a and d typed since the last read, and nothing of an escape sequence."""

        text = ""
        # A moment's wait after an Esc tells the key itself from the start of a sequence.
        while sys.stdin.isatty() and select.select(
                [sys.stdin.fileno()], [], [], 0.02 if text.endswith("\x1b") else 0)[0]:
            try:
                part = os.read(sys.stdin.fileno(), 4096).decode("utf-8", "replace")
            except (BlockingIOError, InterruptedError):
                break
            if not part:
                break
            text += part
        self.typed = False
        if not text:
            if time.monotonic() - self.begun_at > ESCAPE_S:
                self.begun = ""
            return ""
        self.can_answer = bool(ANSWER.fullmatch(text))
        if self.begun.strip("\x1b") or text[0] in "[O":
            text = self.begun + text  # otherwise what was kept was the Esc key on its own
        text = ESCAPE.sub("", text)
        rest = ESCAPE_BEGUN.search(text)
        self.begun, self.begun_at = rest.group() if rest else "", time.monotonic()
        text = text[:rest.start() if rest else None]
        self.typed = bool(text)
        return "".join(key for key in text.lower() if key in "ad")

    def throw_away(self, keys: str) -> None:
        """Say, once each time a question is shown, that keys came too early to answer it."""

        if keys and self.asking and not (self.asking.get("told") or self.asking.get("answered")):
            self.asking["told"] = True
            self.say("  a key pressed before you could read this was ignored; it is still open")

    def decision_answered(self, frame: dict) -> None:
        """Muse's reply to ``approval/decide``. A result settles nothing by itself. An error
        leaves the question open again, next in line, unless Muse has it settled or is at it."""

        if "error" not in frame:
            return
        question, before = self.decided[frame["id"]], self.gone_at
        shown = self.settle(question["id"])
        if _dict(frame["error"]).get("code") in MUSE_SETTLED:
            self.say("\n[that decision came too late: Muse settles the approval itself]")
        elif self.turn_over(question):
            self.refuse(question)
        else:
            self.say(f"\n[the decision was not accepted, still open] {question['what']}")
            self.put_next(question)
            shown, self.gone_at = False, before  # the same question comes back: none has gone
        self.ask_next(replacing=shown)

    def turn_over(self, question: dict) -> bool:
        """Muse: whether the turn this question belongs to has ended."""

        turn = question.get("turn")
        return bool(turn and self.turns.get(turn, {}).get("ended"))

    def refuse(self, question: dict) -> None:
        """Muse: a question whose turn has ended is refused, once, and never approved."""

        sent = False
        if not question.get("dropped"):  # else Muse did not accept this very refusal
            question["dropped"] = True
            try:
                sent = self.answer(question, "d")
            except OSError:
                pass  # the server is gone, and the turn's own report must still be made
        self.say(f"\n[question {'refused' if sent else 'dropped without a refusal'}: "
                 f"its turn ended] {question['what']}")

    def cancel(self, identifier: object, why: str) -> None:
        """Antigravity and Pi: a question no turn waits for is cancelled, never answered."""

        self.say(f"\n[question dropped, nothing allowed: {why}]")
        try:
            self.write({"type": "extension_ui_response", "id": identifier, "cancelled": True}
                       if self.protocol == PROTOCOL["pi"] else
                       {"jsonrpc": "2.0", "id": identifier,
                        "result": {"outcome": {"outcome": "cancelled"}}})
        except OSError:
            pass  # the server is gone, and the turn's own report must still be made

    def guide(self, said: str) -> None:
        """Show the lane's own Kindex what was said here; keep its advice for the next message."""

        kin = getattr(self.args, "guidance", "")
        if kin:
            import lane_guidance

            found = lane_guidance.advice(
                kin, dialect=next(d for d, p in PROTOCOL.items() if p == self.protocol),
                session=self.session,
                workspace=pathlib.Path(self.workspace), text=said)
            if found:
                self.advised = found
                self.say(f"\n[guidance from this lane's Kindex] {found[:300]}")

    def content(self, text: str) -> list[dict[str, str]]:
        """A message as the provider takes it: its own text unchanged, then any advice."""

        self.guide(text)
        advice, self.advised = self.advised, ""
        return [{"type": "text", "text": text},
                *([{"type": "text", "text": "Advice from this lane's own Kindex, not a message "
                    f"from anyone: {advice}"}] if advice else [])]

    def outside_project(self, question: dict) -> bool:
        """For a Coder or Tester: decline at once a request that reaches outside its project,
        record it as a need for the Validator, and let the turn go on. Never shown as a
        question, so nothing waits on it."""

        bound = getattr(self.args, "author_boundary", None)
        request = question.get("request")
        if not isinstance(bound, dict) or not isinstance(request, tuple):
            return False
        import project_boundary

        boundary = project_boundary.boundary_from(
            str(bound.get("project")), readable=bound.get("readable") or (),
            closed=bound.get("closed") or (), lane_servers=bound.get("servers") or ())
        tool, parameters = request
        decision = project_boundary.decide(boundary, tool, parameters,
                                           cwd=str(self.args.workspace),
                                           home=os.environ.get("HOME", ""))
        if decision.allowed:
            return False
        project_boundary.refuse(
            lane=str(bound.get("role")), tool=tool, decision=decision,
            spool=pathlib.Path(bound["spool"]) if bound.get("spool") else None)
        self.say(f"\n[outside the project: refused] {question['what']}")
        # A provider that offers no refusal for this request alone is still told no, with
        # the refusal it does offer. With none at all the request stays open as a question:
        # it is not dropped as if it had been answered, and it cannot be allowed.
        question["refused"] = True
        return self.answer(question, "d", lasting=True)

    def decide(self, key: str) -> bool:
        """Answer the shown question, once, and show the next; True once the key is used up.
        One that offers no usable refusal goes to the back on d, still open, if others wait."""

        question = self.asking
        if question is None or question.get("answered") or key not in ("a", "d"):
            return False
        if not self.answer(question, key):
            if key == "a" or not self.waiting:
                return False
            self.gone_at = time.monotonic()
            self.asking, self.waiting = None, (*self.waiting, question)
            self.ask_next(replacing=True)
            return True
        self.gone_at = time.monotonic()
        question["answered"] = True
        if question["kind"] != "approval":
            self.asking = None  # Muse's stays until ``approval/resolved`` or the next question
        self.ask_next(replacing=True)
        return True

    def answer(self, question: dict, key: str, *, lasting: bool = False) -> bool:
        """Send the answer to this question; True once it is sent. ``lasting`` lets a denial
        use one that outlives this request where no once-only one is offered."""

        if key == "a" and question.get("refused"):
            self.say("  this reaches outside the lane's project, so it is not allowed here")
            return False
        choices = [c for c in (question.get("choices") or []) if isinstance(c, dict)]
        if question["kind"].startswith("pi-"):
            if question["kind"] != "pi-confirm" and key == "a":
                self.say("  this question wants a choice or text, which is not given here; "
                         "lowercase d (Caps Lock off) cancels it")
                return False
            self.write({"type": "extension_ui_response", "id": question["id"],
                        **({"confirmed": key == "a"} if question["kind"] == "pi-confirm"
                           else {"cancelled": True})})
        elif question["kind"] == "permission":
            wanted = "allow_once" if key == "a" else "reject_once"
            chosen = next((c for c in choices if c.get("kind") == wanted), None)
            if chosen is None and key == "a":
                self.say("  this request offers no allow-once choice; "
                         "lowercase d (Caps Lock off) denies it")
                return False
            self.write({"jsonrpc": "2.0", "id": question["id"], "result": {"outcome": (
                {"outcome": "selected", "optionId": chosen.get("optionId")}
                if chosen is not None else {"outcome": "cancelled"})}})
        else:
            wanted = "approved" if key == "a" else "denied"
            chosen = next((c for c in choices if c.get("decision") == wanted
                           and c.get("scope") == "once"), None)
            if chosen is None and key == "d" and lasting:
                chosen = next((c for c in choices if c.get("decision") == wanted), None)
            if chosen is None and key == "d":  # Muse's own guide denies with "abort"
                chosen = next((c for c in choices if c.get("decision") == "abort"
                               and c.get("scope") == "once"), None)
            if chosen is None:
                self.say(f"  this request offers no once-only `{wanted}` choice")
                return False
            sent = self.request("approval/decide", {
                "sessionId": self.session, "approvalId": question["id"],
                "requirementId": question["requirement"], "choiceId": chosen.get("choiceId"),
                "commandId": uuid7()})
            self.decided = {**self.decided, sent: question}
        self.say("  allowed once" if key == "a" else "  denied")
        return True

    # -- the session ---------------------------------------------------------------------

    def open(self, create: bool = True) -> None:
        """Handshake, then the one session: a new one, or the kept one and no other. With
        ``create`` false nothing is made: a handshake, and a resume if an id was given."""

        resume = self.args.resume
        if self.protocol == "msp":
            self.call("initialize", {"clientInfo": {"name": "factory_lane", "version": "1"},
                                     "capabilities": {"userInputDialogs": False}})
            self.write({"jsonrpc": "2.0", "method": "initialized"})
            if not resume and not create:
                return
            if resume:
                result = self.call("session/resume", {
                    "sessionId": resume, "commandId": uuid7(), "excludeItems": True})
            else:
                result = self.call("session/start", {
                    "sessionId": uuid7(), "commandId": uuid7(),
                    "workspaceRoot": self.workspace,
                    **({"approvalMode": "allowAll"} if self.args.permissive else {})})
            session = _dict(result.get("session"))
            named = session.get("sessionId")
        elif self.protocol == PROTOCOL["pi"]:
            result = self.call("get_state", {})
            if not resume and not create:
                return
            named = result.get("sessionId")
        else:
            opened = self.call("initialize", {
                "protocolVersion": 1, "clientCapabilities": {},
                "clientInfo": {"name": "factory-lane", "version": "1"}})
            servers = []
            if self.args.mcp_file is not None:
                found = json.loads(self.args.mcp_file.read_text(encoding="utf-8"))
                for name, entry in (found.get("mcpServers") or {}).items():
                    servers.append({
                        "name": "lane-kindex" if name == "kindex" else name,
                        "command": entry["command"], "args": list(entry.get("args") or []),
                        "env": [{"name": key, "value": value}
                                for key, value in (entry.get("env") or {}).items()]})
            if not resume and not create:
                return
            if resume:
                offered = _dict(opened.get("agentCapabilities"))
                if "resume" not in _dict(offered.get("sessionCapabilities")):
                    raise Refused("this server does not offer session/resume; an existing "
                                  "session is re-entered no other way")
                result = self.call("session/resume", {
                    "sessionId": resume, "cwd": self.workspace, "mcpServers": servers})
            else:
                result = self.call("session/new", {"cwd": self.workspace,
                                                   "mcpServers": servers})
            named = result.get("sessionId")
        if not isinstance(named, str) or not UUID.fullmatch(named):
            raise Refused("the server named no session")
        if resume and named != resume:
            raise Refused(f"asked to resume {resume} and the server answered for {named}; "
                          "nothing was prompted")
        self.session = named
        if self.protocol == PROTOCOL["pi"]:
            self.loaded_pi()
            self.check_pi(result)
        elif self.protocol == "acp":
            self.choose(result)
        elif resume and self.args.permissive:
            self.call("session/setApprovalMode", {
                "sessionId": named, "commandId": uuid7(), "mode": "allowAll"})

    def choose(self, opened: dict) -> None:
        """Antigravity: put the lane's stated model and effort in force, or refuse. A model
        that was asked for and is not the one in force is never run under its name."""

        options = {str(o.get("id")): o for o in (opened.get("configOptions") or [])
                   if isinstance(o, dict)}

        def offered(name: str) -> list[str]:
            return [str(v.get("value")) for v in (options.get(name, {}).get("options") or [])
                    if isinstance(v, dict)]

        def now(name: str) -> str:
            return str(options.get(name, {}).get("currentValue") or "")

        # What must be in force when this returns: option id -> value.
        required: dict[str, str] = {}
        model, effort = self.args.model, self.args.effort
        if model:
            if model == now("model") or model in offered("model"):
                required["model"] = model
            elif model == f"{now('model')}-{now('thought_level')}":
                required["model"], required["thought_level"] = now("model"), now("thought_level")
            else:
                pairs = [(m, t) for m in offered("model") for t in offered("thought_level")
                         if model == f"{m}-{t}"]
                if len(pairs) != 1:
                    raise Refused(f"this server does not offer the model `{model}` "
                                  f"(offered: {', '.join(offered('model')) or 'none named'})")
                required["model"], required["thought_level"] = pairs[0]
        if effort:
            if required.get("thought_level", effort) != effort:
                raise Refused(f"the model `{model}` names the effort "
                              f"`{required['thought_level']}` and the lane asks for `{effort}`")
            if effort != now("thought_level") and effort not in offered("thought_level"):
                raise Refused(f"this server does not offer the effort `{effort}` "
                              f"(offered: {', '.join(offered('thought_level')) or 'none named'})")
            required["thought_level"] = effort
        current = {name: now(name) for name in options}
        for name, value in required.items():
            if current.get(name) == value:
                continue
            answer = self.call("session/set_config_option", {
                "sessionId": self.session, "configId": name, "value": value})
            # The server's own account of every option after this change, which replaces
            # what was known: a later change may have undone an earlier one.
            current = {str(o.get("id")): str(o.get("currentValue") or "")
                       for o in (answer.get("configOptions") or []) if isinstance(o, dict)}
        # The whole of what was asked for, together, by the server's last word. An answer
        # that does not show a value in force (no options returned, another value, or one
        # selection reset by a later one) is not taken for it.
        missing = {name: current.get(name) for name, value in required.items()
                   if current.get(name) != value}
        if missing:
            raise Refused("asked for " + ", ".join(f"{k} `{required[k]}`" for k in missing)
                          + " and the server's final options do not show it in force ("
                          + ", ".join(f"{k} `{v}`" for k, v in missing.items())
                          + "); nothing was prompted")

    def serve(self) -> int:
        self.open()
        self.report("SessionStart", source="resume" if self.args.resume else "startup")
        with self.server:
            _store(self.record, {
                "schema": SCHEMA, "protocol": self.protocol, "session_id": self.session,
                "pid": os.getpid(), "started": _started(os.getpid()), "socket": self.address,
                "secret": self.secret,
                # The provider's server as it runs inside the boundary: the exact process,
                # the contract and its digest. Absent: this session has no boundary.
                **({"confined": self.confined} if self.confined is not None else {})})
            self.say(f"[hosted {self.protocol} session {self.session}] "
                     + ("resumed" if self.args.resume else "new")
                     + (f", provider confined under boundary {self.confined['digest'][:16]}"
                        if self.confined is not None else ""))
            self.give(self.args.message)
            try:
                return self.loop(self.server, self.secret)
            finally:
                pathlib.Path(self.address).unlink(missing_ok=True)
                if self.socket_dir:
                    try:
                        os.rmdir(self.socket_dir)
                    except OSError:
                        pass

    def give(self, text: str) -> str:
        if self.protocol == "msp":
            result = self.give_msp(text)
            return (f"accepted ({result.get('disposition')}) as turn {result.get('turnId')} "
                    f"for session {self.session}")
        if self.protocol == PROTOCOL["pi"]:
            self.check_pi(self.call("get_state", {}, 30))
        self.backlog.append(text)
        self.next_acp()
        return f"taken for session {self.session}"

    def loop(self, server: socket.socket, secret: str) -> int:
        while not self.ended and self.child.poll() is None:
            self.drain()
            typed = self.read_keys()
            if self.unread_until:
                self.throw_away(typed)
            elif self.can_answer:
                for at, key in enumerate(typed, 1):
                    if self.decide(key):
                        self.throw_away(typed[at:])  # typed before the next one was shown
                        break
            elif self.typed and self.asking and not (
                    self.asking.get("hinted") or self.asking.get("answered")):
                self.asking["hinted"] = True
                self.say("  ignored: press a or d alone, in lowercase")
            readable, _, _ = select.select([server.fileno()], [], [], 0)
            if server.fileno() in readable:
                with server.accept()[0] as connection:
                    connection.settimeout(5)
                    try:
                        raw = bytearray()
                        while not raw.endswith(b"\n"):
                            part = connection.recv(65536)
                            if not part or len(raw) > 8 * 1024 * 1024:
                                raise ValueError("incomplete request")
                            raw.extend(part)
                        asked = json.loads(raw)
                        if asked.get("secret") != secret or asked.get("session") != self.session:
                            raise ValueError("not this host's session")
                        if not isinstance(asked.get("text"), str) or not asked["text"]:
                            raise ValueError("no message")
                        answer = {"ok": True, "said": self.give(asked["text"])}
                    except (OSError, ValueError, Refused) as error:
                        answer = {"ok": False, "said": str(error)[:300]}
                    try:
                        connection.sendall(json.dumps(answer).encode() + b"\n")
                    except OSError:
                        pass
            self.pump(0.2)
        self.report("SessionEnd", reason="the provider's server ended")
        return self.child.wait()


def _end(child: subprocess.Popen) -> None:
    """End the provider's server: its input closed first, which is its own clean ending."""

    if child.poll() is not None:
        return
    try:
        assert child.stdin is not None
        child.stdin.close()
        child.wait(10)
    except (OSError, subprocess.TimeoutExpired):
        child.send_signal(signal.SIGTERM)
        try:
            child.wait(5)
        except subprocess.TimeoutExpired:
            child.send_signal(signal.SIGKILL)


def _refusal(args: argparse.Namespace) -> int | None:
    """77 and its reason on stdout if this start is refused as such, else None."""

    dialect = {protocol: name for name, protocol in PROTOCOL.items()}[args.protocol]
    try:
        refuse_guarded(os.environ, dialect=dialect,
                       boundary=getattr(args, "boundary_record", None) is not None)
    except GuardRequired as error:
        print(f"hosted-session: refused: {error}", flush=True)
        return 77
    return None


def run(args: argparse.Namespace, provider: list[str]) -> int:
    refused = _refusal(args)
    if refused is not None:
        return refused
    host = None
    restore = None
    if sys.stdin.isatty():
        import termios
        import tty

        restore = termios.tcgetattr(sys.stdin.fileno())
        tty.setcbreak(sys.stdin.fileno())

    def stop(signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(signum, stop)
    try:
        host = Host(args, provider)
        return host.serve()
    except (Refused, BoundaryUnusable) as error:
        # Before any session was reported, this is the whole of what the lane will know.
        os.set_blocking(sys.stdout.fileno(), True)
        print(f"hosted-session: refused: {error}", flush=True)
        try:
            _store(args.record.with_name(args.record.name[:-5] + "-refusal.json"),
                   {"schema": SCHEMA, "at": time.time(), "refused": str(error),
                    "resume": args.resume})
        except OSError:
            pass
        return 70
    except KeyboardInterrupt:
        return 143
    finally:
        if restore is not None:
            import termios

            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, restore)
        if host is not None:
            _end(host.child)


def probe(args: argparse.Namespace, provider: list[str]) -> int:
    """A handshake, and a resume if an id is given, and nothing else: no session is made
    and no prompt is sent. With a boundary, the provider's server runs inside it exactly as
    for a lane, and its attestation is printed. For qualifying a real server with no model
    turn; a lane is never started this way."""

    refused = _refusal(args)
    if refused is not None:
        return refused
    host = None
    try:
        host = Host(args, provider)
        host.open(create=False)
        result: dict[str, Any] = {
            "initialized": True, "session_id": host.session or None,
            "resumed": bool(args.resume), "confined": host.confined, "prompts_sent": 0,
            "sessions_made": 0}
        code = 0
    except (Refused, BoundaryUnusable) as error:
        result, code = {"refused": str(error)}, 70
    finally:
        if host is not None:
            _end(host.child)
            host.server.close()
            pathlib.Path(host.address).unlink(missing_ok=True)
            if host.socket_dir:
                try:
                    os.rmdir(host.socket_dir)
                except OSError:
                    pass
    os.set_blocking(sys.stdout.fileno(), True)
    print(json.dumps(result, sort_keys=True), flush=True)
    return code


def send(args: argparse.Namespace) -> int:
    """Give one message to the host that owns this lane's session, and to no other."""

    try:
        known = json.loads(args.record.read_text(encoding="utf-8"))
        if known.get("schema") != SCHEMA or known.get("session_id") != args.session:
            raise ValueError("the hosted-session record is not this session's")
        if not known.get("started") or _started(int(known["pid"])) != known["started"]:
            raise ValueError("the host that owned this session is not running")
        with _connect(known["socket"], 40) as client:
            client.sendall(json.dumps({"secret": known["secret"], "session": args.session,
                                       "text": args.message}).encode() + b"\n")
            raw = bytearray()
            while not raw.endswith(b"\n"):
                part = client.recv(65536)
                if not part:
                    raise ValueError("the host closed without answering")
                raw.extend(part)
        answer = json.loads(raw)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"hosted-session: {error}", file=sys.stderr)
        return 70
    print(str(answer.get("said") or ""))
    return 0 if answer.get("ok") is True else 70


def cover(args: argparse.Namespace) -> int:
    """Say what a boundary contract must cover for a hosted lane whose control directories
    are those given: nothing is guessed by the caller and nothing is random. The host's
    socket is ``<slot>-hosted.sock`` in the lane's own control directory."""

    reach = {str(root): _reachable(root) for root in trust_roots()}
    print(json.dumps({
        "deny_read": [str(pathlib.Path(item).resolve()) for item in args.control],
        "deny_write": [root for root, found in reach.items() if found is not None],
        "out_of_reach_already": [root for root, found in reach.items() if found is None],
        "socket": "<slot>-hosted.sock in the lane's control directory; never listed in "
                  "allowed_sockets",
    }, indent=1, sort_keys=True))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def bounded(command: argparse.ArgumentParser) -> None:
        command.add_argument("--boundary-record", type=json.loads, default=None,
                             help="the lane's boundary record; the provider's server then "
                                  "runs inside that boundary and this program outside it")
        command.add_argument("--boundary-role", choices=("coder", "tester"), default="")
        command.add_argument("--control", action="append", default=[], type=pathlib.Path,
                             help="a further directory of the lane's control records that "
                                  "the boundary must keep from the provider (repeatable)")

    runner = sub.add_parser("run", help="host one session; the provider's server command "
                            "follows --")
    runner.add_argument("--protocol", choices=sorted(PROTOCOL.values()), required=True)
    runner.add_argument("--journal", type=pathlib.Path, required=True)
    runner.add_argument("--record", type=pathlib.Path, required=True)
    runner.add_argument("--workspace", type=pathlib.Path, required=True)
    runner.add_argument("--resume", default="")
    runner.add_argument("--model", default="")
    runner.add_argument("--effort", default="")
    runner.add_argument("--permissive", action="store_true")
    runner.add_argument("--mcp-file", type=pathlib.Path)
    runner.add_argument("--unset", action="append", default=[])
    runner.add_argument("--message", required=True)
    runner.add_argument("--author-boundary", type=json.loads, default=None)
    runner.add_argument("--guidance", default="")
    runner.add_argument("--pi-boundary", default="")
    bounded(runner)
    runner.add_argument("provider", nargs=argparse.REMAINDER)
    prober = sub.add_parser("probe", help="handshake (and resume, with --resume) only: no "
                            "session made, no prompt sent; prints one JSON object")
    prober.add_argument("--protocol", choices=sorted(PROTOCOL.values()), required=True)
    prober.add_argument("--record", type=pathlib.Path, required=True,
                        help="where a lane's host record would be; names the control "
                             "directory. Nothing is written to it")
    prober.add_argument("--workspace", type=pathlib.Path, required=True)
    prober.add_argument("--resume", default="")
    prober.add_argument("--unset", action="append", default=[])
    bounded(prober)
    prober.add_argument("provider", nargs=argparse.REMAINDER)
    sender = sub.add_parser("send", help="give a later message to the running host")
    sender.add_argument("--record", type=pathlib.Path, required=True)
    sender.add_argument("--session", required=True)
    sender.add_argument("--message", required=True)
    covering = sub.add_parser("trust-roots", help="print what a boundary contract must "
                              "cover for a hosted lane with these control directories")
    covering.add_argument("--control", action="append", default=[], type=pathlib.Path)
    checking = sub.add_parser("check-boundary", help="say whether a boundary record can be "
                              "relied on for a hosted lane with these control directories: "
                              "exit 0, or 70 with the reason; nothing is started")
    checking.add_argument("--workspace", type=pathlib.Path, required=True)
    bounded(checking)
    confining = sub.add_parser("confined-run", help="run one command of the provider's "
                               "program inside the lane's boundary (its account check, "
                               "version or help); the command follows --")
    confining.add_argument("--workspace", type=pathlib.Path, required=True)
    bounded(confining)
    confining.add_argument("--provider-path", help="PATH of the provider program, after trusted "
                           "boundary validation; defaults to the invoking environment")
    confining.add_argument("provider", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.command == "send":
        return send(args)
    if args.command == "trust-roots":
        return cover(args)
    if args.command == "check-boundary":
        try:
            confinement(args.boundary_record, args.boundary_role, args.workspace, args.control)
        except BoundaryUnusable as error:
            print(f"hosted-session: {error}", file=sys.stderr)
            return 70
        return 0
    if args.command == "confined-run":
        command = args.provider[1:] if args.provider[:1] == ["--"] else args.provider
        if not command or args.boundary_record is None:
            parser.error("confined-run needs --boundary-record and a command after --")
        try:
            wrapped = confined_argv(command, args.boundary_record, args.boundary_role,
                                    args.workspace, args.control)
        except BoundaryUnusable as error:
            print(f"hosted-session: {error}", file=sys.stderr)
            return 70
        os.chdir(args.workspace)
        # The provider's program gets none of the start-up isolation this one was given.
        env = trusted_start.provider_environment(os.environ)
        if args.provider_path is not None:
            env["PATH"] = args.provider_path
        os.execve(wrapped[0], wrapped, env)
    # A start that is refused as such is refused first, whatever else is wrong with the
    # command line: nothing about a malformed request turns a refusal into a usage error.
    refused = _refusal(args)
    if refused is not None:
        return refused
    provider = args.provider[1:] if args.provider[:1] == ["--"] else args.provider
    if not args.record.name.endswith(".json"):
        parser.error("--record names the host's record file and must end in .json "
                     "(its sibling files are named from it)")
    if not provider:
        parser.error("the provider's server command is required after --")
    if args.command == "probe":
        args.probing = True
        args.journal = args.record.with_name("probe-events.jsonl")
        args.message, args.model, args.effort = "", "", ""
        args.permissive, args.mcp_file = False, None
        return probe(args, provider)
    return run(args, provider)


if __name__ == "__main__":
    raise SystemExit(main())
