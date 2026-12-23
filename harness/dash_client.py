"""Named Dash MCP only. No discovery by model, proxy, redirects, shell or retry.

Only the service knows which tenant, instance and principal authenticated. Prove those
before touching a task, then use that exact session through CAS and list readback.
"""
from __future__ import annotations

import http.client
import json
import re
import secrets
import socket
import threading
import time
from contextlib import suppress
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from dash_policy import DashError, canonical, decode, digest, port
else:
    from harness.dash_policy import DashError, canonical, decode, digest, port

PROTOCOL = "2025-11-25"
MAX_BYTES = 256 * 1024
TIMEOUT = 8.0
IDENTITY_LIFETIME = 30


def _shutdown(wire: socket.socket) -> None:
    with suppress(OSError):
        wire.shutdown(socket.SHUT_RDWR)


def _post(number: int, headers: dict[str, str], data: bytes,
          deadline: float) -> tuple[int, str, str, bytes]:
    """Bound the entire exchange, including a peer trickling a byte per socket timeout."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    connection = http.client.HTTPConnection("127.0.0.1", number, timeout=remaining)
    try:
        connection.connect()
        if time.monotonic() >= deadline:
            raise TimeoutError
        timer = threading.Timer(max(0, deadline - time.monotonic()), _shutdown,
                                args=(connection.sock,))
        timer.start()
        try:
            connection.request("POST", "/mcp", data, headers)
            with connection.getresponse() as response:
                sessions = response.headers.get_all("Mcp-Session-Id", [])
                if sessions and (len(sessions) != 1 or not re.fullmatch(
                        r"[A-Za-z0-9._~-]{16,256}", sessions[0])):
                    raise ValueError("ambiguous MCP session")
                if (response.headers.defects
                        or len(response.headers.get_all("Content-Type", [])) > 1
                        or len(response.headers.get_all("Content-Length", [])) > 1
                        or ("Transfer-Encoding" in response.headers
                            and "Content-Length" in response.headers)):
                    raise ValueError("ambiguous MCP response")
                body = response.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES or response.length or time.monotonic() >= deadline:
                    raise ValueError("incomplete or excessive reply")
                return (response.status, response.headers.get_content_type(),
                        sessions[0] if sessions else "", body)
        finally:
            timer.cancel()
    finally:
        connection.close()


def _success(value: dict[str, Any]) -> None:
    if ({"error", "errors", "error_code", "code"} & value.keys()
            or value.get("isError", False) is not False
            or value.get("ok", True) is not True or value.get("success", True) is not True
            or value.get("status") in ("failed", "error", "denied")):
        raise DashError("Dash refused the request")
    version = value.get("contract_version", 1)
    if type(version) is not int or version != 1:
        raise DashError("unsupported Dash contract")


def _payload(result: dict[str, Any], *, identity: bool = False) -> dict[str, Any]:
    """Require machine-readable content. Conflicting copies cannot hide a refusal."""
    data = result.get("structuredContent")
    if "content" in result:
        parts = result["content"]
        if (not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict)
                or (identity and set(parts[0]) != {"type", "text"})
                or parts[0].get("type") != "text" or not isinstance(parts[0].get("text"), str)):
            raise DashError("ambiguous MCP content", "unknown")
        text = decode(parts[0]["text"].encode())
        _success(text)
        if "structuredContent" in result and json.dumps(text, sort_keys=True) != json.dumps(
                data, sort_keys=True):
            raise DashError("conflicting MCP content", "unknown")
        data = text
    if not isinstance(data, dict):
        raise DashError("missing Dash result", "unknown")
    _success(data)
    return data


def _matches(row: dict[str, Any], names: tuple[str, ...], expected: str) -> bool:
    fields = [row[key] for key in names if key in row]
    return bool(fields) and all(field == expected for field in fields)


class Dash:
    """One bounded session for one controller-selected task. Never replay a mutation."""

    def __init__(self, endpoint: str, token: str, binding: dict[str, Any], creation: dict[str, Any],
                 expires_at: int):
        self.number = port(endpoint)
        self._authorization = "Bearer " + token
        self._session = ""
        self._used = False
        self._grant_expiry = expires_at
        self._identity_expiry = 0
        self.identity_deadline = 0.0
        self.principal = binding["principal"]
        self.scope = {key: binding[key] for key in ("tenant", "instance", "principal")}
        self.scope.update(agent=self.principal, agent_id=self.principal)
        self.creation = creation
        self.deadline = time.monotonic() + min(TIMEOUT, expires_at - time.time())

    def _rpc(self, method: str, params: dict[str, Any], *, proof_id: str = "") -> dict[str, Any]:
        if method == "tools/call":
            if proof_id:
                if params != {"name": "admission_identity", "arguments": {"contract_version": 1}}:
                    raise DashError("unsupported identity request")
            else:
                if params.get("name") not in ("add_task", "update_task", "list_tasks"):
                    raise DashError("unsupported Dash tool")
                self.require_identity()
        elif method not in ("initialize", "notifications/initialized"):
            raise DashError("unsupported Dash method")
        headers = {
            "Authorization": self._authorization,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
        }
        if method != "initialize":
            if not self._session:
                raise DashError("unbound Dash MCP session")
            headers["Mcp-Session-Id"] = self._session
        elif self._session:
            raise DashError("cannot reinitialize a Dash session")
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        notify = method == "notifications/initialized"
        if not notify:
            message["id"] = proof_id or secrets.token_hex(16)
        status, media, session, body = _post(
            self.number, headers, json.dumps(message).encode(), self.deadline)
        if status in (401, 403):
            raise DashError("Dash authentication refused")
        if method == "initialize":
            if not session:
                raise DashError("Dash requires an authenticated MCP session")
            self._session = session
        elif session and session != self._session:
            raise DashError("changed MCP session", "unknown")
        if notify and status in (200, 202, 204) and not body.strip():
            return {}
        if notify or status != 200:
            raise DashError("unexpected Dash HTTP response", "unknown")
        if media == "text/event-stream":
            # An error event that happens to contain success-shaped JSON is a refusal.
            frame = re.fullmatch(rb"(?:event: ?message\r?\n)?data: ?([^\r\n]+)\r?\n\r?\n", body)
            if frame is None:
                raise DashError("ambiguous Dash event stream", "unknown")
            body = frame[1]
        elif media != "application/json":
            raise DashError("unsupported Dash response", "unknown")
        envelope = decode(body)
        if (envelope.get("jsonrpc") != "2.0" or envelope.get("id") != message["id"]
                or "method" in envelope
                or (proof_id and set(envelope) != {"jsonrpc", "id", "result"})):
            raise DashError("unmatched Dash RPC reply", "unknown")
        _success(envelope)
        result = envelope.get("result")
        if not isinstance(result, dict):
            raise DashError("missing MCP result", "unknown")
        _success(result)
        return result

    def identify(self) -> dict[str, Any]:
        """Read-only admission_identity v1. No expected identity is sent to the service.

        The server binds a fresh session to the authenticated scope and checks that
        binding on every mutation. A correlated receipt cannot be reused on a new session.
        """
        try:
            hello = self._rpc("initialize", {
                "protocolVersion": PROTOCOL, "capabilities": {},
                "clientInfo": {"name": "factory-resident", "version": "1"},
            })
            caps = hello.get("capabilities")
            if (hello.get("protocolVersion") != PROTOCOL or not isinstance(caps, dict)
                    or not isinstance(caps.get("tools"), dict)):
                raise ValueError
            self._rpc("notifications/initialized", {})
            proof_id = secrets.token_hex(16)
            requested = int(time.time())
            result = self._rpc("tools/call", {
                "name": "admission_identity", "arguments": {"contract_version": 1},
            }, proof_id=proof_id)
            if ("structuredContent" not in result
                    or set(result) - {"structuredContent", "content", "isError"}):
                raise ValueError
            proof = _payload(result, identity=True)
            issued, expires = proof.get("issued_at"), proof.get("expires_at")
            now = time.time()
            if (type(issued) is not int or type(expires) is not int
                    or not requested <= issued <= now < expires <= issued + IDENTITY_LIFETIME):
                raise ValueError
            expected = {
                "contract_version": 1, "authenticated": True,
                "tenant": self.scope["tenant"], "instance": self.scope["instance"],
                "principal": self.principal, "issued_at": issued, "expires_at": expires,
                "binding_sha256": digest(self._session.encode("ascii") + b"\0" + proof_id.encode()),
            }
            # Exact fields and JSON types, including true versus 1. No aliases or defaults.
            if canonical(proof) != canonical(expected):
                raise ValueError
            self._identity_expiry = min(expires, self._grant_expiry)
            self.identity_deadline = time.monotonic() + (self._identity_expiry - now)
            self.deadline = min(self.deadline, self.identity_deadline)
            self.require_identity()
            return {"identity_sha256": digest(canonical(proof)),
                    "identity_issued_at": issued, "identity_expires_at": expires}
        except (OSError, ValueError, http.client.HTTPException, RecursionError, OverflowError):
            # No task call was attempted. Never forward a service error or session identifier.
            raise DashError("admission_identity proof unavailable or invalid") from None

    def require_identity(self) -> None:
        if (not self._session or time.monotonic() >= min(self.identity_deadline, self.deadline)
                or time.time() >= self._identity_expiry):
            raise DashError("missing or expired admission_identity proof")

    def _call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        data = _payload(self._rpc("tools/call", {"name": name, "arguments": arguments}))
        self.require_identity()
        self._scope(data)
        return data

    def _scope(self, data: dict[str, Any]) -> None:
        if any(k in data and data[k] != v for k, v in self.scope.items()):
            raise DashError("unexpected Dash instance or principal")

    def _row(self, row: Any, status: str) -> int:
        if not isinstance(row, dict):
            raise DashError("missing Dash task", "unknown")
        _success(row)
        self._scope(row)
        version = row.get("version")
        if (not _matches(row, ("agent", "agent_id"), self.principal)
                or not _matches(row, ("task_id", "id"), self.creation["task_id"])
                or row.get("kind") != "agent" or row.get("sentence") != self.creation["sentence"]
                or type(version) is not int or not 0 < version < 2**53):
            raise DashError("Dash task identity, creation fields or version mismatch")
        if row.get("status") != status:
            raise DashError(f"expected a {status} Dash task")
        return version

    def verify(self, *, previous: int = 0, claim: bool) -> int:
        """A fresh transition must advance exactly one version. A later check only reads."""
        self.require_identity()
        if self._used:
            raise DashError("Dash session already spent")
        self._used = True
        try:
            task_id = self.creation["task_id"]
            version = previous
            if claim:
                added = self._call("add_task", self.creation)
                queued = self._row(added.get("task"), "queued")
                if queued <= previous or queued == 2**53 - 1:
                    raise DashError("stale or exhausted queued version")
                updated = self._call("update_task", {
                    "contract_version": 1, "task_id": task_id, "expected_version": queued,
                    "status": "in_progress",
                })
                version = self._row(updated.get("task"), "in_progress")
                if version != queued + 1:
                    raise DashError("unexpected Dash transition version", "unknown")
            listing = self._call("list_tasks", {
                "contract_version": 1, "kind": "agent", "include_completed": True,
            })
            rows = listing.get("tasks")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise DashError("invalid Dash list readback", "unknown")
            for row in rows:
                self._scope(row)
            found = [row for row in rows if task_id in (row.get("task_id"), row.get("id"))]
            if len(found) != 1 or self._row(found[0], "in_progress") != version:
                raise DashError("missing, duplicate or stale Dash readback", "unknown")
            return version
        except DashError:
            raise
        except (OSError, ValueError, http.client.HTTPException, RecursionError, OverflowError):
            raise DashError("Dash unavailable or malformed reply", "unknown") from None
