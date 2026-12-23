"""One pinned, private local-try child. Nothing here attaches to a running Dash."""

import hashlib
import os
import re
import select
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import ActualTarget, Hold, require
from .native import Client
from .transport import OwnedProcess, child, command, remaining

BUNDLE_SHA256 = "5c9d7718200f9e015adc3af027eb5643b7c6421937078becab0f0cf9708f57c8"
BUNDLE_LIMIT = 64 * 1024 * 1024
STARTUP_LIMIT = 64 * 1024


def verified_bundle(path: Path) -> bytes:
    require(path.is_absolute() and path.suffix == ".mjs", "invalid_bundle")
    require(stat.S_ISREG(path.lstat().st_mode), "invalid_bundle")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= BUNDLE_LIMIT, "invalid_bundle")
        data = stream.read(info.st_size + 1)
    require(
        len(data) == info.st_size and hashlib.sha256(data).hexdigest() == BUNDLE_SHA256,
        "bundle_digest",
    )
    return data


def node_binary(path: Path) -> str:
    require(path.is_absolute() and path.name == "node", "invalid_node")
    resolved = path.resolve(strict=True)
    require(
        resolved.name == "node" and resolved.is_file() and os.access(resolved, os.X_OK),
        "invalid_node",
    )
    return str(resolved)


def parse_startup(block: str, principal: str) -> tuple[int, str]:
    """Only the two b45 authority lines establish a route. Never evaluate shell output."""
    require(principal in ("codex", "claude"), "invalid_principal")
    lines = block.split("\n")
    routes = [line for line in lines if line.startswith("MCP:")]
    require(len(routes) == 1, "ambiguous_route")
    route = re.fullmatch(r"MCP: (http://127\.0\.0\.1:([1-9][0-9]{0,4}))/mcp", routes[0])
    if not route or not 1024 <= int(route[2]) <= 65535:
        raise Hold("invalid_endpoint")
    board = f"Board: {route[1]}/status"
    require(lines.count(board) == 1, "ambiguous_board")
    url = f"{route[1]}/mcp"
    examples = {
        f"  claude mcp add --transport http dash {url} --header "
        '"Authorization: Bearer $DASH_CLAUDE_TOKEN"',
        f"  codex mcp add dash --url {url} --bearer-token-env-var DASH_CODEX_TOKEN",
    }
    tokens: dict[str, str] = {}
    for line in lines:
        if line in (routes[0], board):
            continue
        if line in examples:
            examples.remove(line)
            continue
        record = re.fullmatch(r"export DASH_(CLAUDE|CODEX)_TOKEN=([0-9a-f]{64})", line)
        if record:
            name, token = record.groups()
            require(name not in tokens and token not in tokens.values(), "ambiguous_token")
            tokens[name] = token
            continue
        # Allow commentary, never another endpoint, setup command or credential declaration.
        require(
            "://" not in line
            and not re.search(
                r"^\s*(?:(?:board|mcp|codex|claude)\s*[:=]|export\s+(?:DASH_|\S+\s*=)"
                r"|(?:codex|claude)\s+mcp\s+add\b)"
                r"|DASH_\w{1,64}TOKEN\s*[:=]|[0-9a-f]{64}",
                line,
                re.IGNORECASE,
            ),
            "unexpected_startup_record",
        )
    require(tokens.keys() == {"CLAUDE", "CODEX"}, "missing_token")
    return int(route[2]), tokens[principal.upper()]


def startup(proc: OwnedProcess, principal: str, deadline: float) -> tuple[int, str]:
    assert proc.stdout and proc.stderr
    pipes = [proc.stdout, proc.stderr]
    output = {pipe: bytearray() for pipe in pipes}
    total = 0
    required = (b"MCP:", b"Board:", b"export DASH_CLAUDE_TOKEN=", b"export DASH_CODEX_TOKEN=")
    while pipes:
        require(not proc.exited(), "dash_exited")
        budget = remaining(deadline)
        # The quiet interval starts only after every required record has a
        # complete line. A route alone cannot cap the rest of startup.
        lines = b"\n".join(bytes(data) for data in output.values()).split(b"\n")
        complete = all(not data or data.endswith(b"\n") for data in output.values()) and all(
            any(line.startswith(prefix) for line in lines) for prefix in required
        )
        ready, _, _ = select.select(pipes, [], [], min(budget, 0.1) if complete else budget)
        if not ready:
            remaining(deadline)
            require(complete, "timeout")
            break
        for pipe in ready:
            chunk = os.read(pipe.fileno(), 8192)
            if not chunk:
                pipes.remove(pipe)
                continue
            total += len(chunk)
            require(total <= STARTUP_LIMIT, "startup_limit")
            output[pipe].extend(chunk)
    require(not proc.exited(), "dash_exited")
    require(all(not data or data.endswith(b"\n") for data in output.values()), "partial_startup")
    return parse_startup("\n".join(data.decode() for data in output.values()), principal)


@dataclass(frozen=True)
class Endpoint:
    process: OwnedProcess = field(repr=False)
    work: Path
    deadline: float
    port: int
    bearer: str = field(repr=False)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def verify(self) -> None:
        """Inspect only this unreaped child's TCP listeners, without a bearer or a shell."""
        require(not self.process.exited(), "dash_exited")
        pid = self.process.pid
        lsof = "/usr/sbin/lsof" if sys.platform == "darwin" else "/usr/bin/lsof"
        code, out, err = command(
            [lsof, "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fpn"],
            self.work,
            {"PATH": "/usr/bin:/bin", "HOME": str(self.work), "LC_ALL": "C"},
            self.deadline,
        )
        lines = [line for line in out.splitlines() if not re.fullmatch(r"f[0-9]+", line)]
        require(
            not self.process.exited()
            and code == 0
            and not err
            and lines == [f"p{pid}", f"n127.0.0.1:{self.port}"],
            "unconfirmed_listener",
        )


@contextmanager
def launch(t: ActualTarget, cli: Client, data: bytes, node: str) -> Iterator[Endpoint]:
    home, source, store, tmp = (
        cli.scratch / name for name in ("dash-home", "source", "store", "dash-tmp")
    )
    for folder in (home, source, store, tmp):
        folder.mkdir(mode=0o700)
    env = {
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "NO_COLOR": "1",
    }
    code, out, err = command([node, "--version"], home, env, cli.deadline)
    require(code == 0 and not err and out.rstrip("\n") == "v26.15.0", "unsupported_node")
    copy = source / "local-try.mjs"
    flags = os.O_EXCL | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
    with os.fdopen(os.open(copy, flags, 0o400), "wb") as stream:
        stream.write(data)
    source.chmod(0o500)
    try:
        # No writable file descriptor or writable directory entry during execution.
        verified_bundle(copy)
        argv = [node, str(copy), "--try", "--real"]
        env = {**env, "DASH_DEMO_DIR": str(store), "DASH_DEMO_PORT": "0"}
        with child(argv, home, env, cli.deadline) as proc:
            port, bearer = startup(proc, t.principal, cli.deadline)
            endpoint = Endpoint(proc, home, cli.deadline, port, bearer)
            endpoint.verify()
            yield endpoint
            endpoint.verify()
    finally:
        source.chmod(0o700)
