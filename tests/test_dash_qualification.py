"""Coder-authored controls, explicitly requested. These are not independent acceptance.

Do not relax the authorization or receipt invariants casually. A false positive can mistake
an unapproved write, another account's task or an old queue row for a new owner receipt.
The native side here is scripted. HTTP handling, bearer checks, SQL and RPC framing are real.
"""

import io
import json
import os
import socket
import sqlite3
import sys
import tempfile
import time
import tomllib
import unittest
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import asdict
from http.client import HTTPResponse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.dash_qualification import (
    TOKEN_ENV,
    Evidence,
    Hold,
    Observation,
    Receipt,
    Target,
    fixture,
    native,
)
from scripts.dash_qualification.__main__ import qualify
from scripts.dash_qualification.fixture import Dash, handler_for
from scripts.dash_qualification.transport import Rpc, command

NAME = "dash-test-01"
TASK = "dash-test-01-test-alice"
THREAD = "00000000-0000-7000-8000-000000000001"
HOST = "127.0.0.1:49153"
BASE = {"contract_version": 1, "kind": "agent"}
DISCOVER = {"jsonrpc": "2.0", "id": 0, "method": "server/discover"}


class Wire:
    """Exercise the actual HTTP handler over a private socket pair. No TCP or native client."""

    def __init__(self, dash):
        self.dash = dash
        self.bearer = dash.bearer
        self.session = ""
        self.path = f"/mcp/{dash.target.operation_id}"
        self.url = f"http://{HOST}{self.path}"
        self.calls = []

    def post(self, method, params, *, path=None, host=HOST, extra=""):
        self.calls.append((method, params))
        data = {"jsonrpc": "2.0", "method": method, "params": params}
        if method != "notifications/initialized":
            data["id"] = len(self.calls)
        status, reply = self.request(data, path=path, host=host, extra=extra)
        return status, reply["result"] if reply is not None else None

    def request(self, data, *, path=None, host=HOST, extra=""):
        body = json.dumps(data).encode()
        headers = (
            f"POST {path or self.path} HTTP/1.1\r\nHost: {host}\r\n"
            f"Authorization: Bearer {self.bearer}\r\n{extra}"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        )
        if self.session:
            headers += f"Mcp-Session-Id: {self.session}\r\n"
        client, server = socket.socketpair()
        with client, server:
            client.settimeout(1)
            client.sendall(headers.encode() + b"\r\n" + body)
            handler_for(self.dash, HOST)(server, ("127.0.0.1", 1), None)
            with HTTPResponse(client) as reply:
                reply.begin()
                if reply.status != 200:
                    return reply.status, None
                self.session = reply.getheader("Mcp-Session-Id")
                return 200, json.loads(reply.read())

    def discover(self, *, list_tools=True):
        status, _ = self.post("initialize", {"protocolVersion": "2025-11-25"})
        if status != 200:
            return {}
        self.post("notifications/initialized", {})
        if not list_tools:
            return {}
        _, result = self.post("tools/list", {})
        return {tool["name"]: tool for tool in result["tools"]}


class Script:
    """Substitute only the client and listener for the product-level controls."""

    def __init__(self, root, fault=""):
        self.root, self.fault = root, fault
        self.requests, self.argv = [], []
        self.send = Rpc._send
        self.shutdown_output = b""

    @contextmanager
    def listen(self, dash):
        self.wire = Wire(dash)
        self.db = dash._db
        if self.fault == "existing":
            with closing(sqlite3.connect(self.db)) as db:
                db.execute(
                    "INSERT INTO tasks VALUES "
                    "(?, 'agent', ?, 'test-alice', 'account-a', 'old', 1, 'queued')",
                    (TASK, "Synthetic Dash queue transport check."),
                )
                db.commit()
        yield self.wire.url

    def capture(self, argv, work, env):
        self.argv.append(argv)
        self.work, self.env = work, env.copy()
        self.profile = Path(env.get("CODEX_HOME") or env["CLAUDE_CONFIG_DIR"])
        filename = "config.toml" if "CODEX_HOME" in env else ".claude.json"
        self.config = (self.profile / filename).read_text()
        self.db_created = self.db.exists()

    def command(self, argv, work, env, deadline):
        if argv[1:] == ["--version"]:
            assert TOKEN_ENV not in env
            if self.fault == "unsupported":
                return 0, "codex-cli 0.180.0", ""
            if "CODEX_HOME" in env:
                return 0, "codex-cli 0.179.0\n", ""
            return 0, "2.1.352 (Claude Code)\n", ""
        self.capture(argv, work, env)
        if self.fault in ("native_health", "discover_only"):
            self.discovery = self.wire.request(DISCOVER)
            self.discovery_session = self.wire.session
            self.before_initialize = asdict(self.wire.dash.observed)
            if self.fault == "native_health":
                self.wire.discover()
            line = f"{NAME}: {self.wire.url} (HTTP) - ✔ Connected"
            return 0, f"Checking MCP server health…\n\n{line}\n", ""
        line = f"{NAME}: {self.wire.url} (HTTP) - ✓ Connected"
        if self.fault == "diagnostic":
            return 1, line, self.wire.bearer
        if self.fault == "pending":
            return 0, line.replace("✓ Connected", "⏸ Pending approval"), ""
        if self.fault == "wrong_name":
            return 0, line.replace(NAME, NAME + "2"), ""
        if self.fault != "cli_only":
            self.wire.discover(list_tools=self.fault != "initialize_only")
        if self.fault == "duplicate":
            return 0, line + "\n" + line, ""
        return 0, "Checking MCP server health...\n\n" + line + "\n", ""

    @contextmanager
    def child(self, argv, work, env, deadline, *, rpc):
        self.capture(argv, work, env)
        in_read, in_write = os.pipe()
        out_read, out_write = os.pipe()
        with (
            os.fdopen(in_read, "rb", buffering=0) as peer_in,
            os.fdopen(in_write, "wb", buffering=0) as stdin,
            os.fdopen(out_read, "rb", buffering=0) as stdout,
            os.fdopen(out_write, "wb", buffering=0) as peer_out,
        ):
            self.peer_in, self.peer_out = peer_in, peer_out

            def close_stdin():
                if stdin.closed:
                    return
                stdin.close()
                self.shutdown_input = peer_in.read()
                peer_out.write(self.shutdown_output)
                peer_out.close()

            writer = SimpleNamespace(fileno=stdin.fileno, close=close_stdin)
            try:
                yield SimpleNamespace(stdin=writer, stdout=stdout, returncode=0, wait=lambda **_: 0)
            finally:
                close_stdin()

    def exchange(self, transport, data):
        self.send(transport, data)
        request = json.loads(self.peer_in.readline(4096))
        self.requests.append(request)
        method, params = request["method"], request["params"]
        if method == "initialized":
            return
        if method == "initialize":
            result = {"codexHome": str(self.profile), "userAgent": "fixture/0.179.0"}
        elif method == "account/read":
            result = {
                "account": {} if self.fault == "account" else None,
                "requiresOpenaiAuth": True,
            }
        elif method == "thread/start":
            result = {
                "cwd": str(self.work),
                "thread": {
                    "cwd": str(self.work),
                    "id": THREAD,
                    "ephemeral": self.fault != "persistent",
                    "turns": [],
                    "cliVersion": "0.179.0",
                },
            }
        elif method == "mcpServerStatus/list":
            if not self.wire.session:
                self.tools = self.wire.discover()
            row = {
                "name": NAME,
                "httpUrl": self.wire.url,
                "authStatus": "bearerToken",
                "tools": self.tools,
                "resources": [],
                "resourceTemplates": [],
            }
            if self.fault == "wrong_name":
                row["name"] += "-other"
            if self.fault == "redirect":
                row["httpUrl"] += "/other"
            if self.fault == "auth":
                row["authStatus"] = "oAuth"
            if self.fault == "extra_tool":
                self.tools["unrequested"] = self.tools["list_tasks"]
            if self.fault == "resource":
                row["resources"] = [{"name": "unexpected"}]
            if self.fault == "contract":
                self.tools["add_task"]["inputSchema"]["additionalProperties"] = True
            if self.fault == "thread_scope" and "threadId" in params:
                row["environmentId"] = "another"
            result = {"data": [row]}
        elif method == "mcpServer/tool/call":
            result = self.tool(params)
            if params["tool"] == "add_task" and self.fault == "ambiguous":
                # The send completed and SQLite committed, but the response never arrives.
                transport.deadline = time.monotonic() + 0.01
                return
        else:
            raise AssertionError("Unexpected native operation")
        reply = {"id": request["id"], "result": result}
        if self.fault == "diagnostic":
            reply["error"] = {"code": -1, "message": self.wire.bearer}
        if self.fault == "stale_id":
            reply["id"] -= 1
        if self.fault == "pending" and method == "thread/start":
            reply = {"id": 9, "method": "mcpServer/elicitation/request", "params": {}}
        msg = json.dumps(reply) + "\n"
        if self.fault == "duplicate_reply":
            msg += msg
        if self.fault == "duplicate_field":
            msg = '{"id":1,"id":1,"result":{}}\n'
        if self.fault == "late_account" and method == "mcpServer/tool/call":
            msg += '{"method":"account/updated","params":{}}\n'
        self.peer_out.write(msg.encode())

    def tool(self, params):
        adding = params["tool"] == "add_task"
        reading = not adding and self.wire.dash.observed.inserted
        if adding and self.fault == "model_claim":
            return {"content": [{"type": "text", "text": "created"}], "isError": False}
        if adding and self.fault == "race":
            with closing(sqlite3.connect(self.db)) as db:
                db.execute(
                    "INSERT INTO tasks VALUES "
                    "(?, 'agent', ?, 'test-alice', 'account-a', 'other', 1, 'queued')",
                    (TASK, params["arguments"]["sentence"]),
                )
                db.commit()
        if reading and self.fault in ("version", "state", "owner", "account_id", "task_id"):
            change = {
                "version": "version=2",
                "state": "state='done'",
                "owner": "owner='test-bob'",
                "account_id": "account='account-b'",
                "task_id": "task_id='other'",
            }[self.fault]
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("UPDATE tasks SET " + change)
                db.commit()
        _, result = self.wire.post(
            "tools/call", {"name": params["tool"], "arguments": params["arguments"]}
        )
        if adding and self.fault == "tool_error":
            result["isError"] = True
        if adding and self.fault == "ambiguous_metadata":
            result["_meta"] = {"error": "contradiction"}
        if reading and self.fault == "stale":
            result["structuredContent"]["operation_id"] = "old"
        if reading and self.fault == "bool_version":
            result["structuredContent"]["tasks"][0]["version"] = True
        if reading and self.fault == "echo":
            result["structuredContent"]["tasks"].append({})
        return result

    def run(self, client="codex", *, proof=False, principal="test-alice"):
        binary = self.root / client
        binary.touch()
        args = [
            "--client",
            client,
            "--native",
            str(binary),
            "--disposable",
            NAME,
            "--principal",
            principal,
        ]
        if proof:
            args.extend(["--host-prove-task", f"{NAME}-{principal}"])
        with (
            patch.object(native, "listen", self.listen),
            patch.object(native, "command", self.command),
            patch.object(native, "child", self.child),
            patch.object(Rpc, "_send", autospec=True, side_effect=self.exchange),
        ):
            return qualify(args)


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))).resolve()

    def test_capabilities_never_launch(self):
        with patch.object(native, "command", side_effect=AssertionError):
            for client in ("codex", "claude", "cursor", "grok", "agy", "muse"):
                report = qualify(["--client", client])
                self.assertEqual(report.evidence, Evidence.CAPABILITY)
                self.assertIsNone(report.client_version)
                self.assertFalse(report.configured)
            for client in ("gemini", "duet", "slack-grokbot", "other"):
                self.assertEqual(qualify(["--client", client]).evidence, Evidence.UNSUPPORTED)

    def test_refuse_unbound_write_foreign_endpoint_profile_and_capability_escalation(self):
        binary = self.root / "codex"
        binary.touch()
        native_args = ["--client", "codex", "--native", str(binary)]
        scope = [*native_args, "--disposable", NAME, "--principal", "test-alice"]
        with patch.object(native, "command", side_effect=AssertionError):
            for args in (
                [*native_args, "--host-prove-task", TASK],
                [*scope, "--host-prove-task", TASK + "-other"],
                [*scope, "--client", "codex"],
                [*scope, "--url", "http://127.0.0.1:9999/mcp"],
                [*scope, "--profile", "/tmp"],
                [*scope, "--approve-all"],
                [*scope, "--bearer", "private-canary"],
                [*scope, "--timeout", "31"],
                [*scope, "--timeout", "0"],
                [*native_args, "--disposable", "live", "--principal", "test-alice"],
                [*native_args, "--disposable", NAME, "--principal", "operator"],
                ["--client", "claude", *scope[2:], "--host-prove-task", TASK],
                ["--client", "cursor", *scope[2:]],
            ):
                report = qualify(args)
                self.assertIn(report.evidence, (Evidence.HELD, Evidence.UNSUPPORTED))
                self.assertNotIn("private-canary", json.dumps(asdict(report)))
                self.assertFalse(report.add_sent)

        t = Target("codex", NAME, "test-alice")
        alias = self.root / "aliases"
        alias.mkdir()
        (alias / "codex").symlink_to(sys.executable)
        with patch.object(native, "command", side_effect=AssertionError):
            r = qualify(["--client", "codex", "--native", str(alias / "codex"), *scope[4:]])
            self.assertEqual(r.reason, "unexpected_executable")
        for origin in (
            "http://localhost:8080",
            "https://example.org",
            "http://[::1]:9000",
            "http://127.0.0.1:9000@host",
            "http://127.0.0.1:0",
        ):
            with self.assertRaises(Hold):
                native._configure(t, self.root, self.root, f"{origin}/mcp/{t.operation_id}")

    def test_default_inventory_has_no_thread_or_task_store(self):
        s = Script(self.root)
        r = s.run()
        self.assertEqual(r.evidence, Evidence.INVENTORY)
        self.assertEqual(
            [m["method"] for m in s.requests],
            ["initialize", "initialized", "account/read", "mcpServerStatus/list"],
        )
        self.assertFalse(s.db_created or r.add_sent or r.server.inserted)
        self.assertEqual(
            s.wire.post(
                "tools/call",
                {
                    "name": "add_task",
                    "arguments": {
                        **BASE,
                        "task_id": TASK,
                        "sentence": "Synthetic Dash queue transport check.",
                    },
                },
            )[0],
            403,
        )
        self.assertFalse(r.server.add_received)

    def test_inventory_native_shutdown_requires_complete_permitted_stdout(self):
        for label, tail, expected in (
            ("quiet", b"", Evidence.INVENTORY),
            (
                "complete permitted notice",
                b'{"method":"thread/status/changed","params":{}}\n',
                Evidence.INVENTORY,
            ),
            (
                "native approval after stdin EOF",
                b'{"id":74,"method":"mcpServer/elicitation/request","params":{}}\n',
                Evidence.PENDING,
            ),
            (
                "late unexpected native notice",
                b'{"method":"unexpected/native","params":{}}\n',
                Evidence.HELD,
            ),
            (
                "partial native notice at stdout EOF",
                b'{"method":"thread/status/changed"',
                Evidence.HELD,
            ),
        ):
            with self.subTest(case=label):
                script = Script(self.root)
                script.shutdown_output = tail
                report = script.run()
                self.assertEqual(report.evidence, expected)
                self.assertEqual(script.shutdown_input, b"")
                self.assertEqual(
                    [m["method"] for m in script.requests],
                    ["initialize", "initialized", "account/read", "mcpServerStatus/list"],
                )
                self.assertFalse(script.db_created or report.add_sent or report.server.inserted)

    def test_intermediate_owner_readback_does_not_qualify_failed_native_shutdown(self):
        for tail, expected in (
            (b'{"id":74,"method":"mcpServer/elicitation/request","params":{}}\n', Evidence.PENDING),
            (b'{"method":"thread/status/changed"', Evidence.HELD),
            (b'{"method":"thread/status/changed","params":{}}\n', Evidence.QUEUED),
        ):
            with self.subTest(evidence=expected):
                script = Script(self.root)
                script.shutdown_output = tail
                report = script.run(proof=True)
                self.assertEqual(report.evidence, expected)
                self.assertEqual(script.shutdown_input, b"")
                self.assertTrue(report.server.inserted and report.server.readback_received)
                self.assertEqual(report.owner_match, expected == Evidence.QUEUED)
                self.assertEqual(report.task is not None, expected == Evidence.QUEUED)

    def test_split_socket_input_has_one_header_and_body_clock(self):
        for delayed, initial, final, accepted in (
            ("header", 0.6, 0.6, False),
            ("body", 0.3, 0.6, False),
            ("within budget", 0.2, 0.2, True),
        ):
            with self.subTest(delayed=delayed):
                dash = Dash(Target("codex", NAME, "test-alice"), self.root)
                wire = Wire(dash)
                body = (b'{"jsonrpc":"2.0","id":1,"method":"initialize",'
                        b'"params":{"protocolVersion":"2025-11-25"}}')
                first = f"POST {wire.path} HTTP/1.1\r\n".encode()
                headers = (
                    f"Host: {HOST}\r\nAuthorization: Bearer {wire.bearer}\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
                ).encode()
                clock = [10.0]
                pieces = iter(((len(first), initial), (len(headers), 0.5 if delayed == "header"
                               else 0.1), (8, 0.2), (len(body) - 8, final)))

                class SplitSocket(socket.socket):
                    def recv_into(self, buffer, nbytes=0, flags=0, *, parts=pieces, ticks=clock):
                        count, lapse = next(parts)
                        received = super().recv_into(buffer, count, flags)
                        ticks[0] += lapse
                        return received

                client, server = socket.socketpair()
                with client, SplitSocket(fileno=server.detach()) as split:
                    client.sendall(first + headers + body)
                    with patch.object(
                        fixture, "time", SimpleNamespace(monotonic=lambda ticks=clock: ticks[0]),
                        create=True,
                    ):
                        handler_for(dash, HOST)(split, ("127.0.0.1", 1), None)
                    self.assertEqual(dash.observed.initialize_received, accepted)
                    if accepted:
                        client.settimeout(1)
                        with HTTPResponse(client) as reply:
                            reply.begin()
                            self.assertEqual(reply.status, 200)

    def test_host_only_proof_uses_fresh_operation_and_same_stable_id(self):
        s = Script(self.root)
        report = s.run(proof=True)
        self.assertEqual(report.evidence, Evidence.QUEUED)
        self.assertEqual(report.mode, "codex_host_proof")
        self.assertEqual(report.server.instance, NAME)
        self.assertEqual(report.server.protocol_version, "2025-11-25")
        self.assertTrue(report.preflight_absent and report.add_sent)
        self.assertTrue(report.server.add_received and report.server.inserted)
        self.assertTrue(report.server.readback_received and report.owner_match)
        self.assertEqual(
            report.task,
            {
                "owner": "test-alice",
                "account": "account-a",
                "kind": "agent",
                "task_id": TASK,
                "sentence": "Synthetic Dash queue transport check.",
                "version": 1,
                "state": "queued",
                "operation_id": report.target.operation_id,
            },
        )
        self.assertEqual(s.argv[0][1:], ["app-server", "--listen", "stdio://"])
        self.assertNotIn("turn/start", [m["method"] for m in s.requests])
        started = next(m for m in s.requests if m["method"] == "thread/start")
        self.assertEqual(started["params"], {"ephemeral": True, "cwd": str(s.work)})
        self.assertFalse(s.work.exists() or s.profile.exists() or s.db.exists())
        config = tomllib.loads(s.config)
        self.assertEqual(
            config["mcp_servers"], {NAME: {"url": s.wire.url, "bearer_token_env_var": TOKEN_ENV}}
        )
        calls = [m["params"] for m in s.requests if m["method"] == "mcpServer/tool/call"]
        self.assertEqual([p["tool"] for p in calls], ["list_tasks", "add_task", "list_tasks"])
        for p in calls:
            self.assertEqual((p["threadId"], p["server"]), (THREAD, NAME))
            args = BASE.copy()
            if p["tool"] == "add_task":
                args.update(task_id=TASK, sentence="Synthetic Dash queue transport check.")
            self.assertEqual(p["arguments"], args)
        self.assertTrue(s.wire.bearer == s.env[TOKEN_ENV])
        self.assertFalse(
            s.wire.bearer
            in json.dumps([s.argv, s.config, s.requests, s.wire.calls, asdict(report)])
        )
        repeat = Script(self.root).run(proof=True)
        self.assertEqual(repeat.task["task_id"], report.task["task_id"])
        self.assertNotEqual(repeat.target.operation_id, report.target.operation_id)
        other = Script(self.root).run(proof=True, principal="test-bob")
        self.assertEqual(other.task["account"], "account-b")
        self.assertEqual(other.task["owner"], "test-bob")
        self.assertNotEqual(other.task["task_id"], report.task["task_id"])

    def test_untrusted_native_diagnostics_stay_out_of_receipts_and_output(self):
        for client in ("codex", "claude"):
            script = Script(self.root, "diagnostic")
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                r = script.run(client)
            self.assertEqual(r.evidence, Evidence.HELD)
            self.assertFalse(script.wire.bearer in json.dumps(asdict(r)))
            self.assertFalse(stdout.getvalue() or stderr.getvalue())

    def test_no_mutation_on_scope_discovery_account_or_approval_failure(self):
        for fault in (
            "account",
            "persistent",
            "wrong_name",
            "redirect",
            "auth",
            "extra_tool",
            "resource",
            "contract",
            "thread_scope",
            "stale_id",
            "pending",
            "existing",
            "late_account",
            "duplicate_reply",
            "duplicate_field",
        ):
            with self.subTest(fault=fault):
                script = Script(self.root, fault)
                r = script.run(proof=True)
                self.assertEqual(
                    r.evidence, Evidence.PENDING if fault == "pending" else Evidence.HELD
                )
                self.assertFalse(r.add_sent or r.server.inserted or r.owner_match)
                if fault == "pending":
                    self.assertEqual(script.requests[-1]["method"], "thread/start")
                if fault == "existing":
                    self.assertEqual(r.reason, "existing_or_uncertain_task")
                    self.assertFalse(r.preflight_absent)

    def test_sent_received_and_owner_are_separate_and_ambiguity_never_retries(self):
        for fault in (
            "model_claim",
            "ambiguous",
            "tool_error",
            "ambiguous_metadata",
            "race",
            "stale",
            "version",
            "bool_version",
            "state",
            "task_id",
            "account_id",
            "owner",
            "echo",
        ):
            with self.subTest(fault=fault):
                s = Script(self.root, fault)
                r = s.run(proof=True)
                self.assertEqual(r.evidence, Evidence.HELD)
                self.assertIsNone(r.task)
                self.assertTrue(r.add_sent and r.preflight_absent)
                self.assertEqual(r.server.add_received, fault != "model_claim")
                self.assertEqual(r.server.inserted, fault not in ("model_claim", "race"))
                self.assertFalse(r.owner_match)
                adds = [m for m in s.requests if m["params"].get("tool") == "add_task"]
                self.assertEqual(len(adds), 1)
                if fault == "ambiguous":
                    self.assertEqual(r.reason, "timeout")
                    self.assertFalse(r.server.readback_received)

    def test_wrong_bearer_session_principal_and_spoofed_actor_cannot_write(self):
        for bad in ("missing", "wrong", "other_principal", "session", "actor", "sentence"):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory(dir=self.root) as folder:
                dash = Dash(Target("codex", NAME, "test-alice", TASK), Path(folder))
                wire = Wire(dash)
                wire.discover()
                with dash.allow(0):
                    _, before = wire.post("tools/call", {"name": "list_tasks", "arguments": BASE})
                dash.confirm(0, before["structuredContent"])
                args = {
                    **BASE,
                    "sentence": "Synthetic Dash queue transport check.",
                    "task_id": TASK,
                }
                if bad == "session":
                    wire.session = "another"
                elif bad in ("missing", "wrong", "other_principal"):
                    wire.bearer = {
                        "wrong": "wrong",
                        "missing": "",
                        "other_principal": dash._bearers["test-bob"],
                    }[bad]
                elif bad == "actor":
                    args["actor"] = "test-alice"
                else:
                    args["sentence"] = "arbitrary text"
                with dash.allow(1):
                    code, _ = wire.post("tools/call", {"name": "add_task", "arguments": args})
                    self.assertEqual(code, 403)
                self.assertFalse(dash.observed.inserted)
                with closing(sqlite3.connect(dash._db)) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM tasks").fetchone(), (0,))

    def test_replayed_add_and_ambiguous_http_are_rejected_by_the_server(self):
        dash = Dash(Target("codex", NAME, "test-alice", TASK), self.root)
        wire = Wire(dash)
        for bad in (
            {"host": "foreign"},
            {"path": "/mcp/stale"},
            {"extra": "Authorization: Bearer wrong\r\n"},
            {"extra": "Origin: https://example.org\r\n"},
        ):
            self.assertEqual(
                wire.post("initialize", {"protocolVersion": "2025-11-25"}, **bad)[0], 400
            )
        self.assertFalse(dash.observed.initialize_received)
        wire.discover()
        self.assertEqual(
            wire.post("tools/list", {}, extra="MCP-Protocol-Version: 2025-03-26\r\n")[0], 400
        )
        with dash.allow(0):
            _, before = wire.post("tools/call", {"name": "list_tasks", "arguments": BASE})
        dash.confirm(0, before["structuredContent"])
        call = {
            "name": "add_task",
            "arguments": {
                **BASE,
                "task_id": TASK,
                "sentence": "Synthetic Dash queue transport check.",
            },
        }
        with dash.allow(1):
            self.assertEqual(wire.post("tools/call", call)[0], 200)
            self.assertEqual(wire.post("tools/call", call)[0], 403)
        with closing(sqlite3.connect(dash._db)) as db:
            self.assertEqual(
                db.execute("SELECT task_id, version, state FROM tasks").fetchall(),
                [(TASK, 1, "queued")],
            )

    def test_claude_only_credits_corroborated_named_health(self):
        for fault, expected in [
            ("", Evidence.INVENTORY),
            ("cli_only", Evidence.CONFIGURED),
            ("initialize_only", Evidence.CONNECTION),
            ("wrong_name", Evidence.HELD),
            ("pending", Evidence.PENDING),
            ("duplicate", Evidence.HELD),
        ]:
            with self.subTest(fault=fault):
                script = Script(self.root, fault)
                r = script.run("claude")
                self.assertEqual(r.evidence, expected)
                self.assertEqual(script.argv[0][1:], ["mcp", "list"])
                self.assertFalse(script.db_created or r.add_sent or r.server.add_received)
                self.assertEqual(bool(r.tools), expected == Evidence.INVENTORY)
                self.assertEqual(r.cli_connected, fault in ("", "cli_only", "initialize_only"))
                self.assertFalse(
                    script.wire.bearer in json.dumps([script.argv, script.config, asdict(r)])
                )
                self.assertEqual(
                    json.loads(script.config),
                    {
                        "projects": {
                            str(script.work): {
                                "mcpServers": {
                                    NAME: {
                                        "url": script.wire.url,
                                        "type": "http",
                                        "headers": {"Authorization": "Bearer ${" + TOKEN_ENV + "}"},
                                    }
                                }
                            }
                        }
                    },
                )

    def test_claude_discovery_is_neutral_before_authenticated_inventory(self):
        for case, expected in (
            ("discover_only", Evidence.CONFIGURED),
            ("native_health", Evidence.INVENTORY),
        ):
            with self.subTest(case=case):
                script = Script(self.root, case)
                report = script.run("claude")
                self.assertEqual(
                    script.discovery,
                    (
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": 0,
                            "error": {"code": -32601, "message": "Method not found"},
                        },
                    ),
                )
                self.assertIsNone(script.discovery_session)
                self.assertEqual(script.before_initialize, asdict(Observation()))
                self.assertEqual(report.evidence, expected)
                self.assertTrue(report.cli_connected)
                self.assertFalse(script.db_created or report.add_sent or report.server.inserted)
                self.assertIsNone(report.task)
                if case == "discover_only":
                    self.assertFalse(script.wire.dash._sessions or report.tools)
                    self.assertEqual(report.server, Observation())
                    with self.assertRaises(Hold):
                        script.wire.dash.check_identity()
                else:
                    self.assertEqual(
                        [m for m, _ in script.wire.calls],
                        ["initialize", "notifications/initialized", "tools/list"],
                    )
                    self.assertTrue(report.server.initialized and report.server.tools_listed)
                    self.assertEqual(report.server.principal, "test-alice")
                    self.assertEqual(report.tools, ("add_task", "list_tasks"))

    def test_claude_discovery_is_scoped_and_cannot_reset_a_refusal(self):
        target = Target("claude", NAME, "test-alice")
        for client in (
            Target("codex", NAME, "test-alice"),
            Target("codex", NAME, "test-alice", TASK),
        ):
            dash = Dash(client, self.root)
            self.assertEqual(Wire(dash).request(DISCOVER), (403, None))
            self.assertTrue(dash.observed.refused)
            self.assertFalse(dash.observed.add_received)
        for case in ("wrong_bearer", "other_principal", "session", "after_initialize"):
            with self.subTest(case=case):
                dash = Dash(target, self.root)
                wire = Wire(dash)
                if case == "wrong_bearer":
                    wire.bearer = "invalid"
                elif case == "other_principal":
                    wire.bearer = dash._bearers["test-bob"]
                elif case == "session":
                    wire.session = "foreign"
                else:
                    self.assertEqual(
                        wire.post("initialize", {"protocolVersion": "2025-11-25"})[0], 200
                    )
                    wire.session = ""
                self.assertEqual(wire.request(DISCOVER), (403, None))
                self.assertTrue(dash.observed.refused)
                self.assertEqual(Wire(dash).request(DISCOVER), (403, None))
                self.assertFalse(dash.observed.tools_listed or dash.observed.add_received)

    def test_claude_discovery_requires_exact_route_and_bounded_rpc(self):
        target = Target("claude", NAME, "test-alice")
        for msg in (
            {**DISCOVER, "method": "server/discovery"},
            {"jsonrpc": "2.0", "method": "server/discover"},
            {**DISCOVER, "id": True},
            {**DISCOVER, "id": "x" * 129},
            {**DISCOVER, "params": []},
            {**DISCOVER, "jsonrpc": "1.0"},
            {**DISCOVER, "result": {}},
        ):
            with self.subTest(msg=msg):
                self.assertEqual(Wire(Dash(target, self.root)).request(msg), (403, None))
        oversized = Dash(target, self.root)
        body = b" " * 65536 + json.dumps(DISCOVER).encode()
        self.assertEqual(oversized.post("Bearer " + oversized.bearer, "", body)[0], 403)

        dash = Dash(target, self.root)
        wire = Wire(dash)
        self.assertEqual(wire.request(DISCOVER, path="/mcp/stale")[0], 400)
        self.assertEqual(wire.request(DISCOVER, path="/" + wire.path)[0], 400)
        self.assertEqual(wire.request(DISCOVER, host="foreign")[0], 400)
        self.assertEqual(wire.request(DISCOVER, extra="Mcp-Session-Id: \r\n")[0], 400)
        status, reply = wire.request({**DISCOVER, "id": "probe", "params": {}})
        self.assertEqual(status, 200)
        self.assertEqual(reply["id"], "probe")
        self.assertEqual(reply["error"]["code"], -32601)
        args = {**BASE, "task_id": TASK, "sentence": "Synthetic Dash queue transport check."}
        self.assertEqual(wire.post("tools/call", {"name": "add_task", "arguments": args})[0], 403)
        self.assertFalse(dash._db.exists())
        self.assertFalse(dash.observed.add_received)

    def test_claude_health_requires_exact_lines_even_with_real_fixture_inventory(self):
        dash = Dash(Target("claude", NAME, "test-alice"), self.root)
        wire = Wire(dash)
        wire.discover()
        prelude = "Checking MCP server health…\n"
        line = f"{NAME}: {wire.url} (HTTP) - ✔ Connected"
        for output in (
            line.replace(wire.url, wire.url + "/other"),
            line.replace(NAME, NAME + "2"),
            line.replace("✔", "✅"),
            line.replace("✔", "✗"),
            line.replace("Connected", "Failed"),
            line + " elsewhere",
            line + "\nunexpected",
            prelude + line,
            line + "\n" + prelude,
            "",
        ):
            with self.subTest(output=output):
                report = Receipt()
                with self.assertRaises(Hold):
                    native.claude((0, prelude + output, ""), dash, wire.url, report)
                self.assertFalse(report.cli_connected or report.tools)
        with self.assertRaises(Hold):
            native.claude((1, prelude + line, ""), dash, wire.url, Receipt())

    def test_unsupported_version_and_bounded_process_output(self):
        r = Script(self.root, "unsupported").run(proof=True)
        self.assertEqual((r.evidence, r.client_version), (Evidence.UNSUPPORTED, "0.180.0"))
        self.assertFalse(r.configured)
        for script, reason, budget in (
            ("import time; time.sleep(10)", "timeout", 0.12),
            ("print('x'*300000)", "output_limit", 3),
        ):
            start = time.monotonic()
            with self.assertRaises(Hold) as error:
                command(
                    [sys.executable, "-I", "-c", script],
                    self.root,
                    {"HOME": str(self.root)},
                    start + budget,
                )
            self.assertEqual(error.exception.code, reason)
            self.assertLess(time.monotonic() - start, budget + 1.5)


if __name__ == "__main__":
    unittest.main()
