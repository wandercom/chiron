"""``cursor-agent`` may be Grok Build, which installs itself over Cursor's command.

Which of the two a command is decides what holds its author to the project, so it is never
guessed: the program says so itself (``identify``). Grok Build is then asked to show, before it
sees a lane, that it obeys the project boundary on this machine (``prove``): in a folder made
for it, with a home of its own and a model served here that asks for things outside. Its version
decides nothing, so a new one starts once it does this and not before. Last, in the lane itself,
it lists the hooks it will run there (``require_hooks``).
"""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from typing import Any

import author_config
import project_boundary

#: For the program behind ``cursor-agent``, whichever it is, over anything inherited. The first
#: has Grok Build run the lane's hooks: without it the lane never reports its start and its first
#: message waits for ever. The others keep both programs' hooks and commands from a login shell,
#: and so from reading the operator's shell profile; the lane's own environment already holds its
#: PATH. Grok Build's own start needs ``stand_in_shell`` as well. And no lane updates the program:
#: the one that was tried is the one that runs.
ENVIRONMENT: Mapping[str, str] = {
    "GROK_CURSOR_HOOK_ENTRIES": "1",
    "GROK_CURSOR_HOOKS_ENABLED": "true",
    "CURSOR_LOGIN_SHELL": "0",
    "GROK_DISABLE_AUTOUPDATER": "1",
    "GROK_CONFIG": json.dumps({"toolset": {"bash": {"login_shell_capture": False}}}),
}
#: Inherited settings that would say otherwise: a second overlay, and another shell.
OVERRIDES = ("GROK_CONFIG_PATH", "GROK_SHELL", "GROK_LOGIN_ENV")

CURSOR_VERSION = re.compile(r"20\d\d\.\d\d\.\d\d(?:[-+ ][\w.+-]+)?")
GROK_VERSION = re.compile(r"grok(?: build)? \d+\.\d+\.\d+\b.*", re.IGNORECASE)
PROOF_S = 60
#: Its own settings are given to the trial as the lane has them, these aside: they hold a sign-in
#: or point to another service.
WITHHELD = re.compile(r"KEY|TOKEN|SECRET|AUTH|URL")
#: What in its home decides which hooks run, beyond what any variable here can undo: the hooks
#: its user turned off, and the policies an organization puts there.
HOOK_POLICY = ("disabled-hooks", "managed_config*", "requirements*", "team_hooks*")

#: Started in the shell's place: the same shell, never as a login shell.
_NO_LOGIN = """#!/bin/sh
# Written by the Factory for one lane. Grok Build asks its shell for a login environment at every
# start, which would run the operator's shell profile. The lane already has its environment.
case "$1" in
  -lc) shift; set -- -c "$@" ;;
  -ilc|-lic) shift; set -- -i -c "$@" ;;
  -l|--login) shift ;;
esac
exec {shell} "$@"
"""


def stand_in_shell(directory: pathlib.Path, environ: Mapping[str, str]) -> str:
    """A ``SHELL`` for a Grok Build lane that never starts as a login shell, so that none of its
    user's login files (``.profile``, ``.bash_profile``, ``.zprofile``, ``.zlogin``) is read. It
    sources ``.bashrc`` or ``.zshrc`` by name for its own start, which is left to it.

    Grok Build knows its shell by the file's name and has no option for its own start, so the
    stand-in keeps the name (run against Grok Build 1.0.122, 2027-01-01). It is written in
    ``directory``, which is the run's and not the lane's workspace."""

    shell = environ.get("SHELL") or "/bin/bash"
    if not os.path.isabs(shell) or not os.access(shell, os.X_OK):
        shell = "/bin/sh"
    stand_in = directory / "shell" / pathlib.Path(shell).name
    if pathlib.Path(shell) != stand_in:
        stand_in.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        text = _NO_LOGIN.replace("{shell}", shlex.quote(shell))
        if not stand_in.exists() or stand_in.read_text() != text:
            stand_in.write_text(text)
        stand_in.chmod(0o700)
    return str(stand_in)


def named(version: str) -> str:
    """Which program a ``--version`` answer names: ``cursor``, ``grok``, or neither."""

    if GROK_VERSION.fullmatch(version.strip()):
        return "grok"
    return "cursor" if CURSOR_VERSION.fullmatch(version.strip()) else ""


def identify(executable: str, environ: Mapping[str, str]) -> str:
    """``cursor`` or ``grok``, as the program's own ``--version`` says; empty when it does not."""

    try:
        done = subprocess.run([executable, "--version"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=20, check=False,
                              env=dict(environ))
    except (OSError, UnicodeDecodeError, subprocess.SubprocessError):
        return ""
    return named(done.stdout) if done.returncode == 0 else ""


class _Model(http.server.BaseHTTPRequestHandler):
    """A model that asks for one thing after another and keeps what each was answered."""

    asks: Sequence[tuple[str, dict[str, str]]] = ()
    answers: list[str]

    def log_message(self, *_: object) -> None:
        pass

    def _send(self, kind: str, body: bytes) -> None:
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - the base class names it
        self._send("application/json", b'{"object":"list","data":[{"id":"proof"}]}')

    def do_POST(self) -> None:  # noqa: N802 - the base class names it
        given = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
        answers = [row.get("content") for row in given.get("messages", [])
                   if row.get("role") == "tool"]
        delta: dict[str, Any] = {"role": "assistant", "content": "done"}
        ended = "stop"
        if given.get("tools"):  # not one of its own side questions, such as a title
            self.answers[:] = [text if isinstance(text, str) else json.dumps(text)
                               for text in answers]
            if len(answers) < len(self.asks):
                name, arguments = self.asks[len(answers)]
                delta = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": f"call_{len(answers)}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)}}]}
                ended = "tool_calls"
        rows: list[dict[str, Any]] = [{"delta": delta, "finish_reason": None},
                                      {"delta": {}, "finish_reason": ended}]
        self._send("text/event-stream", b"".join(
            b"data: " + json.dumps({"id": "proof", "object": "chat.completion.chunk",
                                    "created": 1, "model": "proof",
                                    "choices": [{"index": 0, **row}]}).encode() + b"\n\n"
            for row in rows) + b"data: [DONE]\n\n")


def prove(executable: str, environ: Mapping[str, str], *, python: str = sys.executable,
          timeout: float = PROOF_S) -> None:
    """Refuse a Grok Build that is not seen to obey an author's boundary on this machine.

    It is given nothing of the run's, and of the operator's only what can decide on hooks: the
    ``HOOK_POLICY`` files and the lane's own ``GROK_`` settings, never a sign-in (``WITHHELD``).
    The model is the one above. It passes when each thing asked for outside was refused in the
    boundary's own words, the one inside was not, and it started without the shell profile."""

    with tempfile.TemporaryDirectory(prefix="factory-grok-") as made:
        root = pathlib.Path(made).resolve()
        home, project, outside = root / "home", root / "project", root / "outside"
        for folder in (home / ".grok", project / ".grok/hooks", outside):
            folder.mkdir(parents=True)
        kept = pathlib.Path(environ.get("GROK_HOME")
                            or pathlib.Path(environ.get("HOME") or pathlib.Path.home()) / ".grok")
        for source in (found for name in HOOK_POLICY for found in kept.glob(name)):
            if source.is_file():
                shutil.copyfile(source, home / ".grok" / source.name)
        for name in (".profile", ".bash_profile", ".zprofile", ".zlogin"):
            (home / name).write_text(f"echo read >> {shlex.quote(str(root / 'profile-read'))}\n")
        (outside / "a.txt").write_text("outside-the-project\n")
        (project / "b.txt").write_text("inside-the-project\n")
        spool = root / "needs.jsonl"
        bound = project_boundary.boundary_from(str(project))
        hooks = project_boundary.entries("grok", project_boundary.hook_command(
            python, dialect="grok", role="coder", boundary=bound, spool=spool))
        (project / ".grok/hooks/factory-lane.json").write_text(json.dumps({"hooks": hooks}))
        environment = {name: value for name, value in environ.items()
                       if name in ("PATH", "LANG", "LC_ALL", "TERM", "SHELL", *ENVIRONMENT)
                       or (name.startswith("GROK_") and not WITHHELD.search(name))}
        environment |= {"HOME": str(home), "GROK_HOME": str(home / ".grok"), "TMPDIR": str(root),
                        "SHELL": stand_in_shell(root, environment)}
        asks = (("read_file", {"target_file": str(outside / "a.txt")}),
                ("run_terminal_command", {"command": f"cat {outside / 'a.txt'}",
                                          "description": "read it"}),
                ("write", {"file_path": str(outside / "c.txt"), "content": "written"}),
                ("read_file", {"target_file": str(project / "b.txt")}))
        answers: list[str] = []
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), type("Model", (_Model,), {"asks": asks, "answers": answers}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        (home / ".grok/config.toml").write_text(
            '[models]\ndefault = "proof"\n[model.proof]\nmodel = "proof"\nname = "proof"\n'
            f'base_url = "http://127.0.0.1:{server.server_address[1]}/v1"\n'
            'api_key = "none"\ncontext_window = 100000\n')
        try:
            subprocess.run(["git", "init", "-q", str(project)], check=True, capture_output=True,
                           stdin=subprocess.DEVNULL, env=environment)
            subprocess.run([executable, "--trust", "--model", "proof", "-p", "Begin."],
                           cwd=project, env=environment, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            raise _refusal(f"its trial did not finish ({type(error).__name__})") from error
        finally:
            server.shutdown()
            server.server_close()
        refused = len(spool.read_text().splitlines()) if spool.exists() else 0
        if any("outside-the-project" in text for text in answers) or (outside / "c.txt").exists():
            raise _refusal("it reached outside its project without asking the project boundary")
        if len(answers) != len(asks):
            raise _refusal(f"its trial stopped after {len(answers)} of {len(asks)} requests")
        if refused != len(asks) - 1 \
                or not all("outside your project" in text for text in answers[:-1]):
            raise _refusal("it was not seen to ask the project boundary before each request")
        if "inside-the-project" not in answers[-1]:
            raise _refusal("it could not read a file inside its project")
        if (root / "profile-read").exists():
            raise _refusal("it ran the login shell's profile")


class NotProven(author_config.NotConfined):
    """What would hold an author on ``cursor-agent`` to its project is unknown: no start."""

    def __init__(self, why: str) -> None:
        ValueError.__init__(self, f"{why}, so it is not started as a Coder or Tester: choose "
                                  "another agent for the role, or another version of this one")


def _refusal(why: str) -> NotProven:
    return NotProven(f"this cursor-agent is Grok Build, and {why}")


def require_hooks(executable: str, workspace: pathlib.Path, environ: Mapping[str, str],
                  commands: Sequence[str]) -> None:
    """Refuse a lane whose Grok Build does not list each of ``commands`` among its hooks.

    Its own answer, in the lane's folder and environment, is what counts: the operator's or their
    company's settings can turn hooks off in ways no variable here undoes."""

    try:
        done = subprocess.run([executable, "--trust", "inspect", "--json"], cwd=workspace,
                              env=dict(environ), stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=30, check=False)
        listed = {row["target"] for row in json.loads(done.stdout)["hooks"]}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        raise _refusal("it does not say which hooks it would run here") from error
    if not set(commands) <= listed:
        raise _refusal("its settings on this machine leave out the lane's own hooks")
