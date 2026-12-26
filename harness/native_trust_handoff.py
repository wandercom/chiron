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
_AUTO_TRUST = ("cursor-agent", "codex", "codex-interactive")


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
    root, record = run_record.load(runs, run, bounded=True)
    inputs = root / "inputs"
    if inputs.is_symlink():
        raise ValueError("invalid-role-input")
    receipt = run_record.read_bounded_json(inputs / f"{role}.json")
    source = record.get("resolved_commit")
    if (not isinstance(source, str) or not _HEX.fullmatch(source)
            or receipt.get("role") != role or receipt.get("source_commit") != source
            or not isinstance(receipt.get("repository"), str)
            or not isinstance(receipt.get("initial_commit"), str)
            or not _HEX.fullmatch(receipt["initial_commit"])):
        raise ValueError("invalid-role-input")
    repo = Path(receipt["repository"])
    if not repo.is_absolute() or not repo.is_dir() or repo.resolve() != repo:
        raise ValueError("invalid-role-input")
    metadata = repo / ".git"
    if metadata.is_symlink() or not metadata.is_dir():
        raise ValueError("invalid-role-input")
    for selector, expected in (
        ("--show-toplevel", repo),
        ("--absolute-git-dir", metadata),
        ("--git-common-dir", metadata),
    ):
        observed = run_host_git(
            repo, ["rev-parse", "--path-format=absolute", selector], timeout=10
        ).decode().strip()
        if Path(observed) != expected:
            raise ValueError("invalid-role-input")
    head = run_host_git(repo, ["rev-parse", "--verify", "HEAD"], timeout=10).decode("ascii").strip()
    commit = run_host_git(repo, ["rev-parse", "--verify", "HEAD^{commit}"], timeout=10).decode(
        "ascii"
    ).strip()
    if head != receipt["initial_commit"] or commit != head:
        raise ValueError("role-input-head-changed")
    # Current Cursor and Codex adapters auto-trust at launch. Decline every
    # known auto-trusting adapter and never substitute a different one.
    blockers = []
    if agent in _AUTO_TRUST:
        blockers.append("adapter-auto-trust-incompatible")
    else:
        blockers.append("adapter-report-only-support-unknown")
    if transport == "denied":
        blockers.append("role-transport-denied")
    elif transport == "unknown":
        blockers.append("role-transport-unverified")
    next_step = (
        "Resolve the reported boundary through a supported Factory owner-mediated workflow; "
        "do not retry a denied socket or change trust settings."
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
        "status": "blocked", "blockers": blockers, "nativeControl": None,
        "nextStep": next_step, "launchAuthorized": False, "nativeDecisionAuthorized": False,
    }
    facts["receiptDigest"] = hashlib.sha256(
        json.dumps(facts, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return facts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("run")
    parser.add_argument("--runs", type=Path, required=True, action="append")
    parser.add_argument("--role", choices=_ROLES, required=True, action="append")
    parser.add_argument("--agent", required=True, action="append")
    parser.add_argument("--transport-observation", choices=_TRANSPORT, required=True,
                        action="append")
    args = parser.parse_args()
    try:
        selectors = (args.runs, args.role, args.agent, args.transport_observation)
        if any(len(values) != 1 for values in selectors):
            raise ValueError("repeated-handoff-selector")
        report = handoff(
            args.runs[0], args.run, args.role[0], args.agent[0], args.transport_observation[0]
        )
    except (OSError, ValueError, KeyError, TypeError, HostGitError, RecursionError):
        print('{"error":"native-trust-handoff-unavailable"}', file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    # A report-only preflight cannot authorize launch even if the supplied transport says
    # available. Nonzero ensures it cannot be mistaken for a launch/approval receipt.
    return 77


if __name__ == "__main__":
    raise SystemExit(main())
