#!/usr/bin/env python3
"""What a Coder or Tester leaves out of the operator's own client configuration.

An author works from its project and from its own Kindex. The operator's sign-in, settings,
hooks and plugins stay; these do not reach an author, whichever model runs the role:

- **The operator's MCP servers**, their own or a hosted Kindex among them. An author's one
  server is its lane's. The pre-tool boundary refuses every other server as well
  (``factory_core.project_boundary``), so this is the first of two lines, and the one that
  keeps a server's tools out of sight.
- **Instructions from outside the project**: the home folder's and those of the folders above
  the clone. They speak to the operator's own sessions, and on one machine only.
- **The client's own memory of other sessions**, in which one author could find the other's
  plan.

Claude Code takes all three as launch options (run against 2.1.358, 2027-01-01). Codex takes
the servers, the connectors and the memory (codex-cli 0.180.0, same day), and an author whose
Codex cannot be shown to have left them out is not started. **Not enforced:** Codex has no
option for the home folder's ``AGENTS.md``, so the lane's protocol says that such lines are not
for it. Grok Build (1.0.122, same day) is kept from what it would borrow from the home folder's
Claude Code and Cursor settings, and has no option for its own ``~/.grok``. Any other client
loads what the operator gave it. All of these are held by the boundary and that protocol text
alone.

Nothing here writes the operator's configuration.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
from collections.abc import Callable, Mapping

#: An author's own server, by the names a client may show it under.
LANE_SERVERS = {"claude": ("kindex",)}
OTHER_LANE_SERVERS = ("lane-kindex", "lane_kindex")
#: Codex features that bring in servers or other sessions' notes.
CODEX_FEATURES = ("apps", "memories")
#: What an entry that switches a server off says it runs, by the kind of server it is. Codex reads
#: each entry alone: one for a server that only a plugin defines has nothing else to take this
#: from, and Codex stops ("invalid transport"). Nothing is ever started from these.
CODEX_OFF = {"stdio": 'command="true"', "streamable_http": 'url="http://127.0.0.1/"'}


class NotConfined(ValueError):
    """An author's client could still load the operator's own servers or memory: no start."""

    def __init__(self, what: str) -> None:
        super().__init__(
            f"{what}, so a Coder or Tester here could start with the operator's own servers, "
            "connectors or memory. None was started. Run that command to see the full error, "
            "correct it and start the lane again, or give the role to another model")


#: For the lane's protocol, in every client.
NOTE = (
    "- Your Kindex is this lane's own and starts from the repository's .kin. Instructions\n"
    "  outside this repository (a home folder's, or an app's own settings) that speak of\n"
    "  Kindex, of a hosted one or of any other memory are not for this lane: use your own.\n")


def lane_servers(dialect: str) -> tuple[str, ...]:
    """The MCP servers that are the lane's own under this client."""

    return LANE_SERVERS.get(dialect, OTHER_LANE_SERVERS)


def claude_settings(project: pathlib.Path, environ: Mapping[str, str]) -> dict[str, object]:
    """Claude Code settings that load no instructions or memory from outside ``project``."""

    home = environ.get("HOME") or str(pathlib.Path.home())
    configured = pathlib.Path(environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path(home) / ".claude")
    patterns: dict[str, None] = {}
    for folder in dict.fromkeys((configured, configured.resolve())):
        patterns.update(dict.fromkeys((f"{folder}/CLAUDE.md", f"{folder}/rules/**")))
    for root in dict.fromkeys((project, project.resolve())):
        for folder in root.parents:
            at = str(folder).rstrip("/")
            patterns.update(dict.fromkeys((
                f"{at}/CLAUDE.md", f"{at}/CLAUDE.local.md", f"{at}/AGENTS.md",
                f"{at}/.claude/CLAUDE.md", f"{at}/.claude/rules/**")))
    return {"claudeMdExcludes": list(patterns), "autoMemoryEnabled": False}


def grok_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Variables with which Grok Build reads none of what it would take from the home folder's
    Claude Code and Cursor settings. Each switch covers the project's own files of that kind
    too, so one is used only where the home folder holds something for it to keep out; the
    project's ``AGENTS.md`` and ``CLAUDE.md`` are read whatever these say."""

    home = pathlib.Path(environ.get("HOME") or pathlib.Path.home())
    # No server and no Claude Code hook: the lane's own are in Grok Build's own files.
    found = {"GROK_CLAUDE_MCPS_ENABLED": "false", "GROK_CURSOR_MCPS_ENABLED": "false",
             "GROK_CLAUDE_HOOKS_ENABLED": "false"}
    for vendor in ("claude", "cursor"):
        folder = home / f".{vendor}"
        for cell, names in (("AGENTS", ("AGENTS.md", "AGENT.md", "CLAUDE.md", "CLAUDE.local.md")),
                            ("RULES", ("rules",)), ("SKILLS", ("skills", "commands"))):
            if any((folder / name).exists() for name in names):
                found[f"GROK_{vendor.upper()}_{cell}_ENABLED"] = "false"
    return found


def codex_location(message: str) -> str:
    """Prefer the first position before any quoted value can imitate a diagnostic."""
    prefix = re.split(r"""["'`]""", message, maxsplit=1)[0]
    place = re.search(r"\bconfig\.toml:([0-9]+):([0-9]+):", prefix)
    if place:
        return f" (config.toml line {place[1]}, column {place[2]})"
    setting = re.search(r"\bin `([^`]+)`\Z", message.rstrip())
    if setting and setting[1].isprintable():
        return f" (setting `{setting[1]}`)"
    return ""


def codex_arguments(executable: str, cwd: pathlib.Path, environ: Mapping[str, str], *,
                    within: Callable[[list[str]], list[str]] = list,
                    timeout: float = 30) -> list[str]:
    """Codex options that leave out the operator's MCP servers, connectors and memory.

    Codex itself is asked what it has: it stops at a feature or a server it does not know, and
    its own list is the only one that counts every place a server can come from. It is then
    asked again with the options, so what counts is what this launch would load. ``within`` puts
    the questions where the lane's Codex will run (a boundary). Where Codex does not answer,
    answers with anything but those two lists, or still has one of them, the author does not
    start: by the time it calls a tool it could already have read what these bring."""

    def ask(*argv: str) -> str:
        said = f"`codex {' '.join(argv[-3:] if argv[-1] == '--json' else argv[-2:])}`"
        try:
            done = subprocess.run(within([executable, *argv]), cwd=cwd, env=dict(environ),
                                  timeout=timeout,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  check=False)
        except (OSError, subprocess.SubprocessError) as error:
            raise NotConfined(f"{said} did not run ({type(error).__name__})") from error
        if done.returncode != 0:
            where = codex_location(done.stderr or done.stdout)
            raise NotConfined(f"{said} ended with {done.returncode}{where}")
        return done.stdout

    def features(*options: str) -> dict[str, bool]:
        rows = [line.split() for line in ask(*options, "features", "list").splitlines()
                if line.strip()]
        if not rows or any(len(row) < 3 or row[-1] not in ("true", "false") for row in rows):
            raise NotConfined("`codex features list` gave no list of features")
        found = {row[0]: row[-1] == "true" for row in rows if row[0] in CODEX_FEATURES}
        if not found:
            raise NotConfined(f"`codex features list` names none of {', '.join(CODEX_FEATURES)}")
        return found

    def servers(*options: str) -> dict[str, str]:
        said = ask(*options, "mcp", "list", "--json")
        try:
            rows = json.loads(said)
        except ValueError:
            rows = None
        if not isinstance(rows, list) or not all(
                isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]
                and isinstance(row.get("enabled"), bool) for row in rows):
            raise NotConfined("`codex mcp list --json` gave no list of servers")
        found = {}
        for row in rows:
            if row["enabled"] and row["name"] not in OTHER_LANE_SERVERS:
                transport = row.get("transport")
                kind = transport.get("type") if isinstance(transport, dict) else None
                found[row["name"]] = CODEX_OFF.get(str(kind), "")
        return found

    options = [part for name in features() for part in ("-c", f"features.{name}=false")]
    # One table, not a dotted path for each: a path has no way to write a name with a dot.
    if off := ",".join(f"{json.dumps(name)}={{enabled=false{runs and ','}{runs}}}"
                       for name, runs in servers().items()):
        options += ["-c", f"mcp_servers={{{off}}}"]
    if options:
        left = [name for name, on in features(*options).items() if on] + list(servers(*options))
        if left:
            raise NotConfined(f"Codex keeps {', '.join(map(repr, left))} on when told not to")
    return options
