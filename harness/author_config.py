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
the servers, the connectors and the memory (codex-cli 0.180.0, same day); it has no option for
the home folder's ``AGENTS.md``, so the lane's protocol says that such lines are not for it. Any
other client is held by the boundary and that protocol text alone.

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
#: A name that can stand in a dotted ``-c`` path as it is.
_BARE = re.compile(r"[A-Za-z0-9_-]+")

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


def codex_arguments(executable: str, cwd: pathlib.Path, environ: Mapping[str, str], *,
                    within: Callable[[list[str]], list[str]] = list,
                    timeout: float = 10) -> tuple[list[str], list[str]]:
    """Codex options that leave out the operator's MCP servers, connectors and memory, and what
    could not be left out. Codex itself is asked what it has: it stops at a feature or a server
    it does not know, and its own list is the only one that counts every place a server can
    come from. ``within`` puts the question where the lane's Codex will run (a boundary)."""

    def ask(*argv: str) -> str:
        done = subprocess.run(within([executable, *argv]), cwd=cwd, env=dict(environ),
                              timeout=timeout,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              check=False)
        if done.returncode != 0:
            raise ValueError(f"codex {' '.join(argv)} ended with {done.returncode}")
        return done.stdout

    options: list[str] = []
    left: list[str] = []
    try:
        known = {line.split()[0] for line in ask("features", "list").splitlines() if line.split()}
        for feature in CODEX_FEATURES:
            if feature in known:
                options += ["-c", f"features.{feature}=false"]
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        left.append(f"connectors and memory ({error})")
    try:
        servers = json.loads(ask("mcp", "list", "--json"))
        names = [entry["name"] for entry in servers if entry.get("enabled") is not False]
        for name in names:
            if name in OTHER_LANE_SERVERS:
                continue
            if _BARE.fullmatch(name):
                options += ["-c", f"mcp_servers.{name}.enabled=false"]
            else:
                left.append(f"MCP server {name!r}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError,
            subprocess.SubprocessError) as error:
        left.append(f"MCP servers ({error})")
    return options, left
