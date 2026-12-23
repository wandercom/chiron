"""Opt-in ordinary Dash qualification. Only Codex can make a host-directed tool call."""

import hashlib
import io
import json
import re
from collections.abc import Buffer
from http.client import HTTPConnection, HTTPException, HTTPResponse
from pathlib import Path
from socket import socket
from typing import Any, cast

from . import (
    SENTENCE,
    ActualReceipt,
    ActualTarget,
    Evidence,
    Hold,
    OrdinaryTask,
    decode,
    exact,
    native,
    require,
)
from .backend import Endpoint, launch, node_binary, verified_bundle
from .transport import LIMIT, Rpc, remaining

TOOLS = (
    "ack",
    "add_task",
    "heartbeat",
    "list_tasks",
    "needs_attention",
    "post_update",
    "resolve",
    "update_task",
)


# Canonical b45 inputSchema byte lengths and SHA-256. Pin the entire object,
# including the constraints on optional fields we never send.
SCHEMAS = {
    "add_task": (1304, "87e511ec265be86a0d7848c10b60ba5c9bc0f6985724a52243c168352bbfe8ab"),
    "list_tasks": (1160, "57b14a493077b935141e28a2507e7e2e9c3c465001bb79e6f1483eea5e7c7173"),
}


def arguments(t: ActualTarget, tool: str) -> dict[str, Any]:
    """Construct only the two fixed v1 shapes. No intake, view, stream or caller identity."""
    if tool == "list_tasks":
        return {"contract_version": 1, "kind": "agent", "include_completed": True}
    require(tool == "add_task", "wrong_tool")
    # Enforce the pinned string constraints locally. No server-provided pattern is run.
    require(
        bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", t.task_id))
        and 1 <= len(SENTENCE) <= 500
        and bool(SENTENCE.strip())
        and 1 <= len(t.detail) <= 2000,
        "wrong_tool_arguments",
    )
    return {
        "contract_version": 1,
        "kind": "agent",
        "task_id": t.task_id,
        "sentence": SENTENCE,
        "detail": t.detail,
    }


def inventory_message(media: str, data: bytes) -> dict[str, Any]:
    """Decode one complete JSON response or exactly one b45 SSE message frame."""
    require(len(data) <= LIMIT, "output_limit")
    if media == "text/event-stream":
        frame = re.fullmatch(rb"event: message(\r?\n)data: (\{[^\r\n]*\})\1\1", data)
        if not frame:
            raise Hold("inventory_frame")
        data = frame[2]
    else:
        require(media == "application/json", "inventory_http")
    return decode(data)


class _DeadlineReader(io.RawIOBase):
    """Recompute the shared deadline on every underlying read, including headers."""

    def __init__(self, stream: socket, deadline: float):
        super().__init__()
        self.stream, self.deadline = stream, deadline
        self.raw = stream.makefile("rb", buffering=0)
        self.received = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer) -> int | None:
        self.stream.settimeout(remaining(self.deadline))
        count = self.raw.readinto(buffer)
        remaining(self.deadline)
        self.received += count or 0
        require(self.received <= 2 * LIMIT, "output_limit")
        return count

    def close(self) -> None:
        try:
            self.raw.close()
        finally:
            super().close()


_TOKEN = rb"[!#$%&'*+\-.^_`|~0-9A-Za-z]+"
_QUOTED = rb'"(?:[\t\x20-\x21\x23-\x5b\x5d-\x7e\x80-\xff]|\\[\t\x20-\x7e\x80-\xff])*"'
_CHUNK = re.compile(
    rb"([0-9a-fA-F]{1,16})(?:[ \t]*;[ \t]*"
    + _TOKEN + rb"(?:[ \t]*=[ \t]*(?:" + _TOKEN + rb"|" + _QUOTED + rb"))?)*"
)
_TRAILER = re.compile(_TOKEN + rb":[\t\x20-\x7e\x80-\xff]*")


def _chunked_body(stream: io.BufferedReader) -> bytes:
    body = bytearray()
    while True:
        line = stream.readline(8193)
        size = _CHUNK.fullmatch(line[:-2]) if line.endswith(b"\r\n") else None
        if size is None:
            raise Hold("inventory_length")
        length = int(size[1], 16)
        require(length <= LIMIT - len(body), "output_limit")
        if not length:
            while (line := stream.readline(8193)) != b"\r\n":
                require(
                    line.endswith(b"\r\n") and _TRAILER.fullmatch(line[:-2]) is not None,
                    "inventory_length",
                )
            return bytes(body)
        content = stream.read(length)
        require(len(content) == length and stream.read(2) == b"\r\n", "inventory_length")
        body.extend(content)


def host_inventory(endpoint: Endpoint, operation: str) -> dict[str, Any]:
    """Independent host observation for Claude. One authenticated POST, no redirect handler."""
    conn = HTTPConnection("127.0.0.1", endpoint.port, timeout=remaining(endpoint.deadline))
    class Response(HTTPResponse):
        def __init__(
            self,
            sock: socket,
            debuglevel: int = 0,
            method: str | None = None,
            url: str | None = None,
        ):
            super().__init__(sock, debuglevel, method, url)
            self.fp.close()
            self.fp = io.BufferedReader(_DeadlineReader(sock, endpoint.deadline))

    conn.response_class = Response
    request = {"jsonrpc": "2.0", "id": operation, "method": "tools/list", "params": {}}
    try:
        conn.connect()
        endpoint.verify()
        assert conn.sock
        stream = conn.sock
        stream.settimeout(remaining(endpoint.deadline))
        conn.request(
            "POST",
            "/mcp",
            json.dumps(request).encode(),
            {
                "Authorization": "Bearer " + endpoint.bearer,
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Connection": "close",
            },
        )
        with conn.getresponse() as response:
            media = re.fullmatch(
                r'(application/json|text/event-stream)(?:;[ \t]*charset=(?:utf-8|"utf-8"))?',
                (response.getheader("Content-Type") or "").lower(),
            )
            if media is None:
                raise Hold("inventory_http")
            require(
                response.status == 200
                and response.getheader("Location") is None
                and response.getheader("Content-Encoding") is None,
                "inventory_http",
            )
            length = response.getheader("Content-Length")
            encoding = response.getheader("Transfer-Encoding")
            require(
                (
                    length is None
                    or (length.isascii() and length.isdecimal() and int(length) <= LIMIT)
                )
                and (encoding is None or (length is None and encoding.lower() == "chunked")),
                "inventory_length",
            )
            # Use the same deadline-bound buffer as HTTPResponse's header parser.
            # Its stock chunk reader does not validate the payload's delimiters.
            if encoding is not None:
                data = _chunked_body(response.fp)
            else:
                data = response.fp.read(int(length) if length is not None else LIMIT + 1)
                require(len(data) <= LIMIT, "output_limit")
                require(length is None or len(data) == int(length), "inventory_length")
    except HTTPException:
        raise Hold("inventory_http") from None
    finally:
        conn.close()
    remaining(endpoint.deadline)
    endpoint.verify()
    msg = inventory_message(media[1], data)
    require(
        msg.keys() == {"jsonrpc", "id", "result"}
        and msg["jsonrpc"] == "2.0"
        and msg["id"] == operation
        and isinstance(msg["result"], dict)
        and msg["result"].keys() <= {"tools", "nextCursor", "_meta"}
        and msg["result"].get("nextCursor") is None,
        "inventory_rpc",
    )
    items = msg["result"]["tools"]
    require(isinstance(items, list) and len(items) == len(TOOLS), "wrong_tools")
    return {item["name"]: item for item in items}


def inventory(t: ActualTarget, tools: dict[str, Any]) -> None:
    require(isinstance(tools, dict) and tools.keys() == set(TOOLS), "wrong_tools")
    for name, spec in tools.items():
        require(isinstance(spec, dict) and spec.get("name") == name, "wrong_tool")
    for name, pin in SCHEMAS.items():
        schema = tools[name].get("inputSchema")
        require(isinstance(schema, dict), "wrong_tool_contract")
        data = json.dumps(schema, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        require((len(data), hashlib.sha256(data).hexdigest()) == pin, "wrong_tool_contract")
        arguments(t, name)


def structured(result: dict[str, Any], tool: str) -> dict[str, Any]:
    body = result.get("structuredContent")
    require(
        result.keys() <= {"isError", "structuredContent", "content", "_meta"}
        and result.get("isError") is False
        and result.get("_meta") in (None, {})
        and isinstance(body, dict)
        and (
            (tool == "list_tasks" and body.keys() == {"tasks"} and isinstance(body["tasks"], list))
            or (tool == "add_task" and body.keys() == {"task"} and isinstance(body["task"], dict))
        ),
        "tool_error_or_ambiguous",
    )
    content = result.get("content", [])
    require(isinstance(content, list) and len(content) <= 1, "ambiguous_content")
    if content:
        item = content[0]
        require(
            isinstance(item, dict)
            and item.keys() == {"type", "text"}
            and item["type"] == "text"
            and isinstance(item["text"], str)
            and exact(decode(item["text"].encode()), body),
            "ambiguous_content",
        )
    return result["structuredContent"]


def matching(body: dict[str, Any], t: ActualTarget) -> list[dict[str, Any]]:
    matches = []
    for row in body["tasks"]:
        require(
            isinstance(row, dict)
            and row.get("agent") == t.principal
            and row.get("kind") == "agent"
            and isinstance(row.get("task_id"), str)
            and bool(row["task_id"]),
            "uncertain_list",
        )
        if row["task_id"] == t.task_id:
            matches.append(row)
    return matches


def prove(
    rpc: Rpc, t: ActualTarget, endpoint: Endpoint, thread: str, report: ActualReceipt
) -> None:
    def call(tool: str) -> dict[str, Any]:
        endpoint.verify()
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
        endpoint.verify()
        return structured(result, tool)

    require(not matching(call("list_tasks"), t), "existing_or_uncertain_task")
    report.preflight_absent = True
    added = call("add_task")
    expected: OrdinaryTask = {
        "agent": t.principal,
        "task_id": t.task_id,
        "kind": "agent",
        "status": "queued",
        "version": 1,
        "sentence": SENTENCE,
        "detail": t.detail,
    }
    row = added["task"]
    require(exact({key: row.get(key) for key in expected}, expected), "add_mismatch")
    rows = matching(call("list_tasks"), t)
    require(len(rows) == 1 and exact(rows[0], row), "readback_mismatch")
    report.task = cast(OrdinaryTask, {key: rows[0][key] for key in expected})


def probe_actual(
    t: ActualTarget, binary: Path, timeout: int, report: ActualReceipt, bundle: Path, node: Path
) -> None:
    data = verified_bundle(bundle)
    executable = node_binary(node)
    with native.client(t, binary, timeout, report) as cli:
        with launch(t, cli, data, executable) as endpoint:
            native._configure(t, cli.profile, cli.work, endpoint.url)
            report.configured = True
            endpoint.verify()
            if t.client == "claude":
                native.named_health(cli.mcp_list(endpoint.bearer), t, endpoint.url)
                report.cli_connected = True
                endpoint.verify()
                inventory(t, host_inventory(endpoint, t.operation_id))
                report.source = "claude_mcp_list_and_host_tools_list"
                report.tools = TOOLS
            else:
                with cli.app_server(t.instance, endpoint.bearer) as rpc:
                    native.initialize(rpc, cli.profile)
                    row = native.registration(rpc, t, endpoint.url)
                    endpoint.verify()
                    inventory(t, row["tools"])
                    report.source = "codex_app_server"
                    report.tools = TOOLS
                    if t.host_prove_task is not None:
                        thread = native.ephemeral_thread(rpc, cli.work, report)
                        row = native.registration(rpc, t, endpoint.url, thread)
                        inventory(t, row["tools"])
                        prove(rpc, t, endpoint, thread, report)
        remaining(cli.deadline)
        if t.host_prove_task is not None:
            require(report.task is not None and report.add_sent, "unconfirmed_proof")
            report.owner_match = True
            report.evidence = Evidence.QUEUED
            report.reason = "queued_row_observed_for_operation_transport_only"
        else:
            report.evidence, report.reason = Evidence.INVENTORY, "ordinary_inventory"
