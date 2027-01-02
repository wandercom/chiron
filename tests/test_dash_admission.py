"""Coder-authored critical invariant probes under TESTING T3. Do not change casually.

An unverified or replayed dispatch can launch a second credential-bearing worker and act on
the wrong assignment. Even an unlaunched dispatch can create durable work for a different
principal. Preserve the zero-write identity boundary and credential isolation.
They are synthetic development evidence, never independent acceptance. Repository metadata,
network sockets, process table and external executables are stand-ins. No providers run.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from factory_runtime import host_git, version
from factory_runtime.runs_location import prepare_runs
from harness import dash_admission, dash_client, lane_watchdog, run_record

TASK = b"synthetic-private-text-do-not-transmit"
TOKEN = "synthetic-only-sentinel"
OTHER = "other-synthetic-bearer"
ACTORS = {TOKEN: "robot-a", OTHER: "robot-b"}
ID = "dash-cbc959f869ba5818d798164b33e0a26bd09a22e0f6754834"
DIGEST = "sha256:" + hashlib.sha256(TASK).hexdigest()
CREATE = {"contract_version": 1, "kind": "agent", "task_id": ID,
          "sentence": f"Coordinate Factory assignment case-17 ({DIGEST})."}
LIST = {"contract_version": 1, "kind": "agent", "include_completed": True}


def write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data))
    path.chmod(0o600)


class Wire:
    """Drive the actual HTTP parser with isolated bytes, including the HTTP-200 error case."""

    def __init__(self, lab):
        self.lab = lab
        self.raw = b""

    def setsockopt(self, *args):
        pass

    def sendall(self, data):
        self.raw += data

    def close(self):
        pass

    def makefile(self, mode):
        headers, payload = self.raw.split(b"\r\n\r\n")
        assert headers.startswith(b"POST /mcp HTTP/1.1\r\n")
        auth, = re.findall(rb"Authorization: Bearer ([^\r\n]+)", headers)
        agent = ACTORS[auth.decode()]
        assert auth not in payload and TASK not in payload
        request = json.loads(payload)
        sessions = re.findall(rb"Mcp-Session-Id: ([^\r\n]+)", headers)
        if request["method"] == "initialize":
            assert not sessions
            self.lab.session = f"synthetic-session-{len(self.lab.connections)}"
            self.lab.auth = auth
        else:
            assert sessions == [self.lab.session.encode()] and auth == self.lab.auth
        reply_session = f"Mcp-Session-Id: {self.lab.session}\r\n"
        media = "application/json"
        name = request["method"]
        if request["method"] == "initialize":
            if getattr(self.lab, "redirect", False):
                return io.BytesIO(b"HTTP/1.1 307 Temporary Redirect\r\n"
                                  b"Location: http://other.invalid/mcp\r\n"
                                  b"Content-Length: 0\r\n\r\n")
            result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}}
        elif request["method"] == "notifications/initialized":
            return io.BytesIO(b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n")
        else:
            assert request["method"] == "tools/call"
            name = request["params"]["name"]
            arguments = request["params"]["arguments"]
            if name == "admission_identity":
                assert request["params"] == {"name": name, "arguments": {"contract_version": 1}}
                self.lab.identities.append(agent)
                now = int(time.time())
                binding = self.lab.session.encode() + b"\0" + request["id"].encode()
                result = {"structuredContent": {
                    "contract_version": 1, "authenticated": True,
                    "tenant": "lab", "instance": "loop-one", "principal": agent,
                    "binding_sha256": hashlib.sha256(binding).hexdigest(),
                    "issued_at": now, "expires_at": now + 30,
                }}
                self.lab.identify(result)
            elif name == "add_task":
                assert arguments == CREATE
                if self.lab.stores is not None:
                    self.lab.row = self.lab.stores[agent].setdefault(
                        ID, {**arguments, "agent": agent, "status": "queued", "version": 1})
                result = {"structuredContent": {"task": dict(self.lab.row)}}
            elif name == "update_task":
                assert arguments == {"task_id": ID, "contract_version": 1,
                                     "expected_version": self.lab.row["version"],
                                     "status": "in_progress"}
                self.lab.row.update(version=self.lab.row["version"] + 1, status="in_progress")
                result = {"structuredContent": {"task": dict(self.lab.row)}}
            else:
                assert name == "list_tasks" and arguments == LIST
                media = "text/event-stream"
                rows = ([self.lab.row] if self.lab.stores is None
                        else self.lab.stores[agent].values())
                result = {"structuredContent": {"tasks": [dict(row) for row in rows]}}
            if name != "admission_identity":
                self.lab.calls.append((name, arguments))
                self.lab.respond(name, result)
        envelope = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        if getattr(self.lab, "mismatch", False):
            envelope["id"] = "unrelated"
        body = json.dumps(envelope).encode()
        reply_session, body = self.lab.reply(name, reply_session, body)
        if name == "admission_identity" and getattr(self.lab, "event", ""):
            media = "text/event-stream"
            body = b"event: " + self.lab.event.encode() + b"\ndata: " + body + b"\n\n"
        elif media == "text/event-stream":
            body = b"event: message\ndata: " + body + b"\n\n"
        return io.BytesIO((f"HTTP/1.1 200 OK\r\n{reply_session}Content-Type: {media}\r\n"
                           f"Content-Length: {len(body)}\r\n\r\n").encode() + body)


class Lab:
    def __init__(self, tmp: Path, patch):
        # On macOS `create` links a new runs directory to `runs.noindex`; the owner contract
        # names the resolved run root, as every run identity does.
        runs = tmp / "runs"
        prepare_runs(runs)
        self.root = run_record.run_root(runs, "trial")
        self.repo = tmp / "target"
        self.repo.mkdir()
        self.owner = tmp / "controller"
        self.owner.mkdir(mode=0o700)
        self.contract = self.owner / "policy.json"
        self.policy = {
            "schema": "factory-dash/1", "transport": "dash-mcp-loopback/1",
            "entrypoint": str(Path(run_record.__file__).resolve()), "host": "lab-host",
            "client_sha256": hashlib.sha256(Path(dash_client.__file__).read_bytes()).hexdigest(),
            "run_root": str(self.root), "repository": str(self.repo), "resolved_commit": "1" * 40,
            "task_digest": DIGEST, "role": "resident", "tenant": "lab", "instance": "loop-one",
            "principal": "robot-a", "assignment_id": "case-17",
            "endpoint": "http://127.0.0.1:43177/mcp",
        }
        self.row = {**CREATE, "status": "queued", "agent": "robot-a", "version": 5}
        self.stores = None
        self.identities = []
        self.identify = lambda data: None
        self.reply = lambda name, session, body: (session, body)
        self.calls = []
        self.connections = []
        self.launches = []
        self.observations = []
        self.live = False
        self.respond = lambda name, data: None
        self.launch = lambda: None
        self.watchers = []
        patch.setattr(os, "environ", {
            "HOME": str(tmp), "USER": "synthetic", "PATH": "/synthetic",
            "FACTORY_VALIDATOR_AGENT": "codex", "FACTORY_ORCHESTRATOR_AGENT": "codex",
        })
        patch.setattr(socket, "gethostname", lambda: "lab-host")
        patch.setattr(socket, "create_connection", self.connect)
        patch.setattr(host_git, "run_host_git", lambda path, args:
                      str(path).encode() if "--show-toplevel" in args else b"1" * 40)
        patch.setattr(version, "build_identity", lambda: {
            "name": "Factory", "version": "1", "harness_schema": run_record.SCHEMA})
        patch.setattr(lane_watchdog, "process_snapshot", lambda: {})
        patch.setattr(shutil, "which", self.which)
        patch.setattr(subprocess, "run", self.tmux)
        patch.setattr(subprocess, "Popen", lambda argv, **kw: self.watchers.append(argv))

    @staticmethod
    def which(name, *, path=None):
        if "/" in name:
            return name if os.path.isfile(name) and os.access(name, os.X_OK) else None
        return "/synthetic/" + name

    def connect(self, address, timeout, source):
        self.connections.append(address)
        assert address == ("127.0.0.1", 43177) and 0 < timeout <= 8
        return Wire(self)

    def tmux(self, argv, **kwargs):
        assert argv[0] == "/synthetic/tmux"
        assert not any(token in repr((argv, kwargs)) for token in ACTORS)
        assert str(self.owner) not in repr((argv, kwargs))
        action = argv[3]
        self.observations.append(action)
        if action in ("new-session", "new-window"):
            role = argv[argv.index("-n") + 1]
            self.launches.append(role)
            self.launch()
            write(self.root / f"{role}-process.json", {
                "schema": "factory-worker-process/1", "slot": role, "status": "running",
                "worker": {"pid": 900 + len(self.launches), "started": "synthetic"},
                "wrapper": {"pid": 800 + len(self.launches), "started": "synthetic"},
            })
        rc = 1 if action == "has-session" and not self.live else 0
        return subprocess.CompletedProcess(argv, rc, stdout="validator\n",
                                           stderr="no server running")

    def create(self, required=True):
        if required:
            write(self.contract, self.policy)
            os.environ.update(FACTORY_REQUIRE_DASH="1", FACTORY_DASH_CONTRACT=str(self.contract),
                              FACTORY_DASH_DIGEST=hashlib.sha256(
                                  self.contract.read_bytes()).hexdigest())
            self.grant(1)
            token = self.owner / "dash.token"
            token.write_text(TOKEN)
            token.chmod(0o600)
        run_record.create(self.root.parent, self.root.name, self.repo, TASK)

    def grant(self, number, seat="all"):
        write(self.owner / "dispatch.json", {
            "schema": "factory-dash-dispatch/1", "generation": number, "seat": seat,
            "attempt": f"{number:032x}", "expires_at": int(time.time()) + 120,
            "policy_sha256": os.environ["FACTORY_DASH_DIGEST"],
            "token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
        })

    def change_bearer(self, token):
        (self.owner / "dash.token").write_text(token)
        path = self.owner / "dispatch.json"
        write(path, {**json.loads(path.read_text()),
                     "token_sha256": hashlib.sha256(token.encode()).hexdigest()})

    def snapshot(self):
        return {str(path.relative_to(self.root.parent.parent)):
                hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
                for base in (self.root.parent, self.owner) for path in base.rglob("*")}

    def start(self, seat=""):
        run_record.start(self.root.parent, self.root.name, seat)

    def events(self):
        return [json.loads(line) for line in (self.root / "events.jsonl").read_text().splitlines()]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    return Lab(tmp_path.resolve(), monkeypatch)


def test_valid_wrong_bearer_cannot_create_even_one_foreign_task(lab):
    lab.create()
    lab.stores = {"robot-a": {}, "robot-b": {}}
    lab.change_bearer(OTHER)  # valid protected token AND matching dispatch digest
    before = lab.snapshot()
    with pytest.raises(dash_client.DashError) as error:
        lab.start()
    assert lab.stores == {"robot-a": {}, "robot-b": {}}
    assert not lab.calls and lab.identities == ["robot-b"]
    assert error.value.state == "held" and "admission_identity" in str(error.value)
    assert OTHER not in str(error.value)
    assert lab.snapshot() == before and not lab.observations and not lab.watchers
    # An owner correction after a read-only refusal can still spend the original grant.
    lab.change_bearer(TOKEN)
    lab.start()
    assert lab.identities == ["robot-b", "robot-a"] and not lab.stores["robot-b"]
    assert lab.stores["robot-a"] == {
        ID: {**CREATE, "agent": "robot-a", "status": "in_progress", "version": 2}}
    assert lab.calls[1][1]["expected_version"] == 1
    assert lab.events()[-1]["generation"] == 1 and lab.events()[-1]["version"] == 2


@pytest.mark.parametrize("fault", [
    "stateless", "duplicate-session", "empty-session", "session-switch", "unsupported",
    "empty-inventory", "arbitrary-row", "empty", "missing", "denied", "business",
    "timeout", "conflict", "duplicate-key", "summary", "no-version", "version", "bool",
    "sse-refusal", "ambiguous-block",
    "anonymous", "missing-binding", "wrong-binding", "stale", "future", "expired",
    "long-lived", "bad-clock", "tenant", "instance", "case", "blank", "alias", "extra",
])
def test_identity_failure_preserves_all_stores_and_stops(lab, fault):
    lab.create()
    lab.stores = {"robot-a": {}, "robot-b": {}}
    write(lab.root / "lifecycle-terminal.json",
          {"outcome": "incomplete", "reason": "validator-exited", "teardown": "stopped"})
    (lab.root / "inbox-wake").mkdir()
    write(lab.root / "inbox-wake" / "stop.json", {"stopped": True})
    before = lab.snapshot()

    def reply(name, session, body):
        if name == "initialize":
            if fault == "stateless":
                session = ""
            elif fault == "duplicate-session":
                session += session
            elif fault == "empty-session":
                session = "Mcp-Session-Id: \r\n"
        if name == "admission_identity":
            if fault == "session-switch":
                session = "Mcp-Session-Id: other-synthetic-session\r\n"
            elif fault == "unsupported":
                message = json.loads(body)
                del message["result"]
                message["error"] = {"code": -32601, "message": TOKEN}
                body = json.dumps(message).encode()
            elif fault == "duplicate-key":
                body = body.replace(b'"tenant":', b'"tenant": "alien", "tenant":')
        return session, body

    def identify(result):
        proof = result["structuredContent"]
        if fault == "timeout":
            raise TimeoutError(TOKEN)
        replacements = {
            "empty-inventory": {"tasks": []}, "arbitrary-row": {"tasks": [lab.row]},
            "empty": {}, "missing": None,
        }
        if fault in replacements:
            result["structuredContent"] = replacements[fault]
        if fault == "denied":
            result["isError"] = True
        elif fault == "business":
            proof.update(ok=False, error=TOKEN)
        elif fault == "conflict":
            result["content"] = [{"type": "text", "text": json.dumps({"error": TOKEN})}]
        elif fault == "ambiguous-block":
            result["content"] = [{"type": "text", "text": json.dumps(proof), "isError": True}]
        elif fault == "sse-refusal":
            lab.event = "error"
        elif fault == "summary":
            result.clear()
            result["content"] = [{"type": "text", "text": "authenticated as robot-a"}]
        elif fault == "no-version":
            del proof["contract_version"]
        elif fault == "missing-binding":
            del proof["binding_sha256"]
        elif fault == "alias":
            proof["agent"] = proof.pop("principal")
        now = int(time.time())
        fields = {
            "version": {"contract_version": 2}, "bool": {"authenticated": 1},
            "anonymous": {"authenticated": False}, "wrong-binding": {"binding_sha256": "0" * 64},
            "stale": {"issued_at": now - 10, "expires_at": now + 10},
            "future": {"issued_at": now + 5}, "expired": {"expires_at": now},
            "long-lived": {"expires_at": now + 600}, "bad-clock": {"issued_at": float(now)},
            "tenant": {"tenant": "other"}, "instance": {"instance": "other"},
            "case": {"principal": "ROBOT-A"}, "blank": {"principal": ""},
            "extra": {"agent": "robot-b"},
        }
        proof.update(fields.get(fault, {}))

    lab.identify = identify
    lab.reply = reply
    with pytest.raises(dash_client.DashError) as error:
        lab.start()
    assert error.value.state == "held" and "admission_identity" in str(error.value)
    assert TOKEN not in str(error.value) and lab.session not in str(error.value)
    early = fault in ("stateless", "duplicate-session", "empty-session")
    assert lab.identities == ([] if early else ["robot-a"])
    assert lab.stores == {"robot-a": {}, "robot-b": {}} and not lab.calls
    assert lab.snapshot() == before and not lab.observations and not lab.watchers


def test_identity_must_be_fresh_for_restart_and_later_progress(lab, monkeypatch):
    lab.create()
    # Hold both replies in one clock second. Only request/session binding detects reuse.
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    first = {}
    lab.identify = first.update
    lab.start()
    assert lab.identities == ["robot-a"]
    calls, launches = list(lab.calls), list(lab.launches)
    lab.identify = lambda result: result.update(first)
    before = lab.snapshot()
    _, doc = run_record.load(lab.root.parent, lab.root.name)
    with pytest.raises(dash_client.DashError, match="admission_identity"):
        dash_admission.Controller(lab.root, doc).check()
    assert lab.snapshot() == before
    lab.grant(2, "orchestrator")
    lab.live = True
    lab.row.update(status="queued", version=7)
    before = lab.snapshot()
    with pytest.raises(dash_client.DashError, match="admission_identity"):
        lab.start("orchestrator")
    assert lab.snapshot() == before and lab.row["version"] == 7
    assert lab.identities == ["robot-a"] * 3
    assert lab.calls == calls and lab.launches == launches


def test_identity_check_releases_both_locks_without_writing(lab):
    from factory_runtime.storage import run_storage_lock

    lab.create()
    before = lab.snapshot()

    def inspect(result):
        # Read-only proof must not monopolize the launch locks or change local/remote state.
        with run_storage_lock(lab.root), run_storage_lock(lab.root, lifecycle=True):
            assert not lab.calls and lab.snapshot() == before
        result["content"] = [{"type": "text", "text": json.dumps(result["structuredContent"])}]

    lab.identify = inspect
    lab.event = "message"
    # MCP pins the server-issued session on requests even without repeat response headers.
    lab.reply = lambda name, session, body: (session if name == "initialize" else "", body)
    lab.start()
    assert lab.identities == ["robot-a"] and lab.events()[-1]["kind"] == "dash-process-start"


@pytest.mark.parametrize("phase", ["before-fence", "after-add", "before-launch"])
def test_identity_expiration_stops_the_next_effect(lab, monkeypatch, phase):
    lab.create()
    lab.stores = {"robot-a": {}, "robot-b": {}}
    stop = lab.root / "lifecycle-terminal.json"
    write(stop, {"outcome": "incomplete", "reason": "validator-exited", "teardown": "stopped"})
    before = lab.snapshot()
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    current = dash_admission.Controller._current
    start = run_record._start_locked

    def after_proof(controller):
        nonlocal now
        current(controller)
        if phase == "before-fence":
            now += 31

    def respond(tool, result):
        nonlocal now
        if phase == "after-add" and tool == "add_task":
            now += 31

    def after_readback(*args, **kwargs):
        nonlocal now
        if phase == "before-launch":
            now += 31
        start(*args, **kwargs)

    monkeypatch.setattr(dash_admission.Controller, "_current", after_proof)
    monkeypatch.setattr(run_record, "_start_locked", after_readback)
    lab.respond = respond
    with pytest.raises(dash_client.DashError, match="expired"):
        lab.start()
    assert stop.exists() and not lab.watchers
    assert set(lab.observations) <= {"has-session"}
    assert len(lab.calls) == {"before-fence": 0, "after-add": 1, "before-launch": 3}[phase]
    if phase == "before-fence":
        assert not lab.observations
        assert lab.snapshot() == before and lab.stores == {"robot-a": {}, "robot-b": {}}
    else:
        assert lab.events()[-1]["kind"] == "dash-held"
        assert lab.stores["robot-a"][ID]["version"] == (1 if phase == "after-add" else 2)


@pytest.mark.parametrize(("tool", "count"),
                         [("add_task", 1), ("update_task", 2), ("list_tasks", 3)])
def test_session_change_after_mutation_retains_unknown_fence(lab, tool, count):
    lab.create()
    lab.stores = {"robot-a": {}, "robot-b": {}}

    def reply(name, session, body):
        if name == tool:
            session = "Mcp-Session-Id: other-synthetic-session\r\n"
        return session, body

    lab.reply = reply
    with pytest.raises(dash_client.DashError, match="unknown"):
        lab.start()
    assert lab.events()[-1]["kind"] == "dash-unknown"
    assert lab.stores["robot-a"][ID]["version"] == (1 if count == 1 else 2)
    assert not lab.stores["robot-b"] and set(lab.observations) <= {"has-session"}
    with pytest.raises(dash_client.DashError, match="unknown"):
        lab.start()
    assert len(lab.calls) == count and lab.identities == ["robot-a"] and not lab.watchers


def test_receipt_precedes_launch_and_generation_cannot_replay(lab, capsys):
    lab.create()

    def observe():
        rows = lab.events()
        assert [r["kind"] for r in rows] == [
            "dash-admission-attempt", "dash-receipt", "dash-dispatch-attempt"]
        receipt = rows[1]
        assert receipt["task_id"] == ID and receipt["principal"] == "robot-a"
        assert receipt["version"] == 6 and receipt["status"] == "in_progress"
        assert receipt["operation_id"] == rows[2]["operation_id"]
        assert re.fullmatch("[a-f0-9]{64}", receipt["creation_sha256"])
        assert re.fullmatch("[a-f0-9]{64}", receipt["identity_sha256"])
        assert receipt["identity_expires_at"] - receipt["identity_issued_at"] == 30
        assert lab.session not in repr(rows)
        with pytest.raises(BlockingIOError):
            lab.start()

    lab.launch = observe
    lab.start()
    assert lab.launches == ["validator", "orchestrator"]
    assert lab.identities == ["robot-a"]
    assert [name for name, _ in lab.calls] == ["add_task", "update_task", "list_tasks"]
    assert lab.events()[-1]["kind"] == "dash-process-start"
    assert ID in capsys.readouterr().out
    for role in lab.launches:
        launcher, = (lab.root / role).glob("launch-*.sh")
        text = launcher.read_text()
        assert ID in text and "--ask-for-approval on-request" in text
        assert "bypass-approvals" not in text and str(lab.owner) not in text
    for path in lab.root.rglob("*"):
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes()
            assert lab.session.encode() not in path.read_bytes()
    for seat in ("", "orchestrator"):
        with pytest.raises(dash_client.DashError):
            lab.start(seat)
    assert len(lab.calls) == 3 and len(lab.launches) == 2


@pytest.mark.parametrize("fault", ["running", "foreign", "sentence", "id", "kind", "version",
                                   "update", "stale", "duplicate", "missing", "business",
                                   "foreign-read", "error-text", "summary", "timeout",
                                   "tool-error", "tenant", "wrong-claim", "wrong-read-status"])
def test_unproven_claim_cannot_reopen_or_dispatch(lab, fault):
    lab.create()
    terminal = lab.root / "lifecycle-terminal.json"
    write(terminal, {"outcome": "incomplete", "reason": "validator-exited", "teardown": "stopped"})
    inbox = lab.root / "inbox-wake"
    inbox.mkdir()
    write(inbox / "stop.json", {"stopped": True})

    def respond(tool, result):
        data = result["structuredContent"]
        if tool == "add_task":
            bad = {"running": {"status": "in_progress"}, "foreign": {"agent": "robot-b"},
                   "sentence": {"sentence": "other"}, "id": {"task_id": "wrong"},
                   "kind": {"kind": "human"}, "version": {"version": True}}
            data["task"].update(bad.get(fault, {}))
        elif tool == "update_task":
            if fault == "timeout":
                raise TimeoutError(TOKEN)
            if fault == "update":
                data["task"]["version"] += 1
            elif fault == "wrong-claim":
                data["task"]["agent"] = "robot-b"
            elif fault == "tool-error":
                result["isError"] = True
        else:
            rows = data["tasks"]
            if fault == "stale":
                rows[0]["version"] -= 1
            elif fault == "duplicate":
                rows.append(dict(rows[0]))
            elif fault == "missing":
                rows.clear()
            elif fault == "foreign-read":
                rows[0]["agent"] = "robot-b"
            elif fault == "tenant":
                data["tenant"] = "other"
            elif fault == "wrong-read-status":
                rows[0]["status"] = "completed"
            elif fault == "business":
                data.update(ok=False, error=TOKEN)
            elif fault == "error-text":
                result["content"] = [{"type": "text", "text": json.dumps({"error": TOKEN})}]
            elif fault == "summary":
                result.clear()
                result["content"] = [{"type": "text", "text": "task claimed"}]

    lab.respond = respond
    with pytest.raises(dash_client.DashError) as caught:
        lab.start()
    calls = list(lab.calls)
    assert TOKEN not in str(caught.value) and TOKEN not in repr(lab.events())
    if fault in {"running", "foreign", "sentence", "id", "kind", "version"}:
        assert len(calls) == 1
    elif fault in {"update", "wrong-claim", "timeout", "tool-error"}:
        assert len(calls) == 2
    else:
        assert len(calls) == 3
    lab.respond = lambda name, result: None
    with pytest.raises(dash_client.DashError):
        lab.start()
    assert lab.calls == calls and not lab.watchers
    assert set(lab.observations) <= {"has-session"}
    assert terminal.is_file() and (inbox / "stop.json").is_file()
    assert not (lab.root / "validator").exists()


def test_ambiguous_start_is_never_retried(lab):
    lab.create()

    def lost_response():
        raise subprocess.TimeoutExpired("synthetic", 1)

    lab.launch = lost_response
    with pytest.raises(dash_client.DashError) as error:
        lab.start()
    assert error.value.state == "unknown"
    assert [row["kind"] for row in lab.events()][-2:] == ["dash-dispatch-attempt", "dash-unknown"]
    # Changing the requested generation cannot settle an ambiguous launch.
    lab.grant(2)
    with pytest.raises(dash_client.DashError, match="unknown"):
        lab.start()
    assert lab.launches == ["validator"] and len(lab.calls) == 3
    assert not lab.watchers


def test_pending_fence_survives_controller_loss(lab):
    lab.create()
    _, doc = run_record.load(lab.root.parent, lab.root.name)
    # Stop at the durable boundary, without the exception handler or completion callback.
    controller = dash_admission.Controller(lab.root, doc)
    controller.select("")
    # Exercise the same two dispatch stages, but deliberately never register a start
    # or invoke normal error cleanup, as if the controller vanished at this boundary.
    controller.guard = None
    version = controller.admit()
    assert lab.events()[-1]["kind"] == "dash-admission-attempt"
    with dash_admission._locked(lab.root):
        controller._commit(version)
    assert lab.events()[-1]["kind"] == "dash-dispatch-attempt"
    with pytest.raises(dash_client.DashError, match="unknown"):
        lab.start()
    assert len(lab.calls) == 3 and not lab.launches


def test_fresh_restart_and_progress_stay_on_one_task(lab, monkeypatch, capsys):
    lab.create()
    lab.start()
    initial = lab.events()[-1]
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.row.update(status="queued", version=7)  # explicit external requeue
    lab.start("orchestrator")
    resumed = lab.events()[-1]
    assert resumed["operation_id"] != initial["operation_id"]
    assert resumed["task_id"] == initial["task_id"] == ID
    assert resumed["version"] == 8 and resumed["generation"] == 2
    assert lab.launches == ["validator", "orchestrator", "orchestrator"]
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["run_record.py", "dash-check", "--runs", str(lab.root.parent),
                                     "--run", lab.root.name])
    assert run_record.main() == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "dash-progress"
    lab.row.update(agent="robot-b")
    assert run_record.main() == 70
    assert "Dash admission held" in capsys.readouterr().err
    assert lab.calls[-2:] == [("list_tasks", LIST)] * 2
    blocked = lab.events()[-1]
    assert blocked["kind"] == "dash-blocked" and blocked["task_id"] == ID
    assert blocked["principal"] == "robot-a" and blocked["version"] == 8


@pytest.mark.parametrize("fault", ["selector", "policy", "token", "expiry", "fence", "marker",
                                   "task", "entry", "generation", "unbound", "replaced",
                                   "symlink", "downgrade", "wrong-rpc", "redirect"])
def test_missing_proof_never_falls_back_to_an_ordinary_start(lab, fault):
    lab.create(required=fault != "unbound")
    if fault == "selector":
        for key in ("FACTORY_REQUIRE_DASH", "FACTORY_DASH_CONTRACT", "FACTORY_DASH_DIGEST"):
            os.environ.pop(key)
    elif fault == "policy":
        write(lab.contract, {**lab.policy, "principal": "robot-b"})
    elif fault == "token":
        (lab.owner / "dash.token").chmod(0o644)
    elif fault == "replaced":
        (lab.owner / "dash.token").write_text("rotated-synthetic")
    elif fault == "symlink":
        token = lab.owner / "dash.token"
        token.rename(lab.owner / "copy")
        token.symlink_to(lab.owner / "copy")
    elif fault == "downgrade":
        os.environ["FACTORY_REQUIRE_DASH"] = "0"
    elif fault == "wrong-rpc":
        lab.mismatch = True
    elif fault == "redirect":
        lab.redirect = True
    elif fault == "expiry":
        path = lab.owner / "dispatch.json"
        write(path, {**json.loads(path.read_text()), "expires_at": 1})
    elif fault == "fence":
        (lab.owner / f"{ID}.json").unlink()
    elif fault == "marker":
        (lab.root / "lifecycle-dash.json").unlink()
    elif fault == "task":
        (lab.root / "TASK.md").write_text("other")
    elif fault == "entry":
        lab.grant(1, "orchestrator")
    elif fault == "generation":
        lab.grant(2)
    else:
        os.environ["FACTORY_REQUIRE_DASH"] = "1"
    with pytest.raises(ValueError):
        lab.start()
    assert not lab.calls and not lab.observations and not lab.watchers
    assert lab.connections == ([("127.0.0.1", 43177)] if fault in {"wrong-rpc", "redirect"} else [])


@pytest.mark.parametrize(("field", "value"), [
    ("endpoint", "http://127.0.0.1:43177@other.invalid/mcp"),
    ("endpoint", "http://localhost:43177/mcp"), ("endpoint", "http://127.0.0.1:43177/mcp?url=x"),
    ("host", "other"), ("task_digest", "0" * 64), ("entrypoint", "/other"),
    ("client_sha256", "0" * 64), ("transport", "shell"), ("command", "other"),
    ("sentence", "injected"), ("source", "native"), ("token", TOKEN),
])
def test_invalid_scope_cannot_install_a_run_binding(lab, field, value):
    lab.policy[field] = value
    with pytest.raises(dash_client.DashError) as caught:
        lab.create()
    assert TOKEN not in str(caught.value)
    assert not lab.root.exists() and not lab.calls


def test_receipt_loss_before_reopen_cannot_dispatch(lab, monkeypatch):
    lab.create()
    stop = lab.root / "lifecycle-terminal.json"
    write(stop, {"outcome": "incomplete", "reason": "validator-exited", "teardown": "stopped"})
    original = run_record._start_locked

    def damage(*args, **kwargs):
        (lab.root / "events.jsonl").write_bytes(b"")
        original(*args, **kwargs)

    monkeypatch.setattr(run_record, "_start_locked", damage)
    with pytest.raises(dash_client.DashError):
        lab.start()
    assert stop.exists() and not lab.launches and not lab.watchers


def test_ordinary_start_does_not_require_or_expose_dash(lab):
    lab.create(required=False)
    lab.start()
    assert not lab.calls and not lab.connections and not lab.identities
    assert lab.launches == ["validator", "orchestrator"]
    assert "dash_admission" not in run_record.read_json(lab.root / "harness.json")
    assert not (lab.root / "lifecycle-dash.json").exists()
    for script in lab.root.glob("*/launch-*.sh"):
        assert "Dash task" not in script.read_text()


@pytest.mark.parametrize("loss", ["dash-receipt", "dash-dispatch-attempt", "dash-process-start"])
def test_journal_failure_cannot_mint_a_reusable_launch(lab, monkeypatch, loss):
    lab.create()
    append = run_record.append_record

    def interrupted(path, payload, **options):
        if json.loads(payload)["kind"] == loss:
            raise OSError("synthetic journal fault")
        return append(path, payload, **options)

    monkeypatch.setattr(run_record, "append_record", interrupted)
    with pytest.raises(dash_client.DashError, match="unknown"):
        lab.start()
    before = list(lab.launches)
    if loss == "dash-process-start":
        assert before == ["validator", "orchestrator"]
    else:
        assert set(lab.observations) <= {"has-session"}
    monkeypatch.setattr(run_record, "append_record", append)
    with pytest.raises(dash_client.DashError):
        lab.start()
    assert lab.launches == before and len(lab.calls) == 3


def test_expired_readback_dies_before_reopen(lab, monkeypatch):
    lab.create()
    stopped = lab.root / "lifecycle-terminal.json"
    write(stopped, {"outcome": "incomplete", "reason": "validator-exited", "teardown": "stopped"})
    monkeypatch.setattr(dash_admission, "MAX_PROOF_AGE", 0.0)
    with pytest.raises(dash_client.DashError, match="expired"):
        lab.start()
    assert len(lab.calls) == 3 and stopped.exists()
    assert set(lab.observations) <= {"has-session"}


def test_a_prior_worker_receipt_cannot_attest_a_restart(lab, monkeypatch):
    lab.create()
    lab.start()
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.row.update(status="queued", version=7)
    previous = (lab.root / "orchestrator-process.json").read_bytes()

    def stale(argv, **kw):
        result = lab.tmux(argv, **kw)
        if argv[3] == "wait-for":
            (lab.root / "orchestrator-process.json").write_bytes(previous)
        return result

    monkeypatch.setattr(subprocess, "run", stale)
    with pytest.raises(dash_client.DashError, match="unknown"):
        lab.start("orchestrator")
    assert lab.events()[-1]["kind"] == "dash-unknown"
    assert "kill-session" not in lab.observations
    assert "kill-window" in lab.observations


def test_unrelated_event_does_not_displace_a_durable_receipt(lab, monkeypatch):
    lab.create()
    append = run_record.append_record

    def interleaved(path, payload, **options):
        if json.loads(payload)["kind"] == "dash-receipt":
            append(path, b'{"kind":"synthetic-observer"}\n')
        return append(path, payload, **options)

    monkeypatch.setattr(run_record, "append_record", interleaved)
    lab.start()
    assert [r["kind"] for r in lab.events()] == [
        "dash-admission-attempt", "synthetic-observer", "dash-receipt",
        "dash-dispatch-attempt", "dash-process-start",
    ]
    assert lab.launches == ["validator", "orchestrator"] and len(lab.calls) == 3


@pytest.mark.parametrize("case", ["absent", "unreadable", "duplicate", "window-read-failed"])
def test_restart_preflight_preserves_unspent_generation(lab, monkeypatch, case):
    lab.create()
    lab.start()
    lab.live = case != "absent"
    lab.grant(2, "orchestrator")
    lab.row.update(status="queued", version=7)
    before = lab.snapshot()
    counts = (len(lab.connections), len(lab.calls), len(lab.launches))

    def ineligible(argv, **kw):
        if argv[3] == "has-session" and case == "unreadable":
            return subprocess.CompletedProcess(argv, 1, "", "server inaccessible")
        if argv[3] == "list-windows":
            if case == "duplicate":
                return subprocess.CompletedProcess(argv, 0, "orchestrator\n", "")
            if case == "window-read-failed":
                return subprocess.CompletedProcess(argv, 1, "", "unknown window list")
        return lab.tmux(argv, **kw)

    monkeypatch.setattr(subprocess, "run", ineligible)
    with pytest.raises(ValueError, match="session is gone|could not be read|still has its"):
        lab.start("orchestrator")
    assert (len(lab.connections), len(lab.calls), len(lab.launches)) == counts
    assert lab.snapshot() == before
    assert (lab.row["status"], lab.row["version"]) == ("queued", 7)


def test_seat_disappearance_after_claim_is_held_without_second_start(lab):
    lab.create()
    lab.start()
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.row.update(status="queued", version=7)
    before = tuple(lab.launches)
    count = len(lab.calls)

    def disappear(tool, reply):
        if tool == "update_task":
            lab.live = False

    lab.respond = disappear
    with pytest.raises(dash_client.DashError, match="inspect task and processes"):
        lab.start("orchestrator")
    assert tuple(lab.launches) == before
    assert [kind for kind, _ in lab.calls[count:]].count("update_task") == 1
    assert lab.events()[-1]["kind"] == "dash-unknown"
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start("orchestrator")
    assert tuple(lab.launches) == before

@pytest.mark.parametrize("condition", ["missing", "occupied", "unknown"])
def test_whole_run_preflight_retries_the_same_unspent_grant(lab, monkeypatch, condition):
    lab.create()
    lab.stores = {"robot-a": {}, "robot-b": {}}
    before = lab.snapshot()
    with monkeypatch.context() as local:
        if condition == "missing":
            local.setattr(shutil, "which", lambda name, **kw: None)
        elif condition == "occupied":
            lab.live = True
        else:
            def unknown(argv, **kw):
                assert argv[3] == "has-session"
                return subprocess.CompletedProcess(argv, 1, "", "private socket unavailable")
            local.setattr(subprocess, "run", unknown)
        with pytest.raises(ValueError):
            lab.start()
    assert lab.snapshot() == before
    assert not lab.calls and not lab.launches and not lab.watchers
    assert lab.stores == {"robot-a": {}, "robot-b": {}}
    assert lab.identities == ([] if condition == "missing" else ["robot-a"])

    lab.live = False
    lab.start()
    assert [tool for tool, _ in lab.calls] == ["add_task", "update_task", "list_tasks"]
    assert lab.launches == ["validator", "orchestrator"]
    assert lab.events()[-1]["generation"] == 1


def test_whole_run_session_appearing_after_claim_is_held_before_launch(lab):
    lab.create()
    lab.stores = {"robot-a": {}, "robot-b": {}}

    def appear(tool, reply):
        if tool == "update_task":
            lab.live = True

    lab.respond = appear
    with pytest.raises(dash_client.DashError, match="inspect task and processes"):
        lab.start()
    assert not lab.launches and not lab.watchers
    assert [kind for kind, _ in lab.calls].count("update_task") == 1
    assert lab.events()[-1]["kind"] == "dash-unknown"
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start()
    assert not lab.launches


def _selected_coordinators(lab):
    os.environ.update(
        FACTORY_VALIDATOR_AGENT="codex", FACTORY_VALIDATOR_MODEL="fixture-validator",
        FACTORY_ORCHESTRATOR_AGENT="muse", FACTORY_ORCHESTRATOR_MODEL="fixture-orchestrator",
    )
    lab.stores = {"robot-a": {}, "robot-b": {}}


def _assert_one_exact_attempt(lab, validator="/synthetic/codex", orchestrator="/synthetic/muse"):
    assert [tool for tool, _ in lab.calls] == ["add_task", "update_task", "list_tasks"]
    assert lab.launches == ["validator", "orchestrator"]
    for role, command, model in (
        ("validator", validator, "fixture-validator"),
        ("orchestrator", orchestrator, "fixture-orchestrator"),
    ):
        launcher, = (lab.root / role).glob("launch-*.sh")
        invoked = shlex.split(launcher.read_text().splitlines()[-1])
        native = invoked[invoked.index("--") + 1:]
        assert native[0] == command
        assert native[native.index("--model") + 1] == model
    assert lab.events()[-1]["kind"] == "dash-process-start"
    assert lab.events()[-1]["generation"] == 1
    assert (lab.stores["robot-a"][ID]["status"], lab.stores["robot-a"][ID]["version"]) == (
        "in_progress", 2,
    )
    before = lab.snapshot()
    with pytest.raises(dash_client.DashError, match="generation already spent"):
        lab.start()
    assert lab.snapshot() == before and len(lab.calls) == 3 and len(lab.launches) == 2


@pytest.mark.parametrize(("condition", "message"), [
    ("codex", "validator executable is unavailable: codex"),
    ("muse", "orchestrator executable is unavailable: muse"),
    ("metered", "resident coordination uses the signed-in plan"),
    ("invalid-billing", "FACTORY_SEAT_BILLING must be plan or metered"),
    ("unsupported", "no resident CLI adapter"),
])
def test_whole_run_static_prerequisites_do_not_spend_original_grant(
    lab, monkeypatch, condition, message,
):
    _selected_coordinators(lab)
    lab.create()
    before = lab.snapshot()
    which = shutil.which
    with monkeypatch.context() as local:
        if condition in {"codex", "muse"}:
            local.setattr(shutil, "which",
                          lambda name, **kw: None if name == condition else which(name, **kw))
        elif condition == "unsupported":
            local.setenv("FACTORY_ORCHESTRATOR_AGENT", "not-a-native-fixture")
        else:
            local.setenv("FACTORY_SEAT_BILLING", condition)
        with pytest.raises(dash_client.DashError, match=message):
            lab.start()
    assert lab.snapshot() == before
    assert lab.stores == {"robot-a": {}, "robot-b": {}}
    assert not lab.calls and not lab.launches and not lab.watchers
    lab.start()
    _assert_one_exact_attempt(lab)


def test_retargeted_retained_coordinator_does_not_use_path_or_spend_grant(lab, tmp_path):
    _selected_coordinators(lab)
    wrappers = tmp_path / "retained-wrappers"
    wrappers.mkdir()
    original, replacement = tmp_path / "fixture-first", tmp_path / "fixture-second"
    for script in (original, replacement):
        script.write_text("#!/bin/sh\nexit 23\n")
        script.chmod(0o700)
    retained = wrappers / "muse"
    retained.symlink_to(original)
    os.environ["FACTORY_AGENT_BIN"] = str(wrappers)
    lab.create()
    retained.unlink()
    retained.symlink_to(replacement)
    before = lab.snapshot()
    with pytest.raises(dash_client.DashError, match="retargeted muse"):
        lab.start()
    assert lab.snapshot() == before
    assert lab.stores == {"robot-a": {}, "robot-b": {}}
    assert not lab.calls and not lab.launches and not lab.watchers
    retained.unlink()
    retained.symlink_to(original)
    lab.start()
    _assert_one_exact_attempt(lab, orchestrator=str(retained))


@pytest.mark.parametrize("next_path", [None, "/synthetic/alternate-muse"])
def test_whole_run_post_claim_executable_loss_is_held_and_cannot_fall_back(
    lab, monkeypatch, next_path,
):
    _selected_coordinators(lab)
    lab.create()
    which = shutil.which

    def changed(tool, _reply):
        if tool == "update_task":
            monkeypatch.setattr(
                shutil, "which",
                lambda name, **kw: next_path if name == "muse" else which(name, **kw),
            )

    lab.respond = changed
    with pytest.raises(dash_client.DashError, match="inspect task and processes"):
        lab.start()
    assert not lab.launches and not lab.watchers
    assert [tool for tool, _ in lab.calls].count("update_task") == 1
    assert (lab.stores["robot-a"][ID]["status"], lab.stores["robot-a"][ID]["version"]) == (
        "in_progress", 2,
    )
    assert lab.events()[-1]["kind"] == "dash-unknown"
    assert lab.events()[-1]["generation"] == 1
    assert all(row["kind"] != "dash-process-start" for row in lab.events())
    monkeypatch.setattr(shutil, "which", which)
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start()
    assert not lab.launches


@pytest.mark.parametrize("fault", ["missing", "billing", "unsupported", "resources"])
def test_selected_seat_static_readiness_preserves_grant(lab, monkeypatch, fault):
    _selected_coordinators(lab)
    lab.create()
    lab.start()
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.row.update(status="queued", version=7)
    before = lab.snapshot()
    counts = (len(lab.calls), len(lab.launches), len(lab.watchers))
    which = shutil.which
    with monkeypatch.context() as local:
        if fault == "missing":
            local.setattr(shutil, "which",
                          lambda name, **kw: None if name == "muse" else which(name, **kw))
            message = "orchestrator executable is unavailable"
        elif fault == "billing":
            local.setenv("FACTORY_SEAT_BILLING", "metered")
            message = "resident coordination uses the signed-in plan"
        elif fault == "unsupported":
            local.setenv("FACTORY_ORCHESTRATOR_AGENT", "not-a-native-fixture")
            message = "no resident CLI adapter"
        else:
            local.setenv("FACTORY_HOME", "")
            message = "FACTORY_HOME is empty"
        with pytest.raises(dash_client.DashError, match=message):
            lab.start("orchestrator")
    assert lab.snapshot() == before
    assert (len(lab.calls), len(lab.launches), len(lab.watchers)) == counts
    assert (lab.row["status"], lab.row["version"]) == ("queued", 7)
    # Only the selected seat is a launch prerequisite.
    monkeypatch.setattr(shutil, "which",
                        lambda name, **kw: None if name == "codex" else which(name, **kw))
    lab.start("orchestrator")
    assert lab.launches == ["validator", "orchestrator", "orchestrator"]
    assert lab.events()[-1]["generation"] == 2
    assert (lab.row["status"], lab.row["version"]) == ("in_progress", 8)
    with pytest.raises(dash_client.DashError, match="generation already spent"):
        lab.start("orchestrator")
    assert lab.launches == ["validator", "orchestrator", "orchestrator"]


def test_whole_run_empty_resources_do_not_spend_grant(lab, monkeypatch):
    _selected_coordinators(lab)
    lab.create()
    before = lab.snapshot()
    with monkeypatch.context() as local:
        local.setenv("FACTORY_HOME", "")
        with pytest.raises(dash_client.DashError, match="FACTORY_HOME is empty"):
            lab.start()
    assert lab.snapshot() == before and not lab.calls and not lab.launches
    lab.start()
    _assert_one_exact_attempt(lab)


@pytest.mark.parametrize("only", ["", "orchestrator"])
def test_resources_disappearing_after_claim_stay_spent(lab, monkeypatch, only):
    _selected_coordinators(lab)
    lab.create()
    if only:
        lab.start()
        lab.live = True
        lab.grant(2, only)
        lab.row.update(status="queued", version=7)
    launches = list(lab.launches)

    def changed(tool, _reply):
        if tool == "update_task":
            monkeypatch.setenv("FACTORY_HOME", "")

    lab.respond = changed
    with pytest.raises(dash_client.DashError, match="inspect task and processes"):
        lab.start(only)
    assert lab.launches == launches
    assert lab.events()[-1]["kind"] == "dash-unknown"
    monkeypatch.delenv("FACTORY_HOME")
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start(only)
    assert lab.launches == launches


@pytest.mark.parametrize("expiry", ["identity", "grant", "monotonic", "none"])
@pytest.mark.parametrize("phase", ["first", "second", "restart"])
def test_final_coordinator_readiness_does_not_extend_proof(lab, monkeypatch, phase, expiry):
    # Model elapsed time explicitly from before setup, not from a live wall-clock
    # sample after potentially slow fixture creation or previous pane registration.
    wall, monotonic = 1_900_000_000.25, 100.0
    monkeypatch.setattr(time, "time", lambda: wall)
    monkeypatch.setattr(time, "monotonic", lambda: monotonic)
    _selected_coordinators(lab)
    lab.create()
    only = "orchestrator" if phase == "restart" else ""
    if only:
        lab.start()
        lab.live = True
        lab.grant(2, only)
        lab.row.update(status="queued", version=7)
    previous = list(lab.launches)
    previous_calls = len(lab.calls)
    if expiry == "grant":
        path = lab.owner / "dispatch.json"
        grant = json.loads(path.read_text())
        write(path, {**grant, "expires_at": int(wall) + 5})

    check = run_record._check_coordinator_readiness
    def after_readiness(*args, **kwargs):
        nonlocal wall, monotonic
        check(*args, **kwargs)
        # Only the direct per-pane readiness check, not the guard's earlier
        # check, simulates the final readiness call consuming the proof.
        if not kwargs.get("materialized"):
            return
        if ((phase == "second" and lab.launches == ["validator"])
                or (phase != "second" and lab.launches == previous)):
            if expiry == "identity":
                wall += 31
            elif expiry == "grant":
                wall += 6
            elif expiry == "monotonic":
                monotonic += 31

    monkeypatch.setattr(run_record, "_check_coordinator_readiness", after_readiness)
    if expiry == "none":
        lab.start(only)
        assert lab.events()[-1]["kind"] == "dash-process-start"
        assert lab.launches == previous + ([only] if only else ["validator", "orchestrator"])
        return
    initial_wall, initial_monotonic = wall, monotonic
    with pytest.raises(dash_client.DashError, match="expired|inspect task and processes"):
        lab.start(only)
    assert lab.launches == previous + (["validator"] if phase == "second" else [])
    assert len(lab.calls) == previous_calls + 3
    assert lab.events()[-1]["kind"] in {"dash-held", "dash-unknown"}
    assert lab.events()[-1]["generation"] == (2 if only else 1)
    assert len([row for row in lab.events() if row["kind"] == "dash-process-start"]) == bool(only)
    wall, monotonic = initial_wall, initial_monotonic
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start(only)
    assert lab.launches == previous + (["validator"] if phase == "second" else [])


@pytest.mark.parametrize("only", ["", "orchestrator"])
@pytest.mark.parametrize("model", ["", "invalid fixture\nname"])
def test_ollama_static_model_syntax_refuses_before_grant_spent(lab, monkeypatch, only, model):
    _selected_coordinators(lab)
    lab.create()
    if only:
        lab.start()
        lab.live = True
        lab.grant(2, only)
        lab.row.update(status="queued", version=7)
    role = only or "validator"
    monkeypatch.setenv(f"FACTORY_{role.upper()}_AGENT", "ollama")
    monkeypatch.setenv(f"FACTORY_{role.upper()}_MODEL", model)
    calls, launches = list(lab.calls), list(lab.launches)
    before = lab.snapshot()
    probes = []

    def fixture_run(argv, **kwargs):
        if argv[0] == "bash":
            probes.append(argv[-1])
            code = 0 if re.fullmatch(r"[A-Za-z0-9._:/-]+", argv[-1]) else 64
            return subprocess.CompletedProcess(argv, code, "", "invalid model" if code else "")
        return lab.tmux(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", fixture_run)
    with pytest.raises(dash_client.DashError, match="model") as error:
        lab.start(only)
    assert not model or model not in str(error.value)
    assert lab.snapshot() == before and lab.calls == calls and lab.launches == launches
    assert probes == []
    monkeypatch.setenv(f"FACTORY_{role.upper()}_MODEL", "namespace/model.name_v2:tag-1")
    lab.start(only)
    assert probes == ["namespace/model.name_v2:tag-1"]
    assert lab.launches == launches + ([only] if only else ["validator", "orchestrator"])
    assert lab.events()[-1]["kind"] == "dash-process-start"



@pytest.mark.parametrize("only", ["", "orchestrator"])
def test_valid_ollama_name_does_not_bypass_unavailable_model_guard(lab, monkeypatch, only):
    _selected_coordinators(lab)
    lab.create()
    if only:
        lab.start()
        lab.live = True
        lab.grant(2, only)
        lab.row.update(status="queued", version=7)
    role = only or "validator"
    name = "namespace/model.name_v2:tag-1"
    monkeypatch.setenv(f"FACTORY_{role.upper()}_AGENT", "ollama")
    monkeypatch.setenv(f"FACTORY_{role.upper()}_MODEL", name)
    launches, watchers = list(lab.launches), list(lab.watchers)
    probes = []

    def fixture_run(argv, **kwargs):
        if argv[0] == "bash":
            probes.append(argv[-1])
            return subprocess.CompletedProcess(argv, 69, "", "Ollama model is unavailable")
        return lab.tmux(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", fixture_run)
    with pytest.raises(dash_client.DashError):
        lab.start(only)
    assert probes == [name] and lab.launches == launches and lab.watchers == watchers
    assert lab.events()[-1]["kind"] == "dash-unknown"


@pytest.mark.parametrize("only", ["", "orchestrator"])
@pytest.mark.parametrize("fault", ["validator-mode", "resource", "prompt", "adapter", "directory"])
def test_retained_coordinator_input_refuses_without_spending_grant(lab, monkeypatch, tmp_path,
                                                                  only, fault):
    _selected_coordinators(lab)
    lab.create()
    lab.start()
    lab.live = bool(only)
    lab.grant(2, only or "all")
    lab.row.update(status="queued", version=7)
    calls, launches, watchers = list(lab.calls), list(lab.launches), list(lab.watchers)
    role = only or "orchestrator"
    directory = lab.root / role
    prompt = directory / "initial-prompt.txt"
    original = prompt.read_bytes()
    saved = tmp_path / "retained-directory"
    with monkeypatch.context() as local:
        if fault == "validator-mode":
            local.setenv("FACTORY_VALIDATOR_AGENT", "muse")
            message = "Validator selection differs"
        elif fault == "resource":
            alternate = tmp_path / "alternate-doctrine"
            resources = run_record.resource_home()
            for name in ("prompts/validate.md", "prompts/orchestrate.md", "prompts/test.md",
                         "docs/SOFTWARE-FACTORY.md", "docs/standards/TESTING.md"):
                output = alternate / name
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes((resources / name).read_bytes())
            local.setenv("FACTORY_HOME", str(alternate))
            message = "retained initial coordinator prompt changed"
        elif fault == "prompt":
            prompt.write_text("unrelated synthetic text")
            message = "retained initial coordinator prompt changed"
        elif fault == "adapter":
            local.setenv(f"FACTORY_{role.upper()}_AGENT", "agy")
            message = "retained initial coordinator prompt changed"
        else:
            directory.rename(saved)
            directory.write_text("not a directory")
            message = "inbox directory is not a directory"
        before = lab.snapshot()
        with pytest.raises(dash_client.DashError, match=message):
            lab.start(only)
        assert lab.snapshot() == before
        assert (lab.calls, lab.launches, lab.watchers) == (calls, launches, watchers)
        assert (lab.row["status"], lab.row["version"]) == ("queued", 7)
    if fault == "prompt":
        prompt.write_bytes(original)
    elif fault == "directory":
        directory.unlink()
        saved.rename(directory)
    lab.start(only)
    assert lab.launches == launches + ([only] if only else ["validator", "orchestrator"])
    assert lab.events()[-1]["generation"] == 2
    assert lab.events()[-1]["kind"] == "dash-process-start"
    assert prompt.read_bytes() == original
    with pytest.raises(dash_client.DashError, match="generation already spent"):
        lab.start(only)


def test_restart_does_not_check_unrelated_validator_prompt_or_executable(lab, monkeypatch):
    _selected_coordinators(lab)
    lab.create()
    lab.start()
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.row.update(status="queued", version=7)
    prompt = lab.root / "validator" / "initial-prompt.txt"
    altered = b"unrelated synthetic annotation"
    prompt.write_bytes(altered)
    find = shutil.which
    monkeypatch.setattr(shutil, "which",
                        lambda name, **kw: None if name == "codex" else find(name, **kw))
    lab.start("orchestrator")
    assert lab.launches == ["validator", "orchestrator", "orchestrator"]
    assert lab.events()[-1]["kind"] == "dash-process-start"
    assert prompt.read_bytes() == altered


@pytest.mark.parametrize("fault", ["mode", "prompt", "adapter"])
def test_changed_retained_input_after_claim_remains_held(lab, monkeypatch, fault):
    _selected_coordinators(lab)
    lab.create()
    lab.start()
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.row.update(status="queued", version=7)
    prompt = lab.root / "orchestrator" / "initial-prompt.txt"
    original = prompt.read_bytes()
    launches = list(lab.launches)

    def changed(tool, _reply):
        if tool != "update_task":
            return
        if fault == "mode":
            monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "muse")
        elif fault == "prompt":
            prompt.write_bytes(b"synthetic replacement")
        else:
            monkeypatch.setenv("FACTORY_ORCHESTRATOR_AGENT", "agy")

    lab.respond = changed
    with pytest.raises(dash_client.DashError):
        lab.start("orchestrator")
    assert lab.launches == launches
    assert lab.events()[-1]["generation"] == 2
    assert lab.events()[-1]["kind"] in {"dash-held", "dash-unknown"}
    if fault == "prompt":
        assert prompt.read_bytes() == b"synthetic replacement"
        prompt.write_bytes(original)
    else:
        monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "codex")
        monkeypatch.setenv("FACTORY_ORCHESTRATOR_AGENT", "muse")
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start("orchestrator")
    assert lab.launches == launches


@pytest.mark.parametrize(("seat", "name"), [
    ("", "validator-mode.json"),
    ("", "validator/initial-prompt.txt"),
    ("", "orchestrator/initial-prompt.txt"),
    ("orchestrator", "validator-mode.json"),
    ("orchestrator", "orchestrator/initial-prompt.txt"),
])
def test_confirmed_restart_requires_retained_metadata(lab, seat, name):
    _selected_coordinators(lab)
    lab.create()
    lab.start()
    assert lab.events()[-1]["kind"] == "dash-process-start"
    lab.live = bool(seat)
    lab.grant(2, seat or "all")
    lab.stores["robot-a"][ID].update(status="queued", version=7)
    missing = lab.root / name
    original = missing.read_bytes()
    missing.unlink()
    before = lab.snapshot()
    calls, launches, watchers = list(lab.calls), list(lab.launches), list(lab.watchers)
    with pytest.raises(dash_client.DashError, match="missing retained"):
        lab.start(seat)
    assert not missing.exists()
    assert lab.snapshot() == before
    assert (lab.calls, lab.launches, lab.watchers) == (calls, launches, watchers)
    missing.write_bytes(original)
    lab.start(seat)
    assert lab.launches == launches + ([seat] if seat else ["validator", "orchestrator"])
    assert (lab.events()[-1]["kind"], lab.events()[-1]["generation"]) == (
        "dash-process-start", 2,
    )
    with pytest.raises(dash_client.DashError, match="generation already spent"):
        lab.start(seat)


@pytest.mark.parametrize("name", ["validator-mode.json", "orchestrator/initial-prompt.txt"])
def test_retained_metadata_loss_during_claim_holds_restart(lab, name):
    _selected_coordinators(lab)
    lab.create()
    lab.start()
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.stores["robot-a"][ID].update(status="queued", version=7)
    missing = lab.root / name
    original = missing.read_bytes()
    launches = list(lab.launches)

    def remove_metadata(tool, _reply):
        if tool == "update_task":
            missing.unlink()

    lab.respond = remove_metadata
    with pytest.raises(dash_client.DashError):
        lab.start("orchestrator")
    assert not missing.exists()
    assert lab.launches == launches
    assert lab.events()[-1]["generation"] == 2
    assert lab.events()[-1]["kind"] in {"dash-held", "dash-unknown"}
    missing.write_bytes(original)
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start("orchestrator")
    assert lab.launches == launches


def test_first_generation_can_materialize_optional_coordinator_metadata(lab):
    _selected_coordinators(lab)
    lab.create()
    paths = [lab.root / name for name in (
        "validator-mode.json", "validator/initial-prompt.txt", "orchestrator/initial-prompt.txt",
    )]
    assert not any(path.exists() for path in paths)
    lab.start()
    assert all(path.is_file() for path in paths)
    _assert_one_exact_attempt(lab)


def test_scoped_restart_ignores_absent_unselected_prompt(lab):
    _selected_coordinators(lab)
    lab.create()
    lab.start()
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.stores["robot-a"][ID].update(status="queued", version=7)
    unrelated = lab.root / "validator" / "initial-prompt.txt"
    unrelated.unlink()
    lab.start("orchestrator")
    assert not unrelated.exists()
    assert lab.launches == ["validator", "orchestrator", "orchestrator"]
    assert lab.events()[-1]["kind"] == "dash-process-start"


def _native_restart_fixture(lab, monkeypatch):
    _selected_coordinators(lab)
    monkeypatch.setenv("FACTORY_ORCHESTRATOR_AGENT", "claude")
    lab.create()
    lab.start()
    assert lab.events()[-1]["kind"] == "dash-process-start"
    lab.live = True
    lab.grant(2, "orchestrator")
    lab.stores["robot-a"][ID].update(status="queued", version=7)
    return lab.root / "orchestrator-session-id"


def test_invalid_retained_native_session_id_does_not_spend_restart_grant(lab, monkeypatch):
    session = _native_restart_fixture(lab, monkeypatch)
    session.write_bytes(b"\xff")
    before = lab.snapshot()
    calls, launches, watchers = list(lab.calls), list(lab.launches), list(lab.watchers)
    with pytest.raises(dash_client.DashError):
        lab.start("orchestrator")
    assert lab.snapshot() == before
    assert (lab.calls, lab.launches, lab.watchers) == (calls, launches, watchers)
    session.write_text("11111111-1111-4111-8111-111111111111\n")
    lab.start("orchestrator")
    assert lab.launches[len(launches):].count("orchestrator") == 1
    assert (lab.events()[-1]["kind"], lab.events()[-1]["generation"]) == (
        "dash-process-start", 2,
    )
    assert any("11111111-1111-4111-8111-111111111111" in p.read_text()
               for p in (lab.root / "orchestrator").glob("launch-*.sh"))


@pytest.mark.parametrize("mutation", ["remove", "replace", "create"])
def test_native_resume_identity_change_after_claim_holds_restart(lab, monkeypatch, mutation):
    session = _native_restart_fixture(lab, monkeypatch)
    if mutation != "create":
        session.write_text("22222222-2222-4222-8222-222222222222\n")
    launches = list(lab.launches)

    def changed(tool, _reply):
        if tool == "update_task":
            if mutation == "remove":
                session.unlink()
            else:
                session.write_text("33333333-3333-4333-8333-333333333333\n")

    lab.respond = changed
    with pytest.raises(dash_client.DashError):
        lab.start("orchestrator")
    assert lab.launches == launches
    assert lab.events()[-1]["kind"] in {"dash-held", "dash-unknown"}
    if mutation == "create":
        session.unlink()
    else:
        session.write_text("22222222-2222-4222-8222-222222222222\n")
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start("orchestrator")


@pytest.mark.parametrize("name", [
    "validator-mode.json", "validator/initial-prompt.txt", "orchestrator/initial-prompt.txt",
])
def test_first_start_loses_materialized_metadata_between_panes(lab, name):
    _selected_coordinators(lab)
    lab.create()
    missing = lab.root / name

    def disappear():
        if lab.launches == ["validator"]:
            assert missing.is_file()
            missing.unlink()

    lab.launch = disappear
    with pytest.raises(dash_client.DashError):
        lab.start()
    assert lab.launches == ["validator"]
    assert not lab.watchers
    assert not missing.exists()
    assert lab.events()[-1]["kind"] in {"dash-held", "dash-unknown"}
    assert not any(event["kind"] == "dash-process-start" for event in lab.events())


def test_initial_native_session_marker_written_by_launched_seat_is_not_drift(lab, monkeypatch):
    _selected_coordinators(lab)
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "claude")
    lab.create()
    marker = lab.root / "validator-session-id"
    assert not marker.exists()

    def native_registered():
        if lab.launches == ["validator"]:
            marker.write_text("44444444-4444-4444-8444-444444444444\n")

    lab.launch = native_registered
    lab.start()
    assert lab.launches[:2] == ["validator", "orchestrator"]
    assert marker.read_text() == "44444444-4444-4444-8444-444444444444\n"
    assert lab.events()[-1]["kind"] == "dash-process-start"


@pytest.mark.parametrize("recorded", [False, True])
def test_native_restart_uses_unchanged_selected_resume_identity(lab, monkeypatch, recorded):
    session = _native_restart_fixture(lab, monkeypatch)
    if recorded:
        session.write_text("55555555-5555-4555-8555-555555555555\n")
    (lab.root / "validator-session-id").write_bytes(b"\xff")
    before = set((lab.root / "orchestrator").glob("launch-*.sh"))
    lab.start("orchestrator")
    launcher, = set((lab.root / "orchestrator").glob("launch-*.sh")) - before
    assert ("55555555-5555-4555-8555-555555555555" in launcher.read_text()) == recorded
    assert lab.events()[-1]["kind"] == "dash-process-start"
    assert lab.events()[-1]["generation"] == 2


@pytest.mark.parametrize("marker", ["missing", "different"])
def test_selected_native_delivery_custody_refuses_before_claim(lab, monkeypatch, marker):
    session = _native_restart_fixture(lab, monkeypatch)
    retained = "66666666-6666-4666-8666-666666666666"
    if marker == "different":
        session.write_text("77777777-7777-4777-8777-777777777777\n")
    delivery = lab.root / "orchestrator-persistent.json"
    delivery.write_text(json.dumps({
        "schema": "factory-persistent-lane/2", "slot": "orchestrator",
        "transport": "native-terminal", "session_id": retained,
        "session_started": True,
        "deliveries": {"initial": {"state": "observed", "message_id": "initial"}},
    }))
    before = lab.snapshot()
    calls, launches, watchers = list(lab.calls), list(lab.launches), list(lab.watchers)
    with pytest.raises(dash_client.DashError):
        lab.start("orchestrator")
    assert lab.snapshot() == before
    assert (lab.calls, lab.launches, lab.watchers) == (calls, launches, watchers)
    session.write_text(retained + "\n")
    lab.start("orchestrator")
    assert lab.events()[-1]["kind"] == "dash-process-start"
    assert lab.events()[-1]["generation"] == 2


def test_unstarted_native_delivery_history_does_not_forbid_new_session(lab, monkeypatch):
    session = _native_restart_fixture(lab, monkeypatch)
    assert not session.exists()
    (lab.root / "orchestrator-persistent.json").write_text(json.dumps({
        "schema": "factory-persistent-lane/2", "slot": "orchestrator",
        "transport": "native-terminal", "session_id": "66666666-6666-4666-8666-666666666666",
        "session_started": False,
        "deliveries": {"initial": {"state": "queued", "message_id": "initial"}},
    }))
    lab.start("orchestrator")
    assert lab.events()[-1]["kind"] == "dash-process-start"


@pytest.mark.parametrize("mutation", ["remove", "replace", "unchanged"])
def test_first_observed_native_session_marker_pins_through_registration(lab, monkeypatch, mutation):
    _selected_coordinators(lab)
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "claude")
    lab.create()
    marker = lab.root / "validator-session-id"
    first = "88888888-8888-4888-8888-888888888888"
    assert not marker.exists()

    def native_registered():
        if lab.launches == ["validator"]:
            marker.write_text(first + "\n")
        elif lab.launches == ["validator", "orchestrator"]:
            if mutation == "remove":
                marker.unlink()
            elif mutation == "replace":
                marker.write_text("99999999-9999-4999-8999-999999999999\n")

    lab.launch = native_registered
    if mutation == "unchanged":
        lab.start()
        assert lab.events()[-1]["kind"] == "dash-process-start"
        assert marker.read_text() == first + "\n"
    else:
        with pytest.raises(dash_client.DashError):
            lab.start()
        assert lab.launches == ["validator", "orchestrator"]
        assert lab.events()[-1]["kind"] in {"dash-held", "dash-unknown"}
        assert not any(event["kind"] == "dash-process-start" for event in lab.events())
        assert not lab.watchers


def test_fresh_session_publication_between_readiness_inputs_is_valid(lab, monkeypatch):
    _selected_coordinators(lab)
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "claude")
    lab.create()
    marker = lab.root / "validator-session-id"
    retained = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    original = run_record._coordinator_session
    published = []

    def observe(root, slot):
        result = original(root, slot)
        if (lab.launches == ["validator"] and slot == "validator"
                and result is None and not published):
            # This already-launched seat's native hook publishes its complete ID
            # and its first delivery before the parent's next independent read.
            marker.write_text(retained + "\n")
            (lab.root / "validator-persistent.json").write_text(json.dumps({
                "schema": "factory-persistent-lane/2", "slot": "validator",
                "transport": "native-terminal", "session_id": retained,
                "session_started": True,
                "deliveries": {"initial": {"state": "observed", "message_id": "initial"}},
            }))
            published.append(True)
        return result

    monkeypatch.setattr(run_record, "_coordinator_session", observe)
    lab.start()
    assert published
    assert marker.read_text() == retained + "\n"
    assert lab.launches[:2] == ["validator", "orchestrator"]
    assert lab.events()[-1]["kind"] == "dash-process-start"


@pytest.mark.parametrize("mutation", ["remove", "regress", "unchanged", "progress"])
def test_native_delivery_custody_survives_claim_boundary(lab, monkeypatch, mutation):
    session = _native_restart_fixture(lab, monkeypatch)
    retained = "66666666-6666-4666-8666-666666666666"
    session.write_text(retained + "\n")
    delivery = lab.root / "orchestrator-persistent.json"
    prior_state = "submitted" if mutation == "progress" else "observed"
    prior = {
        "schema": "factory-persistent-lane/2", "slot": "orchestrator",
        "transport": "native-terminal", "session_id": retained,
        "session_started": True,
        "deliveries": {"initial": {"state": prior_state, "message_id": "initial"}},
    }
    write(delivery, prior)
    launches, watchers = list(lab.launches), list(lab.watchers)

    def changed(tool, _reply):
        if tool == "update_task":
            if mutation == "remove":
                delivery.unlink()
            elif mutation in {"regress", "progress"}:
                current_state = "queued" if mutation == "regress" else "observed"
                write(delivery, {**prior, "deliveries": {
                    "initial": {"state": current_state, "message_id": "initial"},
                }})

    lab.respond = changed
    if mutation in {"remove", "regress"}:
        with pytest.raises(dash_client.DashError):
            lab.start("orchestrator")
        assert lab.launches == launches and lab.watchers == watchers
        assert lab.events()[-1]["kind"] in {"dash-held", "dash-unknown"}
        assert lab.events()[-1]["generation"] == 2
        write(delivery, prior)
        with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
            lab.start("orchestrator")
        assert lab.launches == launches
    else:
        lab.start("orchestrator")
        assert lab.launches[len(launches):].count("orchestrator") == 1
        assert lab.events()[-1]["kind"] == "dash-process-start"
        assert lab.events()[-1]["generation"] == 2


@pytest.mark.parametrize("only", ["", "orchestrator"])
def test_explicit_claude_launcher_missing_preserves_grant(lab, monkeypatch, tmp_path, only):
    if only:
        _native_restart_fixture(lab, monkeypatch)
    else:
        _selected_coordinators(lab)
        monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "claude")
        lab.create()
    launcher = tmp_path / "explicit-claude-fixture"
    monkeypatch.setenv("FACTORY_CLAUDE_LAUNCHER", str(launcher))
    before = lab.snapshot()
    calls, launches, watchers = list(lab.calls), list(lab.launches), list(lab.watchers)
    with pytest.raises(dash_client.DashError):
        lab.start(only)
    assert lab.snapshot() == before
    assert (lab.calls, lab.launches, lab.watchers) == (calls, launches, watchers)
    launcher.write_text("#!/bin/sh\nexit 23\n")
    launcher.chmod(0o700)
    lab.start(only)
    assert lab.launches[len(launches):].count(only or "validator") == 1
    assert lab.events()[-1]["kind"] == "dash-process-start"


def test_explicit_claude_launcher_disappears_after_claim(lab, monkeypatch, tmp_path):
    _native_restart_fixture(lab, monkeypatch)
    launcher = tmp_path / "explicit-claude-fixture"
    launcher.write_text("#!/bin/sh\nexit 23\n")
    launcher.chmod(0o700)
    monkeypatch.setenv("FACTORY_CLAUDE_LAUNCHER", str(launcher))
    launches, watchers = list(lab.launches), list(lab.watchers)

    def changed(tool, _reply):
        if tool == "update_task":
            launcher.unlink()

    lab.respond = changed
    with pytest.raises(dash_client.DashError):
        lab.start("orchestrator")
    assert lab.launches == launches and lab.watchers == watchers
    assert lab.events()[-1]["kind"] in {"dash-held", "dash-unknown"}
    assert lab.events()[-1]["generation"] == 2
    launcher.write_text("#!/bin/sh\nexit 23\n")
    launcher.chmod(0o700)
    with pytest.raises(dash_client.DashError, match="prior attempt unresolved"):
        lab.start("orchestrator")
