"""Author tests only. Inert bundle bytes, scripted children and private socket pairs."""

import hashlib
import json
import os
import secrets
import socket
import tempfile
import time
import unittest
from contextlib import contextmanager
from dataclasses import asdict
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.dash_qualification import (
    SENTENCE,
    TOKEN_ENV,
    ActualTarget,
    Evidence,
    Hold,
    backend,
    native,
    ordinary,
)
from scripts.dash_qualification.__main__ import qualify
from scripts.dash_qualification.transport import Rpc
from tests.test_dash_qualification import BASE, HOST, NAME, THREAD, Script

URL = f"http://{HOST}/mcp"
TASK = NAME + "-codex"
INERT = b"// inert bytes never executed\n"
NAMES = (
    "ack",
    "add_task",
    "heartbeat",
    "list_tasks",
    "needs_attention",
    "post_update",
    "resolve",
    "update_task",
)


BOARD = f"Board: http://{HOST}/status"
CLAUDE_EXAMPLE = (
    f"  claude mcp add --transport http dash {URL} --header "
    '"Authorization: Bearer $DASH_CLAUDE_TOKEN"'
)
CODEX_EXAMPLE = f"  codex mcp add dash --url {URL} --bearer-token-env-var DASH_CODEX_TOKEN"


def announcement(tokens, *, examples=True):
    lines = [BOARD, f"MCP: {URL}"]
    lines.extend(f"export DASH_{name.upper()}_TOKEN={value}" for name, value in tokens.items())
    if examples:
        lines.extend(["Example mcp add commands", CLAUDE_EXAMPLE, CODEX_EXAMPLE])
    return "\n".join(lines) + "\n"


def catalog():
    """Self-contained reconstruction of the two public b45 schemas for author replay."""
    identifier = {"type": "string", "maxLength": 64, "pattern": "^[a-z0-9][a-z0-9-]{0,63}$"}
    tools = {name: {"name": name, "inputSchema": {"type": "object"}} for name in NAMES}
    for name in ("add_task", "list_tasks"):
        intake = {
            "description": (
                "Stable upstream event identifiers. expected_agent must match the signed-in "
                "agent on every attempt. These labels grant no access. Use opaque IDs "
                "without private text or credentials."
            ),
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "expected_agent": {
                    "type": "string",
                    "maxLength": 32,
                    "pattern": "^[a-z0-9][a-z0-9-]{0,31}$",
                },
                "source": identifier.copy(),
                "scope": identifier.copy(),
                "event_id": {
                    "type": "string",
                    "maxLength": 128,
                    "pattern": "^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$",
                },
            },
            "required": ["expected_agent", "source", "scope", "event_id"],
        }
        properties = {
            "contract_version": {"type": "integer", "minimum": 1},
            "kind": {"const": "agent"},
            "intake": intake,
        }
        schema = tools[name]["inputSchema"]
        schema.update(
            properties=properties, additionalProperties=False, required=["contract_version", "kind"]
        )
        if name == "add_task":
            schema["required"].extend(["task_id", "sentence"])
            properties.update(
                task_id=identifier.copy(),
                sentence={"type": "string", "minLength": 1, "maxLength": 500, "pattern": r"\S"},
                detail={"type": "string", "maxLength": 2000},
                stream={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "id": identifier.copy(),
                        "label": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 80,
                            "pattern": r"\S",
                        },
                    },
                    "required": ["id", "label"],
                },
            )
        else:
            properties.update(
                include_completed={"type": "boolean"},
                view={
                    "const": "outstanding",
                    "description": (
                        "Your open tasks with counts. Excludes completed and cancelled work."
                    ),
                },
            )
            schema["dependentSchemas"] = {
                "intake": {
                    "not": {"anyOf": [{"required": ["view"]}, {"required": ["include_completed"]}]}
                },
                "view": {"properties": {"include_completed": {"const": False}}},
            }
    return tools


def scope(root, client="codex"):
    return [
        "--client",
        client,
        "--native",
        str(root / client),
        "--disposable",
        NAME,
        "--principal",
        client,
        "--node",
        str(root / "node"),
        "--actual-dash-bundle",
        str(root / "local-try.mjs"),
    ]


class OrdinaryScript(Script):
    """Reuse only the author's scripted native protocol for the shared RPC methods."""

    def __init__(self, root, fault=""):
        super().__init__(root, fault)
        self.bundle = root / "local-try.mjs"
        self.bundle.write_bytes(INERT)
        self.tools = catalog()
        self.wire = SimpleNamespace(session=True, url=URL)
        self.tokens = {name: secrets.token_hex(32) for name in ("claude", "codex")}
        self.row = None
        self.calls = []
        self.helpers = []
        self.stopped = self.started = False

    def check(self, argv, work, env, deadline):
        assert TOKEN_ENV not in env
        if argv[1:] == ["--version"]:
            assert argv[0] == str(self.root / "node")
            # Caller replaces the source between verification and execution.
            self.bundle.write_bytes(b"// replaced")
            return 0, "v26.14.0\n" if self.fault == "node" else "v26.15.0\n", ""
        assert argv[0] in ("/usr/sbin/lsof", "/usr/bin/lsof")
        assert argv[1:] == ["-nP", "-a", "-p", "753", "-iTCP", "-sTCP:LISTEN", "-Fpn"]
        listener = f"p753\nf11\nn{HOST}\n"
        if self.fault == "lost" and self.calls:
            return 1, "", ""
        return (
            0,
            {
                "pid": listener.replace("p753", "p754"),
                "port": listener.replace("49153", "49154"),
                "foreign": listener.replace("127.0.0.1", "*"),
                "extra": listener + "f12\nn127.0.0.1:49154\n",
            }.get(self.fault, listener),
            "",
        )

    @contextmanager
    def dash(self, argv, work, env, deadline):
        self.started = True
        self.argv.append(argv)
        source = Path(argv[1])
        assert source != self.bundle and source.read_bytes() == INERT
        assert source.stat().st_mode & 0o777 == 0o400
        assert source.parent.stat().st_mode & 0o777 == 0o500
        assert argv == [str(self.root / "node"), str(source), "--try", "--real"]
        assert set(env) == {
            "DASH_DEMO_PORT",
            "DASH_DEMO_DIR",
            "HOME",
            "TMPDIR",
            "LANG",
            "PATH",
            "NO_COLOR",
        }
        store = Path(env["DASH_DEMO_DIR"])
        assert env["DASH_DEMO_PORT"] == "0" and store.parent == work.parent
        assert not list(store.iterdir()) and store.stat().st_mode & 0o777 == 0o700
        self.db = store / "unused"
        tokens = self.tokens.copy()
        if self.fault == "missing":
            del tokens[self.client]
        if self.fault == "same_token":
            tokens["claude"] = tokens["codex"]
        output = announcement(tokens)
        if self.fault == "duplicate_token":
            output += f"export DASH_{self.client.upper()}_TOKEN={secrets.token_hex(32)}\n"
        if self.fault == "conflicting_example":
            output = output.replace(CODEX_EXAMPLE, CODEX_EXAMPLE.replace("49153", "49154"))
        if self.fault == "partial":
            output = output.rstrip()
        a, b = socket.socketpair()
        c, d = socket.socketpair()
        with a, b, c, d:
            b.sendall(output.encode())
            b.shutdown(socket.SHUT_WR)
            d.shutdown(socket.SHUT_WR)
            proc = SimpleNamespace(
                pid=753,
                stdout=a,
                stderr=c,
                exited=lambda: self.fault == "exited",
            )
            try:
                yield proc
            finally:
                # The owned-child context handles cleanup; the caller only checks liveness.
                if not proc.exited():
                    self.stopped = True

    def capture(self, argv, work, env):
        super().capture(argv, work, env)
        assert env[TOKEN_ENV] == self.tokens[self.client]
        assert not any(key.startswith("DASH_") and key != TOKEN_ENV for key in env)
        assert not any(s in self.config for s in self.tokens.values())

    @contextmanager
    def child(self, *args, **kwargs):
        with super().child(*args, **kwargs) as proc:
            if self.fault == "shutdown":
                proc.returncode = 1
            proc.wait = lambda *, timeout: proc.returncode
            yield proc

    def command(self, argv, work, env, deadline):
        if argv[1:] == ["--version"]:
            return super().command(argv, work, env, deadline)
        self.capture(argv, work, env)
        assert argv[1:] == ["mcp", "list"]
        line = f"{NAME}: {URL} (HTTP) - ✔ Connected"
        if self.fault == "health":
            line = line.replace("✔", "✗")
        if self.fault == "wrong_url":
            line = line.replace(URL, URL + "/other")
        if self.fault == "pending":
            line = "Pending approval"
        return 0, "Checking MCP server health…\n\n" + line + "\n", ""

    def connection(self, *args, **kwargs):
        script = self

        class Local(HTTPConnection):
            def connect(self):
                assert (self.host, self.port) == ("127.0.0.1", 49153)
                self.sock, self.peer = socket.socketpair()
                self.peer.settimeout(1)

            def getresponse(self):
                with self.peer, self.peer.makefile("rb") as stream:
                    assert stream.readline() == b"POST /mcp HTTP/1.1\r\n"
                    headers = {}
                    while (line := stream.readline()) != b"\r\n":
                        name, _, value = line.decode().partition(": ")
                        headers[name] = value.strip()
                    assert headers["Host"] == HOST
                    assert headers["Authorization"] == "Bearer " + script.tokens["claude"]
                    assert headers["Accept"] == "application/json, text/event-stream"
                    data = json.loads(stream.read(int(headers["Content-Length"])))
                    script.helpers.append(data)
                    status = {"redirect": 302, "wrong_token": 403}.get(script.fault, 200)
                    items = list(script.tools.values())
                    if script.fault == "duplicate":
                        items[-1] = items[0]
                    if script.fault == "admission":
                        items.append({"name": "admission_identity"})
                    reply = {"jsonrpc": "2.0", "id": data["id"], "result": {"tools": items}}
                    if script.fault == "stale_id":
                        reply["id"] = "old"
                    if script.fault == "rpc_error":
                        reply["error"] = {"message": script.tokens["claude"]}
                    media = "text/event-stream"
                    payload = json.dumps(reply, separators=(",", ":")).encode()
                    body = b"event: message\ndata: " + payload + b"\n\n"
                    extra = ""
                    if script.fault in ("json", "mislabeled_sse"):
                        media = "application/json; charset=utf-8"
                    if script.fault in ("json", "mislabeled_json"):
                        body = payload
                    if script.fault == "encoded":
                        extra = "Content-Encoding: gzip\r\n"
                    if script.fault == "mixed_type":
                        extra = "Content-Type: application/json\r\n"
                    if script.fault == "location":
                        extra = "Location: /other\r\n"
                    if script.fault == "multiple":
                        body += body
                    if script.fault == "unfinished":
                        body = body[:-1]
                    length = len(body) + int(script.fault == "truncated")
                    if script.fault == "oversize":
                        length = ordinary.LIMIT + 1
                    framing = f"Content-Length: {length}\r\n"
                    if script.fault in ("chunked", "short_chunk", "ambiguous_length"):
                        if script.fault == "ambiguous_length":
                            extra = framing
                        framing = "Transfer-Encoding: chunked\r\n"
                        body = b"7\r\n" + body[:7] + f"\r\n{length - 7:x}\r\n".encode() + body[7:]
                        if script.fault != "short_chunk":
                            body += b"\r\n0\r\n\r\n"
                    self.peer.sendall(
                        (
                            f"HTTP/1.1 {status} Test\r\nContent-Type: {media}\r\n{extra}"
                            f"{framing}Connection: close\r\n\r\n"
                        ).encode()
                        + body
                    )
                return super().getresponse()

        return Local(*args, **kwargs)

    def tool(self, params):
        self.calls.append(params)
        if params["tool"] == "add_task":
            self.row = {
                "task_id": TASK,
                "kind": "agent",
                "agent": "codex",
                "status": "queued",
                "version": 1,
                "sentence": SENTENCE,
                "detail": params["arguments"]["detail"],
                "created_at": 42,
                "updated_at": 42,
                "completed_at": None,
                "progress_at": None,
                "progress": None,
                "blocker": None,
            }
            body = {"task": self.row.copy()}
            if self.fault == "add_agent":
                body["task"]["agent"] = "claude"
            if self.fault == "add_marker":
                body["task"]["detail"] += " "
            if self.fault == "ok":
                body["ok"] = True
            if self.fault == "wrong_add":
                body = {"tasks": [self.row.copy()]}
            if self.fault == "mixed_add":
                body["tasks"] = []
            if self.fault == "contract_version":
                body["contract_version"] = True
            if self.fault == "scope_conflict":
                body["agent"] = "claude"
            if self.fault == "claim":
                return {"isError": False, "content": [{"type": "text", "text": "queued"}]}
        elif self.row is None:
            body = {"tasks": []}
            if self.fault == "wrong_preflight":
                body = {"task": {}}
            if self.fault == "mixed_preflight":
                body["task"] = {}
            if self.fault == "old_preflight":
                body["ok"] = True
            if self.fault == "existing":
                body["tasks"].append(
                    {"agent": "codex", "task_id": TASK, "kind": "agent", "status": "completed"}
                )
            if self.fault == "partial_list":
                body["nextCursor"] = "another-page"
        else:
            row = self.row.copy()
            changes = {
                "task_id": "other",
                "kind": "human",
                "agent": "claude",
                "status": "running",
                "version": 2,
                "sentence": SENTENCE + " ",
                "detail": "old",
                "created_at": 43,
            }
            if self.fault in changes:
                row[self.fault] = changes[self.fault]
            if self.fault == "bool":
                row["version"] = True
            body = {"tasks": [row, row] if self.fault == "duplicate" else [row]}
            if self.fault == "wrong_readback":
                body = {"task": row}
        mirror = {"ok": False} if self.fault == "conflict" and self.row else body
        return {
            "isError": self.fault == "isError" and self.row is not None,
            "structuredContent": body,
            "content": [{"type": "text", "text": json.dumps(mirror)}],
        }

    def actual(self, client="codex", *, proof=False):
        self.client = client
        self.wire.bearer = self.tokens[client]
        argv = scope(self.root, client)
        if proof:
            argv.extend(["--host-prove-task", TASK])
        with (
            patch("scripts.dash_qualification.__main__.os", SimpleNamespace(environ={})),
            patch.object(backend, "BUNDLE_SHA256", hashlib.sha256(INERT).hexdigest()),
            patch.object(backend, "command", self.check),
            patch.object(backend, "child", self.dash),
            patch.object(native, "listen", side_effect=AssertionError),
            patch.object(native, "command", self.command),
            patch.object(native, "child", self.child),
            patch.object(ordinary, "HTTPConnection", self.connection),
            patch.object(Rpc, "_send", autospec=True, side_effect=self.exchange),
        ):
            report = qualify(argv)
        assert not any(
            token in json.dumps([asdict(report), self.argv, self.requests, self.helpers])
            for token in self.tokens.values()
        )
        if self.started:
            assert self.stopped == (self.fault != "exited")
            assert not self.db.parent.exists()
        return report


class OrdinaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))).resolve()
        for name in ("node", "codex", "claude"):
            (self.root / name).touch(mode=0o700)

    def test_explicit_all_or_nothing_selection(self):
        args = scope(self.root)
        with (
            patch.object(ordinary, "probe_actual", side_effect=AssertionError),
            patch.object(native, "command", side_effect=AssertionError),
        ):
            for argv in (
                args[:-2],
                args[:-4] + args[-2:],
                args + ["--node", "/x/node"],
                args + ["--account", "x"],
                args + ["--pilot", "codex"],
                args + ["--url", URL],
                args + ["--token", "private-canary"],
                args + ["--detail", "untrusted"],
                args + ["--host-prove-task", TASK + "-2"],
                scope(self.root, "claude") + ["--host-prove-task", NAME + "-claude"],
                scope(self.root, "muse"),
                scope(self.root, "gemini"),
                args[:5] + ["dash-test-100"] + args[6:],
                args[:7] + ["claude"] + args[8:],
                args[:7] + ["test-alice"] + args[8:],
            ):
                r = qualify(argv)
                self.assertIn(r.evidence, (Evidence.HELD, Evidence.UNSUPPORTED))
                self.assertFalse(r.configured or r.add_sent)
                self.assertNotIn("private-canary", json.dumps(asdict(r)))
            for label in ("DASH_ADMISSION_", "DASH_ADMISSION_OTHER"):
                with patch(
                    "scripts.dash_qualification.__main__.os", SimpleNamespace(environ={label: ""})
                ):
                    self.assertEqual(qualify(args).reason, "admission_labels")
        self.assertEqual(qualify(["--client", "codex"]).evidence, Evidence.CAPABILITY)

    def test_only_the_pinned_bounded_regular_bundle_and_named_node(self):
        path = self.root / "local-try.mjs"
        path.write_bytes(INERT)
        link = self.root / "link.mjs"
        link.symlink_to(path)
        fifo = self.root / "pipe.mjs"
        os.mkfifo(fifo)
        with (
            patch.object(native, "command", side_effect=AssertionError),
            patch("scripts.dash_qualification.__main__.os", SimpleNamespace(environ={})),
        ):
            self.assertEqual(qualify(scope(self.root)).reason, "bundle_digest")
        for candidate in (path, link, fifo, Path("local-try.mjs"), self.root / "node"):
            with self.assertRaises(Hold):
                backend.verified_bundle(candidate)
        with patch.object(backend, "BUNDLE_LIMIT", 5), self.assertRaises(Hold) as err:
            backend.verified_bundle(path)
        self.assertEqual(err.exception.code, "invalid_bundle")
        for node in (Path("node"), self.root / "codex"):
            with self.assertRaises(Hold):
                backend.node_binary(node)

    def test_scoped_startup_only(self):
        tokens = {name: secrets.token_hex(32) for name in ("claude", "codex")}
        valid = announcement(tokens)
        for name, token in tokens.items():
            for block in (valid, announcement(tokens, examples=False)):
                self.assertTrue(backend.parse_startup(block, name) == (49153, token))
        for bad in (
            valid.replace(BOARD, ""),
            valid.replace(BOARD, BOARD.replace("49153", "49154")),
            valid.replace(BOARD, BOARD.replace("/status", "/mcp")),
            valid + "\n" + BOARD,
            valid + f"MCP: {URL}\n",
            valid.replace(f"MCP: {URL}", ""),
            valid.replace("MCP: ", " MCP: "),
            valid.replace("MCP: ", "MCP "),
            valid + URL,
            valid + "\nhttps://other/elsewhere",
            valid + CODEX_EXAMPLE,
            valid.replace(CLAUDE_EXAMPLE, CLAUDE_EXAMPLE.replace("/mcp", "/different")),
            valid.replace(CODEX_EXAMPLE, CODEX_EXAMPLE.replace("49153", "49154")),
            valid.replace(CODEX_EXAMPLE, CODEX_EXAMPLE.lstrip()),
            valid.replace(CLAUDE_EXAMPLE, CLAUDE_EXAMPLE.replace("$DASH_CLAUDE", "$DASH_CODEX")),
            valid.replace(CODEX_EXAMPLE, CODEX_EXAMPLE + " --extra"),
        ):
            with self.assertRaises(Hold):
                backend.parse_startup(bad, "codex")
        for route in (
            URL + "/x",
            URL + "?q",
            URL + "#x",
            URL.replace("49153", "0"),
            URL.replace("49153", "65536"),
            URL.replace("127.0.0.1", "localhost"),
            URL.replace("127.0.0.1", "127.0.0.1@other"),
            "https://host/mcp",
        ):
            with self.assertRaises(Hold):
                backend.parse_startup(valid.replace(URL, route), "codex")
        for name, token in tokens.items():
            line = f"export DASH_{name.upper()}_TOKEN={token}"
            for bad in (
                valid.replace(line, ""),
                valid + line,
                valid + f"export DASH_PILOT_TOKEN={secrets.token_hex(32)}",
                valid + f"codex: {token}",
                valid + "export DASH_CODEX_TOKEN=broken",
                valid + "export DASH_CODEX_TOKEN",
                valid.replace(line, line.removeprefix("export ")),
                valid.replace(line, line.replace("_TOKEN=", "_PILOT_TOKEN=")),
                valid.replace(line, f"{name}: {token}"),
                valid.replace(token, "A" * 64),
                valid.replace(token, token[:-1]),
                valid.replace(token, token + "a"),
                valid.replace(token, token + " extra"),
            ):
                with self.assertRaises(Hold):
                    backend.parse_startup(bad, "codex")
        with self.assertRaises(Hold):
            backend.parse_startup(valid.replace(tokens["claude"], tokens["codex"]), "claude")
        with self.assertRaises(Hold):
            backend.parse_startup(valid, "codex-pilot")

    def test_bounded_startup_and_deadline(self):
        with patch.object(backend, "STARTUP_LIMIT", 32):
            self.assertEqual(OrdinaryScript(self.root).actual().reason, "startup_limit")
        a, b = socket.socketpair()
        with a, b, self.assertRaises(Hold) as err:
            backend.startup(
                SimpleNamespace(stdout=a, stderr=b, exited=lambda: False),
                "codex",
                time.monotonic() + 0.02,
            )
        self.assertEqual(err.exception.code, "timeout")

    def test_ownership_before_sending_and_after_preflight(self):
        for fault in (
            "exited",
            "node",
            "pid",
            "port",
            "foreign",
            "extra",
            "missing",
            "duplicate_token",
            "same_token",
            "conflicting_example",
            "partial",
            "lost",
        ):
            with self.subTest(fault=fault):
                script = OrdinaryScript(self.root, fault)
                r = script.actual(proof=True)
                self.assertEqual(r.evidence, Evidence.HELD)
                self.assertFalse(r.add_sent or r.owner_match)
                if fault == "lost":
                    self.assertEqual([c["tool"] for c in script.calls], ["list_tasks"])
                else:
                    self.assertFalse(script.requests or r.configured)
                if fault == "exited":
                    self.assertEqual(r.reason, "dash_exited")

    def test_codex_read_only_and_exact_host_write(self):
        script = OrdinaryScript(self.root)
        r = script.actual()
        self.assertEqual(
            (r.backend, r.source, r.mode, r.tools),
            ("actual_dash_b45e389", "codex_app_server", "read_only", NAMES),
        )
        self.assertEqual(r.evidence, Evidence.INVENTORY)
        self.assertFalse(r.add_sent or r.owner_match or script.calls or script.helpers)
        self.assertEqual(
            [m["method"] for m in script.requests],
            ["initialize", "initialized", "account/read", "mcpServerStatus/list"],
        )
        script = OrdinaryScript(self.root)
        r = script.actual(proof=True)
        self.assertEqual(r.evidence, Evidence.QUEUED)
        self.assertEqual(r.mode, "codex_host_proof")
        self.assertTrue(r.preflight_absent and r.add_sent and r.owner_match)
        self.assertNotIn("server", asdict(r))
        self.assertIn("transport_only", r.reason)
        self.assertNotIn("turn/start", [m["method"] for m in script.requests])
        self.assertEqual(
            [p["tool"] for p in script.calls], ["list_tasks", "add_task", "list_tasks"]
        )
        detail = f"Disposable Dash transport check {r.target.operation_id}"
        for p in script.calls:
            self.assertEqual((p["server"], p["threadId"]), (NAME, THREAD))
            expected = BASE.copy()
            if p["tool"] == "add_task":
                expected.update(task_id=TASK, sentence=SENTENCE, detail=detail)
            else:
                expected.update(include_completed=True)
            self.assertEqual(p["arguments"], expected)
        self.assertEqual(
            r.task,
            {
                "agent": "codex",
                "task_id": TASK,
                "kind": "agent",
                "sentence": SENTENCE,
                "detail": detail,
                "status": "queued",
                "version": 1,
            },
        )
        again = OrdinaryScript(self.root).actual(proof=True)
        self.assertEqual(again.task["task_id"], TASK)
        self.assertNotEqual(again.task["detail"], detail)

    def test_conjunctive_schemas_and_exact_inventory(self):
        t = ActualTarget("codex", NAME, "codex", TASK)
        ordinary.inventory(t, catalog())
        tools = catalog()
        del tools["list_tasks"]["inputSchema"]["dependentSchemas"]["view"]
        with self.assertRaises(Hold):
            ordinary.inventory(t, tools)
        for bad_sentence in ("", " " * 12, "a" * 501):
            with patch.object(ordinary, "SENTENCE", bad_sentence), self.assertRaises(Hold):
                ordinary.inventory(t, catalog())
        for name, key, constraint in (
            ("list_tasks", "contract_version", {"enum": [2]}),
            ("add_task", "contract_version", {"const": True}),
            ("list_tasks", "contract_version", {"minimum": 2}),
            ("add_task", "kind", {"const": "human"}),
            ("list_tasks", "kind", {"type": "number"}),
            ("add_task", "detail", {"maxLength": 10}),
            ("add_task", "detail", {"maxLength": 2001}),
            ("add_task", "sentence", {"pattern": "."}),
            ("list_tasks", "include_completed", {"type": "integer"}),
            ("add_task", "sentence", {"allOf": [{"minLength": 1}, {"maxLength": 5}]}),
            ("add_task", "task_id", {"$ref": "untrusted"}),
            ("add_task", "task_id", {"pattern": "^[a-z]+$"}),
            ("add_task", "task_id", {"pattern": "^(.+)+$"}),
        ):
            tools = catalog()
            tools[name]["inputSchema"]["properties"][key].update(constraint)
            with self.assertRaises(Hold):
                ordinary.inventory(t, tools)
        for change in ("admission", "missing", "required", "missing_detail", "alias"):
            s = OrdinaryScript(self.root)
            schema = s.tools["add_task"]["inputSchema"]
            if change == "admission":
                s.tools["admission_identity"] = {"name": "admission_identity"}
            if change == "missing":
                del s.tools["heartbeat"]
            if change == "required":
                schema["required"].append("intake")
            if change == "missing_detail":
                del schema["properties"]["detail"]
            if change == "alias":
                s.tools["list_tasks"]["name"] = "list_all"
            self.assertEqual(s.actual(proof=True).evidence, Evidence.HELD)
            self.assertFalse(s.calls)

    def test_denials_and_preflight_do_not_add(self):
        for fault in (
            "account",
            "pending",
            "unsupported",
            "wrong_name",
            "redirect",
            "auth",
            "persistent",
            "thread_scope",
            "stale_id",
            "late_account",
            "existing",
            "partial_list",
            "wrong_preflight",
            "mixed_preflight",
            "old_preflight",
            "duplicate_reply",
            "diagnostic",
        ):
            with self.subTest(fault=fault):
                s = OrdinaryScript(self.root, fault)
                r = s.actual(proof=True)
                self.assertIn(r.evidence, (Evidence.HELD, Evidence.PENDING, Evidence.UNSUPPORTED))
                self.assertFalse(r.add_sent or r.owner_match or s.row)
                self.assertIsNone(r.task)

    def test_add_and_readback_ambiguity_never_retries(self):
        for fault in (
            "add_agent",
            "add_marker",
            "wrong_add",
            "mixed_add",
            "wrong_readback",
            "ok",
            "contract_version",
            "scope_conflict",
            "conflict",
            "claim",
            "ambiguous",
            "isError",
            "duplicate",
            "agent",
            "kind",
            "task_id",
            "status",
            "detail",
            "version",
            "bool",
            "sentence",
            "created_at",
            "shutdown",
        ):
            with self.subTest(fault=fault):
                s = OrdinaryScript(self.root, fault)
                r = s.actual(proof=True)
                self.assertEqual(r.evidence, Evidence.HELD)
                self.assertTrue(r.preflight_absent and r.add_sent)
                self.assertFalse(r.owner_match)
                self.assertIsNone(r.task)
                self.assertEqual(sum(p["tool"] == "add_task" for p in s.calls), 1)
                if fault == "ambiguous":
                    self.assertEqual(r.reason, "timeout")
                    self.assertEqual([p["tool"] for p in s.calls], ["list_tasks", "add_task"])
                if fault == "shutdown":
                    self.assertEqual(r.reason, "native_shutdown")

    def test_tool_specific_envelope_and_json_mirror(self):
        body = {"tasks": []}
        result = {"isError": False, "structuredContent": body}
        mirror = {"type": "text", "text": json.dumps(body)}
        self.assertEqual(ordinary.structured(result, "list_tasks"), body)
        self.assertEqual(ordinary.structured({**result, "content": [mirror]}, "list_tasks"), body)
        for bad in (
            {"structuredContent": body},
            {**result, "isError": 0},
            {**result, "isError": True},
            {**result, "content": [mirror, mirror]},
            {**result, "content": [{"type": "text", "text": "queued"}]},
            {**result, "content": [{"type": "text", "text": '{"tasks":[],"tasks":[]}'}]},
            {**result, "content": [{"type": "text", "text": '{"tasks":[{}]}'}]},
            {**result, "structuredContent": {"tasks": None}},
            {**result, "structuredContent": {"tasks": [], "created": True}},
            {**result, "_meta": {"error": "refused"}},
        ):
            with self.assertRaises((Hold, ValueError)):
                ordinary.structured(bad, "list_tasks")
        for wrong in ("add_task", "other"):
            with self.assertRaises(Hold):
                ordinary.structured(result, wrong)

    def test_one_complete_bounded_inventory_frame(self):
        data = b'{"id":"abc","jsonrpc":"2.0","result":{"tools":[]}}'
        frame = b"event: message\ndata: " + data + b"\n\n"
        for valid in (frame, frame.replace(b"\n", b"\r\n")):
            self.assertEqual(
                ordinary.inventory_message("text/event-stream", valid), json.loads(data)
            )
        for invalid in (
            data,
            frame[:-1],
            frame + frame,
            b"\n" + frame,
            frame + b"\n",
            frame.replace(b"message", b"ping"),
            frame.replace(b"message", b"message\nevent: message"),
            frame.replace(b"data: ", b"id: abc\ndata: "),
            frame.replace(b"data: ", b"data: {}\ndata: "),
            frame.replace(data, data + data),
            frame.replace(data, b'{"id":"a","id":"abc"}'),
            frame.replace(b"\n\n", b"\r\n\r\n"),
            frame.replace(b"abc", b"x" * ordinary.LIMIT),
        ):
            with self.assertRaises((Hold, ValueError)):
                ordinary.inventory_message("text/event-stream", invalid)

    def test_claude_native_health_plus_separate_scoped_host_inventory(self):
        s = OrdinaryScript(self.root)
        r = s.actual("claude")
        self.assertEqual(
            (r.backend, r.source, r.evidence, r.tools),
            (
                "actual_dash_b45e389",
                "claude_mcp_list_and_host_tools_list",
                Evidence.INVENTORY,
                NAMES,
            ),
        )
        self.assertTrue(r.cli_connected)
        self.assertFalse(r.add_sent or r.owner_match or s.requests or s.calls)
        self.assertEqual(
            s.helpers,
            [{"jsonrpc": "2.0", "id": r.target.operation_id, "method": "tools/list", "params": {}}],
        )
        for variant in ("json", "chunked"):
            s = OrdinaryScript(self.root, variant)
            self.assertEqual(s.actual("claude").evidence, Evidence.INVENTORY)
            self.assertEqual(len(s.helpers), 1)
            self.assertFalse(s.calls)
        s = OrdinaryScript(self.root)
        s.tools["list_tasks"]["inputSchema"]["properties"]["kind"]["const"] = "human"
        self.assertEqual(s.actual("claude").evidence, Evidence.HELD)
        self.assertEqual(len(s.helpers), 1)
        for fault in (
            "health",
            "wrong_url",
            "pending",
            "missing",
            "wrong_token",
            "truncated",
            "encoded",
            "location",
            "oversize",
            "short_chunk",
            "ambiguous_length",
            "multiple",
            "unfinished",
            "mislabeled_sse",
            "mislabeled_json",
            "mixed_type",
            "redirect",
            "stale_id",
            "rpc_error",
            "admission",
            "duplicate",
        ):
            with self.subTest(fault=fault):
                s = OrdinaryScript(self.root, fault)
                r = s.actual("claude")
                self.assertIn(r.evidence, (Evidence.HELD, Evidence.PENDING))
                self.assertFalse(r.add_sent or r.owner_match or r.tools or s.calls)
                expected = fault not in ("health", "wrong_url", "pending", "missing")
                self.assertEqual(r.cli_connected, expected)
                self.assertEqual(len(s.helpers), int(expected))
