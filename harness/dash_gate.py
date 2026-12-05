#!/usr/bin/env python3
"""Pause a Claude seat's tool call until Dash approves it, then let it run exactly once.

Added to a lane only when the host sets ``FACTORY_DASH_URL`` at launch; unset, nothing changes.
The hook asks Dash for an approval bound to this run, seat and exact tool call, waits for a
person to decide (a passkey on their phone), and redeems the approval for this seat's session
before allowing the call. Redeeming is single use, so a repeated hook for the same call, a stale
session, a denial or an expiry all end in an explicit denial. Every failure denies: an exit code
alone could read as "the hook did not work, go ahead".

shortcut: the actor is the local demo's dev header (x-dash-actor); switch to Dash session
identity when Dash ships its authenticated routes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import shlex
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

#: The one benign, read-only decision Dash owns first: the Kindex status tool.
MATCHER = "mcp__.*kindex__status"
#: Claude Code waits this long for the hook; the gate gives up a little earlier so the denial is
#: its own answer, never the client's rule for a timed-out hook.
HOOK_TIMEOUT_S = 600
WAIT_S = HOOK_TIMEOUT_S - 20
POLL_S = 2.0
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")


def settings(python: str, url: str, run: str, step: str, attempt: str) -> dict[str, object]:
    """The PreToolUse entry a lane gets when Dash gating is on; values are fixed at launch."""
    for label, value in (("run", run), ("seat", step)):
        if not IDENTIFIER.fullmatch(value):
            raise ValueError(f"FACTORY_DASH_URL is set but the {label} name {value!r} is not a "
                             "Dash identifier (letters, digits, _ or -, at most 128); "
                             "gating not enabled")
    command = shlex.join([python, "-I", "-S", str(pathlib.Path(__file__).resolve()), "--url", url,
                          "--run", run, "--step", step, "--attempt", attempt])
    # onFailure (Claude Code 2.1.295+): a gate that crashes or stalls blocks the call.
    return {"hooks": {"PreToolUse": [{"matcher": MATCHER, "hooks": [
        {"type": "command", "command": command, "timeout": HOOK_TIMEOUT_S,
         "onFailure": "block"}]}]}}


def decision(allow: bool, reason: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "allow" if allow else "deny",
                                   "permissionDecisionReason": reason}}


def action(payload: dict[str, Any], run: str, step: str) -> dict[str, str]:
    """Bind the approval to this run, seat and exact call (tool name and input)."""
    call_json = json.dumps({"tool": payload["tool_name"], "input": payload["tool_input"]},
                           sort_keys=True, separators=(",", ":"))
    effect = hashlib.sha256(call_json.encode()).hexdigest()
    # Claude sends tool_use_id; without one, a nonce keeps two identical calls distinct.
    intent = str(payload.get("tool_use_id") or uuid.uuid4().hex)
    if not IDENTIFIER.fullmatch(intent):
        raise ValueError("intent is not a Dash identifier")
    return {"tenant": "wander", "run": run, "step": step, "intent": intent, "effectDigest": effect}


def call(url: str, path: str, deadline: float, body: Any = None) -> dict[str, Any]:
    """One request, given only the time left before the deadline."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("Dash did not answer in time")
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url.rstrip("/") + path, data=data, method="GET" if data is None else "POST",
        headers={"content-type": "application/json", "x-dash-actor": "runner"})
    with urllib.request.urlopen(request, timeout=min(10.0, left)) as response:
        return json.load(response)


def gate(payload: dict[str, Any], url: str, run: str, step: str, attempt: str,
         wait_s: float = WAIT_S, poll_s: float = POLL_S) -> dict[str, Any]:
    deadline = time.monotonic() + wait_s
    act = action(payload, run, step)
    approval = call(url, "/approvals", deadline, act)
    while approval.get("status") == "pending" and time.monotonic() + poll_s < deadline:
        time.sleep(poll_s)
        approval = call(url, f"/approvals/{approval['id']}", deadline)
    if approval.get("status") != "approved":
        status = approval.get("status", "unknown")
        return decision(False, f"Dash did not approve this call (status: {status}).")
    try:
        redeemed = call(url, f"/approvals/{approval['id']}/redeem", deadline, {
            "version": approval["version"], "action": act,
            "lease": {"runner": "runner", "attempt": attempt, "fence": 1}})
    except urllib.error.HTTPError:
        return decision(False, "Dash refused to redeem: this session's lease is stale or the "
                               "approval expired.")
    if redeemed.get("status") != "redeemed":
        return decision(False, "Dash did not confirm the approval was redeemed; action blocked.")
    return decision(True, f"Approved in Dash ({approval['id']}).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    for flag in ("--url", "--run", "--step", "--attempt"):
        parser.add_argument(flag, required=True)
    args = parser.parse_args(argv)
    try:
        payload = json.loads(sys.stdin.read(2 * 1024 * 1024))
        result = gate(payload, args.url, args.run, args.step, args.attempt)
    except Exception:  # noqa: BLE001 - any failure is a denial, never an unanswered hook
        result = decision(False, "Dash approval unavailable; action blocked.")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
