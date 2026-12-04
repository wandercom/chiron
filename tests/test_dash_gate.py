"""Dash gating: off by default leaves Claude lane settings unchanged; on, a call runs only once
after Dash approves it, and every other outcome denies."""
from __future__ import annotations

import http.server
import io
import json
import pathlib
import sys
import threading
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "harness"))
import dash_gate  # noqa: E402
import native_session  # noqa: E402

CALL = {"hook_event_name": "PreToolUse", "tool_name": "mcp__lane-kindex__status",
        "tool_input": {}, "tool_use_id": "toolu_1"}


def planned(tmp_path, monkeypatch, url=None):
    if url:
        monkeypatch.setenv("FACTORY_DASH_URL", url)
    else:
        monkeypatch.delenv("FACTORY_DASH_URL", raising=False)
    launcher = native_session.Launcher("claude", "executable", path="/bin/echo")
    result = native_session.plan([], launcher=launcher, directory=tmp_path, slot="tester",
                                 name="run-tester")
    return result, (tmp_path / "tester-native-settings.json").read_text()


def test_flag_off_settings_are_exactly_todays(tmp_path, monkeypatch):
    result, text = planned(tmp_path, monkeypatch)
    today = native_session.hook_settings(result.journal, sys.executable)
    assert text == json.dumps(today, sort_keys=True)
    assert "PreToolUse" not in text


def test_flag_on_gates_only_the_kindex_status_call(tmp_path, monkeypatch):
    result, text = planned(tmp_path, monkeypatch, "http://127.0.0.1:1")
    hooks = json.loads(text)["hooks"]
    assert set(native_session.HOOK_EVENTS) <= set(hooks)
    [entry] = hooks["PreToolUse"]
    assert entry["matcher"] == dash_gate.MATCHER
    command = entry["hooks"][0]["command"]
    for part in ("dash_gate.py", "run-tester", "tester", result.session_id):
        assert part in command


class FakeDash(http.server.BaseHTTPRequestHandler):
    """Dash's request/receipt/redeem semantics: one approval per call, redeem is single use and
    needs the current lease."""
    approvals: dict[str, dict] = {}
    decide_to = "approved"
    current_attempt = "session-1"
    redeemed: list[str] = []
    redeem_reply: dict | None = None  # a 200 answer that is not a redemption
    poll_delay = 0.0

    def log_message(self, *_):
        pass

    def reply(self, code, value):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.path == "/approvals":
            key = body["intent"]
            self.approvals.setdefault(
                key, {"id": key, "version": 1, "status": "pending", "action": body})
            return self.reply(200, self.approvals[key])
        approval = self.approvals[self.path.split("/")[2]]
        if self.redeem_reply is not None:
            return self.reply(200, self.redeem_reply)
        if approval["status"] != "approved" or body["lease"]["attempt"] != self.current_attempt:
            return self.reply(409, {"error": "stale"})
        approval["status"] = "redeemed"
        self.redeemed.append(approval["id"])
        self.reply(200, approval)

    def do_GET(self):
        time.sleep(self.poll_delay)
        approval = self.approvals[self.path.split("/")[2]]
        if approval["status"] == "pending" and self.decide_to:
            approval["status"] = self.decide_to
        self.reply(200, approval)


@pytest.fixture
def dash():
    FakeDash.approvals, FakeDash.redeemed = {}, []
    FakeDash.decide_to, FakeDash.current_attempt = "approved", "session-1"
    FakeDash.redeem_reply, FakeDash.poll_delay = None, 0.0
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeDash)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def run(url, attempt="session-1", wait_s=1.0):
    return dash_gate.gate(CALL, url, "run-tester", "tester", attempt, wait_s=wait_s, poll_s=0.05)


def verdict(result):
    return result["hookSpecificOutput"]["permissionDecision"]


def test_approved_call_runs_once_and_a_repeat_is_denied(dash):
    assert verdict(run(dash)) == "allow"
    assert verdict(run(dash)) == "deny"  # the same call again: already redeemed
    assert FakeDash.redeemed == ["toolu_1"]


@pytest.mark.parametrize("outcome", ["denied", None])  # None: nobody decides before the wait ends
def test_denied_or_undecided_never_runs(dash, outcome):
    FakeDash.decide_to = outcome
    assert verdict(run(dash, wait_s=0.2)) == "deny"
    assert FakeDash.redeemed == []


def test_stale_session_cannot_redeem(dash, monkeypatch, capsys):
    FakeDash.current_attempt = "session-2"
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(CALL)))
    dash_gate.main(["--url", dash, "--run", "run-tester", "--step", "tester",
                    "--attempt", "session-1"])
    specific = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    assert "lease is stale" in specific["permissionDecisionReason"]
    assert FakeDash.redeemed == []


def test_an_unconfirmed_redemption_does_not_run(dash):
    FakeDash.redeem_reply = {"status": "approved"}
    assert verdict(run(dash)) == "deny"


def test_a_slow_dash_cannot_hold_the_hook_past_its_deadline(dash):
    FakeDash.decide_to, FakeDash.poll_delay = None, 5.0
    started = time.monotonic()
    with pytest.raises(OSError):  # a timeout; main() turns it into a denial
        dash_gate.gate(CALL, dash, "run-tester", "tester", "session-1", wait_s=0.5, poll_s=0.05)
    assert time.monotonic() - started < 2.0


def test_invalid_run_name_refuses_to_enable_gating():
    with pytest.raises(ValueError, match="gating not enabled"):
        dash_gate.settings("python3", "http://127.0.0.1:1", "run with spaces", "tester", "s")


def test_calls_without_a_tool_use_id_stay_distinct():
    call = {k: v for k, v in CALL.items() if k != "tool_use_id"}
    assert (dash_gate.action(call, "r", "s")["intent"]
            != dash_gate.action(call, "r", "s")["intent"])


def test_unreachable_dash_denies(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(CALL)))
    dash_gate.main(["--url", "http://127.0.0.1:1", "--run", "r", "--step", "s", "--attempt", "a"])
    assert verdict(json.loads(capsys.readouterr().out)) == "deny"
