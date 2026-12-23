"""Qualify only the pinned clients, in a new private home, without a model turn."""

import json
import re
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    CLIENTS,
    SENTENCE,
    TOKEN_ENV,
    ActualTarget,
    Evidence,
    Hold,
    QueueTask,
    Receipt,
    Report,
    Scope,
    Target,
    exact,
    require,
)
from .fixture import SEQUENCE, Dash, arguments, catalog, listen
from .transport import Rpc, child, command, remaining


def registration(rpc: Rpc, target: Scope, url: str, thread: str | None = None) -> dict[str, Any]:
    params = {"serverName": target.instance, "detail": "toolsAndAuthOnly"}
    if thread:
        params["threadId"] = thread
    result = rpc.call("mcpServerStatus/list", params)
    servers = result["data"]
    require(
        isinstance(servers, list) and len(servers) == 1 and result.get("nextCursor") is None,
        "missing_or_ambiguous_server",
    )
    row = servers[0]
    require(
        row["name"] == target.instance
        and row.get("httpUrl") == url
        and row.get("httpOrigin") in (None, url.partition("/mcp")[0])
        and row.get("pluginId") is None
        and row.get("environmentId") is None
        and row["authStatus"] == "bearerToken"
        and row["resources"] == []
        and row["resourceTemplates"] == []
        and row.get("toolsError") is None
        and row.get("runtimeStatus") in (None, "connected"),
        "wrong_server_or_auth",
    )
    return row


def _status(rpc: Rpc, dash: Dash, url: str, thread: str | None = None) -> None:
    target = dash.target
    row = registration(rpc, target, url, thread)
    info = row.get("serverInfo")
    if info is not None:
        require(info["name"] == target.instance and info["version"] == "1.0.0", "wrong_instance")
    tools = row["tools"]
    expected = catalog(target)
    require(tools.keys() == expected.keys(), "wrong_tools")
    for name, spec in expected.items():
        require(
            tools[name]["name"] == name and exact(tools[name]["inputSchema"], spec["inputSchema"]),
            "wrong_tool_contract",
        )
    dash.check_identity()
    require(dash.observed.tools_listed, "missing_discovery")


def _prove(rpc: Rpc, dash: Dash, thread: str, report: Receipt) -> QueueTask:
    t = dash.target
    expected: QueueTask = {
        "task_id": t.task_id,
        "kind": "agent",
        "sentence": SENTENCE,
        "owner": t.principal,
        "account": t.account,
        "operation_id": t.operation_id,
        "version": 1,
        "state": "queued",
    }
    scope = {
        "contract_version": 1,
        "principal": t.principal,
        "account": t.account,
        "instance": t.instance,
        "operation_id": t.operation_id,
    }
    for step, tool in enumerate(SEQUENCE):
        with dash.allow(step):
            rpc.send(
                "mcpServer/tool/call",
                {
                    "threadId": thread,
                    "server": t.instance,
                    "tool": tool,
                    "arguments": arguments(t, tool),
                },
            )
            if tool == "add_task":
                report.add_sent = True
            result = rpc.result()
        require(
            result.get("isError") is False
            and result.get("content") == []
            and result.keys() <= {"content", "isError", "structuredContent", "_meta"}
            and result.get("_meta") in (None, {})
            and isinstance(result.get("structuredContent"), dict),
            "tool_error_or_ambiguous",
        )
        body = result["structuredContent"]
        dash.confirm(step, body)
        if step == 0:
            require(exact(body, {**scope, "tasks": []}), "existing_or_uncertain_task")
            report.preflight_absent = True
        elif step == 1:
            require(
                dash.observed.add_received
                and dash.observed.inserted
                and exact(body, {**scope, "created": True, "task": expected}),
                "unconfirmed_insert",
            )
        else:
            require(
                dash.observed.readback_received and exact(body, {**scope, "tasks": [expected]}),
                "readback_mismatch",
            )
    return expected


def initialize(rpc: Rpc, profile: Path) -> None:
    hello = rpc.call(
        "initialize",
        {
            "clientInfo": {"name": "dash_qualification", "version": "1"},
            "capabilities": {"explicitGatewayOauth": True},
        },
    )
    version = re.escape(CLIENTS["codex"][0])
    require(
        hello["codexHome"] == str(profile)
        and bool(re.search(rf"(?<![0-9.]){version}(?![0-9.])", hello["userAgent"])),
        "unexpected_native_profile",
    )
    rpc.initialized()
    account = rpc.call("account/read", {"refreshToken": False})
    require(
        isinstance(account["requiresOpenaiAuth"], bool)
        and account["account"] is None
        and account.get("userId") is None
        and account.get("workspaceRouting") is None,
        "account_interposition",
    )


def ephemeral_thread(rpc: Rpc, work: Path, report: Report) -> str:
    started = rpc.call("thread/start", {"ephemeral": True, "cwd": str(work)})
    thread = started["thread"]
    require(
        thread["ephemeral"] is True
        and thread.get("path") is None
        and thread["turns"] == []
        and thread["cwd"] == started["cwd"] == str(work)
        and thread["cliVersion"] == report.client_version
        and bool(
            re.fullmatch(
                r"[a-f0-9]{8}-[a-f0-9]{4}-7[a-f0-9]{3}-[a-f0-9]{4}-[a-f0-9]{12}", thread["id"]
            )
        ),
        "unexpected_thread",
    )
    return thread["id"]


def codex(
    rpc: Rpc, dash: Dash, url: str, profile: Path, work: Path, report: Receipt
) -> QueueTask | None:
    initialize(rpc, profile)
    _status(rpc, dash, url)
    report.tools = tuple(sorted(catalog(dash.target)))
    if dash.target.host_prove_task is not None:
        thread = ephemeral_thread(rpc, work, report)
        _status(rpc, dash, url, thread)
        return _prove(rpc, dash, thread, report)
    return None


def named_health(result: tuple[int, str, str], target: Scope, url: str) -> None:
    code, stdout, stderr = result
    text = (stdout + "\n" + stderr).casefold()
    if any(phrase in text for phrase in ("pending approval", "not trusted", "trust this")):
        raise Hold("native_approval", Evidence.PENDING)
    if any(phrase in text for phrase in ("authentication", "log in", "sign in", "account")):
        raise Hold("account_interposition")
    require(code == 0 and not stderr.strip(), "health_failed")
    lines = [line for line in stdout.splitlines() if line]
    if lines and lines[0] in ("Checking MCP server health...", "Checking MCP server health…"):
        lines = lines[1:]
    prefix = f"{target.instance}: {url} (HTTP) - "
    require(
        len(lines) == 1 and lines[0] in (prefix + "✓ Connected", prefix + "✔ Connected"),
        "unconfirmed_health",
    )


def claude(result: tuple[int, str, str], dash: Dash, url: str, report: Receipt) -> None:
    named_health(result, dash.target, url)
    report.cli_connected = True
    if not dash.observed.initialized and not dash.observed.refused:
        raise Hold("cli_only", Evidence.CONFIGURED)
    dash.check_identity()
    if dash.observed.tools_listed:
        report.tools = tuple(sorted(catalog(dash.target)))


def _configure(t: Scope, profile: Path, work: Path, url: str) -> None:
    suffix = "" if isinstance(t, ActualTarget) else "/" + t.operation_id
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/mcp" + suffix, url)
    require(bool(match and 1024 <= int(match[1]) <= 65535), "invalid_endpoint")
    if t.client == "codex":
        path = profile / "config.toml"
        text = (
            'cli_auth_credentials_store = "file"\n'
            'mcp_oauth_credentials_store = "file"\n'
            "check_for_update_on_startup = false\n"
            "[analytics]\nenabled = false\n[feedback]\nenabled = false\n"
            f'[mcp_servers.{t.instance}]\nurl = "{url}"\n'
            f'bearer_token_env_var = "{TOKEN_ENV}"\n'
        )
    else:
        path = profile / ".claude.json"
        server = {
            "type": "http",
            "url": url,
            "headers": {"Authorization": "Bearer ${" + TOKEN_ENV + "}"},
        }
        text = json.dumps({"projects": {str(work): {"mcpServers": {t.instance: server}}}})
    path.touch(mode=0o600, exist_ok=False)
    path.write_text(text)
    require(path.read_text() == text, "config_mismatch")


@dataclass(frozen=True)
class Client:
    exe: str
    scratch: Path
    work: Path
    profile: Path
    env: dict[str, str]
    deadline: float

    @contextmanager
    def app_server(self, instance: str, bearer: str) -> Iterator[Rpc]:
        args = [self.exe, "app-server", "--listen", "stdio://"]
        with child(args, self.work, {**self.env, TOKEN_ENV: bearer}, self.deadline, rpc=True) as p:
            assert p.stdin and p.stdout
            rpc = Rpc(p.stdout, p.stdin, self.deadline, instance)
            yield rpc
            rpc.finish()
            p.wait(timeout=remaining(self.deadline))
        require(p.returncode == 0, "native_shutdown")

    def mcp_list(self, bearer: str) -> tuple[int, str, str]:
        return command(
            [self.exe, "mcp", "list"], self.work, {**self.env, TOKEN_ENV: bearer}, self.deadline
        )


@contextmanager
def client(t: Scope, binary: Path, timeout: int, report: Report) -> Iterator[Client]:
    require(1 <= timeout <= 30, "invalid_timeout")
    require(binary.is_absolute() and binary.name == t.client and binary.is_file(), "invalid_binary")
    resolved = binary.resolve(strict=True)
    require(resolved.name == t.client, "unexpected_executable")
    exe = str(resolved)
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="dash-qualification-", dir="/tmp") as directory:
        scratch = Path(directory).resolve()
        home, work, profile = (scratch / name for name in ("home", "work", "profile"))
        for folder in (home, work, profile, scratch / "tmp", home / ".config"):
            folder.mkdir(mode=0o700)
        env = {
            "HOME": str(home),
            "TMPDIR": str(scratch / "tmp"),
            "PATH": "/usr/bin:/bin",
            "LANG": "en_US.UTF-8",
            "NO_COLOR": "1",
            "XDG_CONFIG_HOME": str(home / ".config"),
        }
        if t.client == "codex":
            env["CODEX_HOME"] = str(profile)
            pattern = r"codex-cli ([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})"
        else:
            env.update(
                CLAUDE_CONFIG_DIR=str(profile),
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                DISABLE_AUTOUPDATER="1",
                DISABLE_TELEMETRY="1",
                DISABLE_ERROR_REPORTING="1",
            )
            pattern = r"([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}) \(Claude Code\)"
        status, version, err = command([exe, "--version"], work, env, deadline)
        observed = re.fullmatch(pattern, version.strip())
        if status or err.strip() or not observed:
            raise Hold("unrecognized_version")
        report.client_version = observed[1]
        if observed[1] != CLIENTS[t.client][0]:
            raise Hold("unsupported_version", Evidence.UNSUPPORTED)
        yield Client(exe, scratch, work, profile, env, deadline)


def probe(t: Target, binary: Path, timeout: int, report: Receipt) -> None:
    with client(t, binary, timeout, report) as cli:
        dash = Dash(t, cli.scratch)
        report.server = dash.observed
        # Host readback is diagnostic until the native stream and fixture both close cleanly.
        task = None
        with listen(dash) as url:
            _configure(t, cli.profile, cli.work, url)
            report.configured = True
            if t.client == "codex":
                with cli.app_server(t.instance, dash.bearer) as rpc:
                    task = codex(rpc, dash, url, cli.profile, cli.work, report)
            else:
                claude(cli.mcp_list(dash.bearer), dash, url, report)
        remaining(cli.deadline)
        dash.check_identity()
    if t.host_prove_task is not None:
        require(task is not None, "unconfirmed_proof")
        report.owner_match, report.task = True, task
        report.evidence, report.reason = Evidence.QUEUED, "transport_only"
    elif report.tools:
        report.evidence, report.reason = Evidence.INVENTORY, "corroborated_tools"
    else:
        report.evidence, report.reason = Evidence.CONNECTION, "authenticated_initialize"
