"""Private streamable HTTP MCP fixture. The host owns the listener and the entire queue."""

import io
import json
import secrets
import socket
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import TCPServer
from typing import Any

from . import ACCOUNTS, SENTENCE, Hold, Observation, Target, decode, exact, require

BASE = {"contract_version": 1, "kind": "agent"}
SEQUENCE = ("list_tasks", "add_task", "list_tasks")
PROTOCOLS = ("2025-03-26", "2025-06-18", "2025-11-25")
MAX_BODY = 65536


def arguments(target: Target, tool: str) -> dict[str, Any]:
    if tool == "list_tasks":
        return BASE.copy()
    require(tool == "add_task", "unknown_tool")
    return {**BASE, "task_id": target.task_id, "sentence": SENTENCE}


def catalog(target: Target) -> dict[str, Any]:
    """Even the advertised write schema admits only the single synthetic task."""
    tools = {}
    for name in ("list_tasks", "add_task"):
        fields = {
            key: {"type": "integer" if type(value) is int else "string", "const": value}
            for key, value in arguments(target, name).items()
        }
        tools[name] = {
            "name": name,
            "inputSchema": {
                "type": "object",
                "properties": fields,
                "required": list(fields),
                "additionalProperties": False,
            },
        }
    return tools


class Dash:
    """A one-operation witness. Even a valid bearer cannot arm a write over HTTP."""

    def __init__(self, target: Target, scratch: Path):
        self.target = target
        self.observed = Observation()
        self._bearers = {user: secrets.token_urlsafe(32) for user in ACCOUNTS}
        self._sessions: dict[str, str] = {}
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._armed = False
        self._step = 0
        self._reply: str | None = None
        self._db = scratch / "queue.sqlite"
        if target.host_prove_task is None:
            return
        self._db.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(self._db)) as db:
            db.execute(
                "CREATE TABLE tasks (task_id TEXT PRIMARY KEY, kind, sentence, owner, "
                "account, operation_id, version INTEGER, state)"
            )

    @property
    def bearer(self) -> str:
        return self._bearers[self.target.principal]

    def close(self) -> None:
        self._closed.set()

    def check_identity(self) -> None:
        o = self.observed
        require(not o.refused, "fixture_refused")
        require(
            o.initialized
            and o.instance == self.target.instance
            and o.principal == self.target.principal
            and o.account == self.target.account,
            "uncorroborated_identity",
        )

    @contextmanager
    def allow(self, step: int) -> Iterator[None]:
        """Authorize one specific call until its RPC returns or is interrupted."""
        with self._lock:
            self.check_identity()
            require(not self._closed.is_set(), "fixture_closed")
            require(self.target.host_prove_task is not None, "read_only")
            require(self.observed.tools_listed, "missing_discovery")
            require(
                not self._armed and self._reply is None and step == self._step < len(SEQUENCE),
                "unexpected_call",
            )
            self._armed = True
        try:
            yield
        finally:
            with self._lock:
                self._armed = False

    def confirm(self, step: int, body: dict[str, Any]) -> None:
        with self._lock:
            self.check_identity()
            require(self._step == step + 1, "unwitnessed_response")
            require(self._reply == json.dumps(body, sort_keys=True), "witness_mismatch")
            self._reply = None

    def _queue(self, principal: str, params: dict[str, Any]) -> dict[str, Any]:
        require(self._armed and self._step < len(SEQUENCE), "not_armed")
        self._armed = False
        tool = SEQUENCE[self._step]
        args = arguments(self.target, tool)
        require(params.get("name") == tool and exact(params.get("arguments"), args), "scope")
        require(params.keys() <= {"name", "arguments", "_meta"}, "extra_parameter")
        account = ACCOUNTS[principal]
        scope = {
            "contract_version": 1,
            "principal": principal,
            "account": account,
            "instance": self.target.instance,
            "operation_id": self.target.operation_id,
        }
        # A new connection for every request makes post-commit readback meaningful.
        with closing(sqlite3.connect(self._db, timeout=0.2)) as db:
            db.row_factory = sqlite3.Row
            if tool == "add_task":
                self.observed.add_received = True
                db.execute(
                    "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, 1, 'queued')",
                    (
                        args["task_id"],
                        args["kind"],
                        args["sentence"],
                        principal,
                        account,
                        self.target.operation_id,
                    ),
                )
                require(not self._closed.is_set(), "fixture_closed")
                db.commit()
                self.observed.inserted = True
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM tasks WHERE owner=? AND account=? AND kind='agent' LIMIT 2",
                    (principal, account),
                )
            ]
        if tool == "add_task":
            require(len(rows) == 1, "ambiguous_insert")
            scope.update(created=True, task=rows[0])
        else:
            scope["tasks"] = rows
            if self._step == 2:
                self.observed.readback_received = True
        self._step += 1
        self._reply = json.dumps(scope, sort_keys=True)
        return {"content": [], "isError": False, "structuredContent": scope}

    def post(self, auth: str, session: str, data: bytes) -> tuple[int, str, dict[str, Any] | None]:
        """Authenticate every message, including discovery and both sides of a write."""
        with self._lock:
            if self._closed.is_set():
                return 403, "", None
            try:
                principal = next(
                    (
                        p
                        for p, value in self._bearers.items()
                        if secrets.compare_digest(auth, "Bearer " + value)
                    ),
                    None,
                )
                if principal is None:
                    raise Hold("unauthorized")
                require(not self.observed.refused and principal == self.target.principal, "scope")
                require(0 < len(data) <= MAX_BODY, "invalid_rpc")
                msg = decode(data)
                require(msg.keys() <= {"jsonrpc", "id", "method", "params"}, "invalid_rpc")
                method, params = msg["method"], msg.get("params", {})
                require(msg["jsonrpc"] == "2.0" and isinstance(params, dict), "invalid_rpc")
                if method == "notifications/initialized":
                    require(
                        "id" not in msg and self._sessions.get(session) == "new", "invalid_session"
                    )
                    self._sessions[session] = "ready"
                    self.observed.initialized = True
                    return 202, session, None
                require(type(msg["id"]) in (str, int), "invalid_id")
                if method == "server/discover":
                    # Claude probes for this extension before initializing. Report it as
                    # unsupported without starting a session or recording identity evidence.
                    require(
                        self.target.client == "claude"
                        and self.target.host_prove_task is None
                        and session == ""
                        and not self._sessions
                        and 0 < len(str(msg["id"])) <= 128,
                        "invalid_discovery",
                    )
                    error = {"code": -32601, "message": "Method not found"}
                    return 200, "", {"jsonrpc": "2.0", "id": msg["id"], "error": error}
                result: dict[str, Any]
                if method == "initialize":
                    version = params["protocolVersion"]
                    require(not session and version in PROTOCOLS, "unsupported_protocol")
                    require(self.observed.protocol_version in (None, version), "protocol_changed")
                    require(len(self._sessions) < 8, "too_many_sessions")
                    session = secrets.token_hex(16)
                    self._sessions[session] = "new"
                    self.observed.principal = principal
                    self.observed.account = ACCOUNTS[principal]
                    self.observed.initialize_received = True
                    self.observed.instance = self.target.instance
                    self.observed.protocol_version = version
                    result = {
                        "protocolVersion": version,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": self.target.instance, "version": "1.0.0"},
                    }
                else:
                    require(self._sessions.get(session) in ("ready", "listed"), "invalid_session")
                    if method == "tools/list":
                        require(params.get("cursor") is None, "unexpected_page")
                        self._sessions[session] = "listed"
                        self.observed.tools_listed = True
                        result = {"tools": list(catalog(self.target).values())}
                    elif method == "tools/call":
                        require(self._sessions[session] == "listed", "missing_discovery")
                        result = self._queue(principal, params)
                    elif method == "ping":
                        result = {}
                    else:
                        raise Hold("unsupported_method")
                return 200, session, {"jsonrpc": "2.0", "id": msg["id"], "result": result}
            except (Hold, KeyError, TypeError, ValueError, RecursionError, sqlite3.Error):
                self.observed.refused = True
                self._armed = False
                return 403, "", None


class _RequestInput(io.RawIOBase):
    """Refresh the socket timeout from one absolute deadline, not elapsed inactivity."""

    def __init__(self, connection: socket.socket, deadline: float):
        super().__init__()
        self.connection = connection
        self.deadline = deadline

    def require_time(self) -> None:
        budget = self.deadline - time.monotonic()
        if budget <= 0:
            raise TimeoutError("fixture request lifetime elapsed")
        self.connection.settimeout(budget)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        self.require_time()
        return self.connection.recv_into(buffer)


def handler_for(dash: Dash, host: str) -> type[BaseHTTPRequestHandler]:
    path = "/mcp/" + dash.target.operation_id

    class Handler(BaseHTTPRequestHandler):
        timeout = 1.0

        def setup(self) -> None:
            deadline = time.monotonic() + self.timeout
            super().setup()
            self.rfile.close()
            self.input = _RequestInput(self.connection, deadline)
            self.rfile = io.BufferedReader(self.input)

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(405)
            self.send_header("Allow", "POST")
            self.end_headers()

        do_DELETE = do_GET

        def do_POST(self) -> None:
            size = self.headers.get("Content-Length", "")
            version = self.headers.get("MCP-Protocol-Version")
            if (
                # self.path collapses a leading double slash. Check the actual request target.
                self.requestline.split()[1] != path
                or self.headers.get_all("Host") != [host]
                or self.headers.get("Mcp-Session-Id") == ""
                or self.headers.get_content_type() != "application/json"
                or (
                    version
                    and dash.observed.protocol_version
                    and version != dash.observed.protocol_version
                )
                or "Transfer-Encoding" in self.headers
                or "Origin" in self.headers
                or any(
                    len(self.headers.get_all(k, [])) > 1
                    for k in (
                        "Authorization",
                        "Mcp-Session-Id",
                        "Content-Length",
                        "Content-Type",
                        "MCP-Protocol-Version",
                    )
                )
                or not (size.isascii() and size.isdecimal() and 0 < len(size) <= 5)
                or not 0 < int(size) <= MAX_BODY
            ):
                self.send_error(400)
                return
            body = self.rfile.read(int(size))
            if len(body) != int(size):
                self.send_error(400)
                return
            self.input.require_time()
            status, session, obj = dash.post(
                self.headers.get("Authorization", ""),
                self.headers.get("Mcp-Session-Id", ""),
                body,
            )
            self.input.require_time()
            body = json.dumps(obj).encode() if obj is not None else b""
            self.send_response(status)
            if session:
                self.send_header("Mcp-Session-Id", session)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


@contextmanager
def listen(dash: Dash) -> Iterator[str]:
    """No caller URL, redirects, alternate listener or operational store."""

    done = threading.Event()
    sockets = threading.Lock()
    active: set[socket.socket] = set()

    class Server(TCPServer):
        def get_request(self) -> tuple[socket.socket, Any]:
            conn, address = super().get_request()
            with sockets:
                if done.is_set():
                    conn.close()
                    raise OSError("fixture listener closed")
                active.add(conn)
            return conn, address

        def close_request(self, request: socket.socket | tuple[bytes, socket.socket]) -> None:
            with sockets:
                if isinstance(request, socket.socket):
                    active.discard(request)
                super().close_request(request)

        def handle_error(self, request: Any, client_address: Any) -> None:
            if not done.is_set():
                dash.observed.refused = True

    def serve() -> None:
        while not done.is_set():
            server.handle_request()

    try:
        server = Server(("127.0.0.1", 0), BaseHTTPRequestHandler)
    except OSError:
        raise Hold("loopback_unavailable") from None
    with server:
        host = f"127.0.0.1:{server.server_address[1]}"
        server.RequestHandlerClass = handler_for(dash, host)
        server.timeout = 0.03
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield f"http://{host}/mcp/{dash.target.operation_id}"
        finally:
            # Revoke admission and interrupt every accepted socket before waiting. A
            # partial request cannot complete in the background after the host leaves.
            dash.close()
            done.set()
            with sockets:
                for conn in active:
                    with suppress(OSError):
                        conn.shutdown(socket.SHUT_RDWR)
                    conn.close()
            thread.join(timeout=1.2)
            require(not thread.is_alive(), "fixture_timeout")
