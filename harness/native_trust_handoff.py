"""Read-only report-only author launch preflight; a receipt conveys facts, never authority."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import sys
from pathlib import Path
from typing import Any

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory_runtime.host_git import HostGitError, run_host_git  # noqa: E402

run_record = importlib.import_module("harness.run_record")

_HEX = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_ROLES = ("coder", "tester")
_TRANSPORT = ("unknown", "denied", "available")
_NATIVE_REPORT_ONLY = ("codex", "codex-interactive")


def handoff(runs: Path, run: str, role: str, agent: str, transport: str) -> dict[str, Any]:
    """Bind a prepared role's current HEAD to its retained run, without touching a socket.

    Transport is explicitly a reported observation, not a capability probe or grant.
    We do not use role_inputs.verify here: it may restore a runtime marker.
    This receipt does not qualify role input bytes or identify an original native control.
    """
    if role not in _ROLES or transport not in _TRANSPORT:
        raise ValueError("invalid-handoff-request")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", agent):
        raise ValueError("invalid-handoff-request")
    root, record = run_record.load(runs, run)
    inputs = root / "inputs"
    if inputs.is_symlink():
        raise ValueError("invalid-role-input")
    receipt = run_record.read_json(inputs / f"{role}.json")
    if (receipt.get("role") != role or receipt.get("source_commit") != record.get("resolved_commit")
            or not isinstance(receipt.get("repository"), str)
            or not isinstance(receipt.get("initial_commit"), str)
            or not _HEX.fullmatch(receipt["initial_commit"])):
        raise ValueError("invalid-role-input")
    repo = Path(receipt["repository"])
    if not repo.is_absolute() or not repo.is_dir() or repo.resolve() != repo:
        raise ValueError("invalid-role-input")
    head = run_host_git(repo, ["rev-parse", "HEAD"]).decode("ascii").strip()
    if head != receipt["initial_commit"]:
        raise ValueError("role-input-head-changed")
    # Cursor's current adapter grants workspace trust at launch. For an observation-only
    # task we must decline it, not change its arguments or silently select another adapter.
    blockers = []
    if agent == "cursor-agent":
        blockers.append("adapter-auto-trust-incompatible")
    elif agent not in _NATIVE_REPORT_ONLY:
        blockers.append("adapter-report-only-support-unknown")
    if transport == "denied":
        blockers.append("role-transport-denied")
    elif transport == "unknown":
        blockers.append("role-transport-unverified")
    status = "blocked" if blockers else "owner-mediated-launch-required"
    next_step = (
        "Resolve the reported boundary through a supported Factory owner-mediated workflow; "
        "do not retry a denied socket or change trust settings."
        if blockers else
        "Use the supported owner-mediated Factory launch. If a native trust control appears, "
        "report its current exact location and let the authenticated owner decide there."
    )
    facts = {
        "schema": "factory-native-trust-handoff/1",
        "run": run, "role": role, "agent": agent, "agentSelection": "requested",
        "repository": str(repo),
        "sourceCommit": record["resolved_commit"], "preparedHead": head,
        "taskDigest": record["task_digest"],
        "inputReceiptDigest": hashlib.sha256(
            json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "inputVerification": "retained-receipt-and-head-only",
        "transport": {"reported": transport, "verified": False},
        "status": status, "blockers": blockers, "nativeControl": None,
        "nextStep": next_step, "launchAuthorized": False, "nativeDecisionAuthorized": False,
    }
    facts["receiptDigest"] = hashlib.sha256(
        json.dumps(facts, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return facts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("run")
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--role", choices=_ROLES, required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--transport-observation", choices=_TRANSPORT, required=True)
    args = parser.parse_args()
    try:
        report = handoff(args.runs, args.run, args.role, args.agent, args.transport_observation)
    except (OSError, ValueError, KeyError, TypeError, HostGitError):
        print('{"error":"native-trust-handoff-unavailable"}', file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    # A report-only preflight cannot authorize launch even if the supplied transport says
    # available. Nonzero ensures it cannot be mistaken for a launch/approval receipt.
    return 77


if __name__ == "__main__":
    raise SystemExit(main())
