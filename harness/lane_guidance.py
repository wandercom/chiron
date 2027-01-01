#!/usr/bin/env python3
"""Background guidance for a Coder or Tester, from that lane's own Kindex.

Kindex's hooks watch a conversation, review it against its goal in the background and hand
short advice back to the same agent. In a lane they run on the lane's own store only
(``lane_kindex``), so one author is guided and never hears of the other's work:

- Every hook command is ``<kindex home>/hook-bin/kin``, which starts Kindex from an empty
  environment with the lane's private home and project. The operator's own Kindex hooks stay
  silent in the lane (``KINDEX_REVIEW_WORKER=1``, ``tmux_lane.sh``).
- The reviewer reads only the conversation window and this store's notes. It is one of the
  programs the operator is signed in to on a plan, run by Kindex's own bounded review (no tools, no
  project or home instructions, its own limits on reviews). It is never given an API key, and
  the operator's own reviewer command, which may hold what they know, is never used.

``FACTORY_LANE_GUIDANCE`` chooses the reviewer: ``auto`` (default: the lane's own program,
else the first of Codex, Claude and Antigravity that is signed in to a plan), one of those by
name, or ``off`` for hooks without a reviewer. Guidance is advice: where it cannot run, the
lane starts without it and its launch record says why.
"""

from __future__ import annotations

import json
import os
import pathlib
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from typing import Any

import agents
import agy_billing
import native_session
import trusted_start

#: The launcher's word to the wrapper for where the lane's hook command is. It never reaches
#: the agent's own program.
ENV = trusted_start.KINDEX_HOOKS_ENV
SETTING = "FACTORY_LANE_GUIDANCE"
#: Kindex's reviewers that use the operator's own sign-in, and the program of each.
REVIEWERS = {"codex": "codex", "claude": "claude", "antigravity": "agy"}
#: How each says whether it is signed in, as the lane's own preflight asks (lane_agent.py).
STATUS = {"codex": ("login", "status"), "claude": ("auth", "status", "--json"),
          "antigravity": ("login", "--status")}
#: Which reviewer is the lane's own program.
OWN = {"codex": "codex", "codex-interactive": "codex", "claude": "claude", "agy": "antigravity"}
#: Where a program keeps its sign-in when the operator moved it. Folders, never secrets.
SIGN_IN_FOLDERS = ("CODEX_HOME", "CLAUDE_CONFIG_DIR")
PROBE_S = 15
HOST_S = 6


def _script(path: pathlib.Path, argv: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.unlink(missing_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o700)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(f'#!/bin/sh\nexec {shlex.join(argv)} "$@"\n')


def _own(environ: Mapping[str, str]) -> dict[str, str]:
    """What a reviewer's program gets of the operator's environment: where their sign-in and
    their programs are, never a key."""

    return {"HOME": environ.get("HOME") or str(pathlib.Path.home()),
            "PATH": environ.get("PATH", ""),
            **{name: environ[name] for name in SIGN_IN_FOLDERS if environ.get(name)}}


def _unusable(name: str, program: str, environ: Mapping[str, str]) -> str:
    """Why this program cannot review, or nothing. It is asked as it will run, and has to be
    signed in to the operator's plan, by the same word that a lane on that plan starts on
    (``lane_agent.preflight``): background advice never bills an API key. A wrapper that
    refuses its agent reads as not signed in."""

    own = _own(environ)
    try:
        asked = subprocess.run(
            [program, *STATUS[name]], timeout=PROBE_S, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, check=False,
            env={**own, "USER": environ.get("USER", ""),
                 "LANG": environ.get("LANG") or "C"})
        said = asked.stdout + asked.stderr
        status = json.loads(asked.stdout) if name == "claude" else {"loggedIn": True}
        if asked.returncode != 0 or status.get("loggedIn") is not True:
            return "not signed in"
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return "not signed in"
    if name == "antigravity":
        on_key = "incompatible" in (agy_billing.inspect_plan_routes(own).state,
                                    agy_billing.status_route(said).state)
    else:
        on_key = agents.claude_bills_key(status) if name == "claude" \
            else agents.codex_bills_key(said)
    return "signed in, but not to a plan" if on_key else ""


def _program(name: str, environ: Mapping[str, str]) -> str | None:
    """The program behind a reviewer: for Claude the launcher the operator chose, which may
    hold another sign-in than the bare command."""

    if name != "claude":
        return shutil.which(REVIEWERS[name], path=environ.get("PATH", ""))
    try:
        return native_session.resolve_launcher(environ).path
    except native_session.LauncherSelectionError:
        return None


def _reviewer(agent: str, environ: Mapping[str, str]) -> tuple[str, str, str]:
    """The reviewer, its program, and why each one before it, or every one, was passed over."""

    wanted = environ.get(SETTING, "").strip().lower() or "auto"
    if wanted == "off":
        return "", "", f"{SETTING} is off"
    if wanted != "auto" and wanted not in REVIEWERS:
        return "", "", f"{SETTING}={wanted} names no reviewer (auto, off, {', '.join(REVIEWERS)})"
    path = environ.get("PATH", "")
    if not shutil.which("tmux", path=path):
        return "", "", "Kindex runs its reviewer in tmux, which is not on PATH"
    order = [wanted] if wanted != "auto" else list(dict.fromkeys(
        [*([OWN[agent]] if agent in OWN else []), *REVIEWERS]))
    why: list[str] = []
    for name in order:
        program = _program(name, environ)
        missing = _unusable(name, program, environ) if program else "not found"
        if program and not missing:
            return name, os.path.abspath(program), ", ".join(why)
        why.append(f"{REVIEWERS[name]} is {missing}")
    return "", "", "no reviewer here runs on the operator's plan: " + ", ".join(why)


def prepare(kin: pathlib.Path, repo: pathlib.Path, home: pathlib.Path, agent: str,
            environ: Mapping[str, str]) -> dict[str, object]:
    """Write the lane's hook command and its reviewer's settings; return their record."""

    hook = home / "hook-bin" / "kin"
    programs = home / "review-bin"
    reviewer, program, missing = "", "", "a kernel boundary keeps the operator's sign-in out"
    if not home.resolve().is_relative_to(repo.resolve()):
        reviewer, program, missing = _reviewer(agent, environ)
    path = "/usr/bin:/bin"
    settings = "sim:\n  enabled: false\n"
    if reviewer:
        own = _own(environ)
        tmux = shutil.which("tmux", path=environ.get("PATH", ""))
        assert tmux is not None
        _script(programs / "tmux", [os.path.abspath(tmux)])
        # Kindex starts the reviewer with the lane's home; its sign-in is the operator's.
        _script(programs / REVIEWERS[reviewer],
                ["/usr/bin/env", *(f"{name}={value}" for name, value in own.items()), program])
        if reviewer == "antigravity":
            # Kindex looks for this sign-in itself, under the home it was given.
            link = home / ".gemini" / "antigravity-cli"
            link.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not link.is_symlink():
                link.symlink_to(pathlib.Path(own["HOME"]) / ".gemini" / "antigravity-cli")
        path = f"{programs}:{path}"
        settings = f"sim:\n  enabled: true\n  backend: {reviewer}\n"
    config = home / ".config" / "kindex" / "kin.yaml"
    config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    config.write_text(settings, encoding="utf-8")
    config.chmod(0o600)
    _script(hook, ["/usr/bin/env", "-i", f"HOME={home}", f"KIN_PROJECT_PATH={repo}",
                   f"PATH={path}", f"USER={environ.get('USER', '')}",
                   f"LANG={environ.get('LANG') or 'C'}", str(kin)])
    return {"command": str(hook), "reviewer": reviewer or None, "program": program or None,
            "missing": missing or None}


def entries(dialect: str, kin: str) -> dict[str, list[dict[str, Any]]]:
    """The hooks Kindex installs for this client, on the lane's own command, in the client's
    own configuration shape. Empty for a client whose session the lane hosts itself
    (``advice``)."""

    def command(*argv: str) -> str:
        return shlex.join([kin, *argv])

    def handler(seconds: int, *argv: str) -> dict[str, Any]:
        return {"hooks": [{"type": "command", "command": command(*argv), "timeout": seconds}]}

    def attention(event: str) -> dict[str, Any]:
        return handler(5, "attention-hook", "--adapter", dialect, "--event", event,
                       "--deadline-ms", "3500")

    if dialect == "claude":
        # Its start briefing is the lane's own settings (agents.py).
        return {"UserPromptSubmit": [handler(5, "prompt-check")],
                "PreToolUse": [attention("PreToolUse")],
                "PostToolUse": [attention("PostToolUse")],
                "PreCompact": [handler(20, "compact-hook")],
                "Stop": [handler(10, "compact-hook")]}
    if dialect == "codex":
        return {"SessionStart": [handler(10, "prime", "--for", "hook", "--adapter", "codex")],
                "UserPromptSubmit": [attention("UserPromptSubmit")],
                "PostToolUse": [attention("PostToolUse")]}
    if dialect == "cursor":
        watch = {"command": command("supervisor-hook", "--adapter", "cursor"), "timeout": 20}
        # Not `stop`: there Cursor sends the advice as a message of its own, a turn the lane
        # was never given. The advice waits for the next tool call or start instead.
        return {"sessionStart": [watch, {"command": command(
                    "prime", "--for", "hook", "--adapter", "cursor"), "timeout": 20}],
                "beforeSubmitPrompt": [watch], "postToolUse": [watch],
                "afterAgentResponse": [watch]}
    return {}


def merged(first: Mapping[str, list[dict[str, Any]]] | None,
           second: Mapping[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """Both sets of hooks, the first one's ahead at every event."""

    joined = {event: list(found) for event, found in (first or {}).items()}
    for event, found in second.items():
        joined[event] = [*joined.get(event, []), *found]
    return joined


def advice(kin: str, *, dialect: str, session: str, workspace: pathlib.Path,
           text: str) -> str:
    """For a session the lane hosts itself (Muse, Antigravity): show Kindex what was said and
    return what it has to say to this agent, or nothing. Never an error: it is advice."""

    if not kin or not session or not text.strip():
        return ""
    adapter = "antigravity" if dialect == "agy" else "claude"
    payload = {"session_id": session, "conversationId": session, "cwd": str(workspace),
               "workspacePaths": [str(workspace)], "hook_event_name": "UserPromptSubmit",
               "prompt": text[-12000:]}
    try:
        done = subprocess.run([kin, "supervisor-hook", "--adapter", adapter, "--json"],
                              input=json.dumps(payload), capture_output=True, text=True,
                              cwd=workspace, timeout=HOST_S, check=False)
        answer = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    found = answer.get("context") if isinstance(answer, dict) and answer.get("ok") else ""
    return found.strip() if isinstance(found, str) else ""
