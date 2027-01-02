#!/usr/bin/env python3
"""project_boundary — hold a Coder or Tester lane to its own project, in every provider.

The invariant: **an author's request for something outside its project gets a plain no at
once; the run carries on.** The decision is ``factory_core.project_boundary.decide``, the same
for every model. This program is its adapter to the providers' own pre-tool hooks:

  hook     run by the client before each tool call. Reads the client's payload on stdin and
           answers in that client's dialect: nothing (Claude Code, Codex, Muse, Grok), ``{}``
           (Cursor) or a plain yes (Pi) to let the call proceed under the client's usual
           rules, or an explicit *deny* carrying the refusal text. A deny is never an *ask*:
           no approval dialog is raised and nothing waits. The refusal is written to the
           lane's spool, which the lane's watcher records as a need for the Validator
           (``lane_needs.py``): the answer never waits on the run's own journal or
           inboxes. Always exits 0, so a client never reads a hook failure as "go ahead" or as a
           reason to stop.
  prepare  create the project-local scratch folder and exclude it from commits through the
           lane clone's own ``info/exclude`` (never the project's tracked ``.gitignore``).

The hook entries for each client are built by ``entries``; ``native_session`` adds them
beside the lane's lifecycle hooks, and ``protocol_host`` applies the same decision to a
hosted session's permission requests. Reading other runs' work is allowed through the
``--readable`` roots; this run's own coordination record is ``--closed`` so the Coder and
Tester still cannot read each other's work through it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import posixpath
import re
import shlex
import subprocess
import sys
import unicodedata
import urllib.parse
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if not __package__:
    _HARNESS = str(pathlib.Path(__file__).resolve().parent)
    if _HARNESS not in sys.path:
        sys.path.insert(1, _HARNESS)


def _load_core() -> Any:
    """The core decision module, loaded by file: the hook runs isolated (``-I -S``), without
    site packages, so it must not import the ``factory_core`` package and its dependencies."""

    if __package__:
        from factory_core import project_boundary as core

        return core
    import importlib.util

    path = pathlib.Path(__file__).resolve().parent.parent / "factory_core" / "project_boundary.py"
    name = "_factory_project_boundary"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


if TYPE_CHECKING:
    from factory_core.project_boundary import (
        PATH_KEYS,
        SCRATCH_DIR,
        Access,
        Boundary,
        Decision,
        boundary_from,
        decide,
        is_author,
    )
else:
    _core = _load_core()
    PATH_KEYS = _core.PATH_KEYS
    SCRATCH_DIR = _core.SCRATCH_DIR
    Access = _core.Access
    Boundary = _core.Boundary
    Decision = _core.Decision
    boundary_from = _core.boundary_from
    decide = _core.decide
    is_author = _core.is_author

DIALECTS = ("claude", "codex", "muse", "cursor", "grok", "pi")
#: Pi's tools that read from MCP servers by name, or from all of them when none is named.
PI_RESOURCES = ("list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource")
#: Grok Build's own tools that run a command, and the one that calls an MCP server's tool.
GROK_SHELLS = ("run_terminal_command", "monitor")
GROK_MCP = "use_tool"
#: The input key that the folder a client gives beside a command's input is judged under.
RUN_KEY = "working_directory"
#: Python's isolated, no-site start, as the lifecycle hooks use: the client runs the command
#: in a workspace the model can write, so nothing there decides what the hook loads.
HOOK_START = ("-I", "-S")
HOOK_TIMEOUT_S = 10


def request_from(dialect: str, payload: Mapping[str, Any]) -> tuple[str, dict[str, Any], str]:
    """The tool name, its input and the working directory, from one client's payload."""

    event = str(payload.get("hook_event_name") or "")
    cwd = str(payload.get("cwd") or "")
    if dialect == "cursor":
        if event == "beforeShellExecution":
            return "Bash", {"command": payload.get("command")}, cwd
        if event == "beforeReadFile":
            return "Read", {"file_path": payload.get("file_path")}, cwd
        if event == "beforeMCPExecution":
            return f"mcp__{payload.get('mcp_server_name')}__{payload.get('tool_name')}", {}, cwd
    name = payload.get("tool_name")
    parameters = payload.get("tool_input")
    if isinstance(parameters, str):
        try:
            parameters = json.loads(parameters)
        except json.JSONDecodeError:
            parameters = {"command": parameters}
    if not isinstance(name, str) or not isinstance(parameters, dict):
        raise ValueError("the hook payload names no tool request")
    if dialect == "grok":
        if name in GROK_SHELLS:
            return "Bash", _run_in(parameters, cwd), cwd
        if name == GROK_MCP:
            name = str(parameters.get("tool_name") or "")
            if "__" not in name:
                raise ValueError("the hook payload names no MCP server")
        if "__" in name:
            return name if name.startswith("mcp__") else f"mcp__{name}", {}, cwd
    if dialect == "pi":
        if name in PI_RESOURCES:
            return f"mcp__{parameters.get('server') or 'every server'}__{name}", {}, cwd
        if name in ("bash", "powershell"):
            return "Bash", _run_in(parameters, cwd), cwd
        if not name.startswith("mcp__"):
            opened = [place for key, value in parameters.items()
                      if key.lower() in PATH_KEYS and isinstance(value, str) and value
                      for place in pi_places(value, cwd)]
            parameters = {key: value for key, value in parameters.items()
                          if key.lower() not in PATH_KEYS or not isinstance(value, str)}
            if opened:
                parameters["paths"] = opened
    if dialect == "codex" and name == "Bash":
        parameters = _run_in(parameters, cwd)
    return name, parameters, cwd


def pi_places(given: str, cwd: str) -> list[str]:
    """Every place Pi's file tools may open for ``given``: Pi reads a file URL as its path,
    goes up from ``..`` in the text before it follows a link, and tries other spellings of a
    name that is not there (its ``core/tools/path-utils.js``, 1.12.0)."""

    if given.startswith("file://"):
        given = urllib.parse.unquote(urllib.parse.urlsplit(given).path)
    elif given == "~" or given.startswith("~/"):
        given = os.path.expanduser("~") + given[1:]
    found: dict[str, None] = {}
    for text in (given, re.sub("[\u00a0\u2000-\u200a\u202f\u205f\u3000]", " ", given)):
        apart = unicodedata.normalize("NFD", text)
        for spelling in (text, re.sub(r" (AM|PM)\.", "\u202f\\1.", text, flags=re.IGNORECASE),
                         apart, text.replace("'", "\u2019"), apart.replace("'", "\u2019")):
            found[posixpath.normpath(posixpath.join(cwd or "/", spelling))] = None
    return list(found)


def _run_in(parameters: dict[str, Any], cwd: str) -> dict[str, Any]:
    """A command's input with the folder it runs in, so that the folder is judged even when the
    command names no path. Grok Build, Codex and Pi give that folder only as the payload's
    ``cwd``. A folder the input already names, under any key in any case, stays beside it and is
    judged too."""

    if not cwd:
        return parameters
    named = parameters.get(RUN_KEY)
    return {**parameters, RUN_KEY: cwd if named is None else [named, cwd]}


def denial(dialect: str, text: str) -> dict[str, Any]:
    if dialect == "cursor":
        return {"permission": "deny", "user_message": text, "agent_message": text}
    if dialect == "pi":
        return {"allow": False, "reason": text}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny",
                                   "permissionDecisionReason": text}}


def allowance(dialect: str) -> str:
    """What lets a call proceed under the client's own rules: no decision at all. Pi's is read
    by an extension of ours (protocol_host.PI_BOUNDARY), which takes nothing less than a yes."""

    return {"cursor": "{}", "pi": '{"allow": true}'}.get(dialect, "")


def refuse(*, lane: str, tool: str, decision: Decision, spool: pathlib.Path | None) -> str:
    """Spool a refusal for the lane's watcher to record as a need, and return the text the
    model reads. Recording is best effort: the refusal never depends on it.

    The need says which tool reached for what. The request's own arguments stay out of it:
    a command or a file's new text can hold anything, and the record outlives the lane."""

    text = decision.refusal()
    summary = f"{tool[:80]} reaching outside the project ({decision.named()})"
    identifier = hashlib.sha256(
        f"{lane}\0{summary}\0{os.getpid()}\0{os.times().elapsed}".encode()).hexdigest()[:16]
    row = {"id": identifier, "lane": lane, "tool": tool, "text": summary, "refusal": text}
    harness = str(pathlib.Path(__file__).resolve().parent)
    if harness not in sys.path:
        sys.path.append(harness)
    try:
        import lane_needs

        if spool is not None:
            lane_needs.spool(spool, row)
    except Exception:  # noqa: BLE001 - the refusal stands whatever recording does
        pass
    return text


def hook(dialect: str, role: str, boundary: Boundary, raw: bytes, *,
         spool: pathlib.Path | None = None, home: str = "") -> str:
    """The client's answer to one pre-tool payload, as text to print."""

    if not is_author(role):
        return allowance(dialect)
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("payload is not an object")
        tool, parameters, cwd = request_from(dialect, payload)
    except (ValueError, UnicodeDecodeError):
        # A payload the hook cannot read names nothing it can place inside the project.
        decision = Decision(False, (Access("use", "a tool request the hook cannot read"),))
        return json.dumps(denial(dialect, decision.refusal()))
    decision = decide(boundary, tool, parameters, cwd=cwd or None, home=home)
    if decision.allowed:
        return allowance(dialect)
    text = refuse(lane=role, tool=tool, decision=decision, spool=spool)
    return json.dumps(denial(dialect, text))


def hook_argv(python: str, *, dialect: str, role: str, boundary: Boundary,
              spool: pathlib.Path) -> list[str]:
    argv = [python, *HOOK_START, str(pathlib.Path(__file__).resolve()), "hook",
            "--dialect", dialect, "--role", role, "--project", boundary.project,
            "--spool", str(spool)]
    for value in boundary.readable:
        argv += ["--readable", value]
    for value in boundary.closed:
        argv += ["--closed", value]
    for value in boundary.lane_servers:
        argv += ["--server", value]
    return argv


def hook_command(python: str, *, dialect: str, role: str, boundary: Boundary,
                 spool: pathlib.Path) -> str:
    return shlex.join(hook_argv(python, dialect=dialect, role=role, boundary=boundary,
                                spool=spool))


def entries(dialect: str, command: str) -> dict[str, list[dict[str, Any]]]:
    """The pre-tool hook entries, in the client's own configuration shape."""

    if dialect == "cursor":
        # Cursor lets a call through when its hook crashes or runs out of time, unless told not to.
        base = {"command": command, "timeout": HOOK_TIMEOUT_S, "failClosed": True}
        # Shell and MCP calls have their own events; the general one takes the rest, so each
        # call is judged once.
        return {"preToolUse": [{**base, "matcher": r"^(?!(?:Shell$|MCP:|mcp__))"}],
                "beforeShellExecution": [base], "beforeReadFile": [base],
                "beforeMCPExecution": [base]}
    handler = {"type": "command", "command": command, "timeout": HOOK_TIMEOUT_S}
    if dialect == "muse":
        return {"PreToolUse": [{"matcher": "*", "hooks": [handler]}]}
    if dialect == "grok":
        # Like Cursor, it lets a call through when its hook fails, unless told not to.
        return {"PreToolUse": [{"hooks": [{**handler, "failClosed": True}]}]}
    if dialect in ("claude", "codex"):
        return {"PreToolUse": [{"hooks": [handler]}]}
    raise ValueError(f"no pre-tool hook is known for {dialect}")


def lane_boundary(project: pathlib.Path, run_root: pathlib.Path | None,
                  environ: Mapping[str, str], *,
                  lane_servers: Sequence[str] = ()) -> Boundary:
    """One lane's boundary: its project; other runs' work readable (the runs folder and any
    ``FACTORY_READABLE_ROOTS`` the operator names); its own run's record closed.
    ``lane_servers`` are the names its client shows the lane's own MCP servers under."""

    readable = [value for value in environ.get("FACTORY_READABLE_ROOTS", "").split(os.pathsep)
                if value and os.path.isabs(value)]
    closed: list[str] = []
    if run_root is not None:
        readable.append(str(run_root.resolve().parent))
        closed.append(str(run_root.resolve()))
    return boundary_from(str(project.resolve()), readable=readable, closed=closed,
                         lane_servers=lane_servers)


def prepare(workspace: pathlib.Path) -> pathlib.Path:
    """Create ``SCRATCH_DIR`` in the project and keep it out of every commit.

    Git ignores an exclude for what it already tracks, so a repository that tracks that path
    is refused by name; ``validate_candidate.py`` refuses a commit that carries it."""

    scratch = workspace / SCRATCH_DIR
    if scratch.is_symlink():
        raise ValueError("the scratch folder is a symlink")
    scratch.mkdir(exist_ok=True)
    found = subprocess.run(["git", "-C", str(workspace), "rev-parse", "--git-path",
                            "info/exclude"], capture_output=True, text=True, check=False)
    if found.returncode != 0:
        return scratch  # not a Git checkout: there is no commit to keep it out of
    tracked = subprocess.run(["git", "-C", str(workspace), "ls-files", "-z", "--", SCRATCH_DIR],
                             capture_output=True, text=True, check=False)
    if tracked.returncode != 0 or tracked.stdout:
        raise ValueError(f"the repository already tracks {SCRATCH_DIR}, which is the lane's "
                         "scratch folder and is never part of a commit: take it out of the "
                         "repository first")
    exclude = pathlib.Path(found.stdout.strip())
    if not exclude.is_absolute():
        exclude = workspace / exclude
    exclude.parent.mkdir(parents=True, exist_ok=True)
    line = f"/{SCRATCH_DIR}/"
    present = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
    if line not in present:
        with exclude.open("a", encoding="utf-8") as stream:
            if present and present[-1] != "":
                stream.write("\n")
            stream.write(line + "\n")
    return scratch


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("hook")
    run.add_argument("--dialect", choices=DIALECTS, required=True)
    run.add_argument("--role", required=True)
    run.add_argument("--project", required=True)
    run.add_argument("--readable", action="append", default=[])
    run.add_argument("--closed", action="append", default=[])
    run.add_argument("--server", action="append", default=[])
    run.add_argument("--spool", type=pathlib.Path)
    ready = sub.add_parser("prepare")
    ready.add_argument("--workspace", type=pathlib.Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        try:
            print(prepare(args.workspace))
        except (OSError, ValueError) as error:
            print(f"project-boundary: {error}", file=sys.stderr)
            return 1
        return 0
    try:
        boundary = boundary_from(args.project, readable=args.readable, closed=args.closed,
                                 lane_servers=args.server)
        raw = sys.stdin.buffer.read()  # a client may put the whole file it is to read in it
        output = hook(args.dialect, args.role, boundary, raw, spool=args.spool,
                      home=os.environ.get("HOME", ""))
    except Exception:  # noqa: BLE001 - any failure to decide is a plain refusal, exit 0
        output = "" if not is_author(args.role) else json.dumps(denial(
            args.dialect, "No. The project-boundary check could not decide this request, so "
            "it is refused. Carry on inside your project; ask the Validator with "
            "FACTORY_NEED: <what and why> if you need it."))
    if output:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
