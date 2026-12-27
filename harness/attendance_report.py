"""Report-only projection of explicitly exported nonsecret Factory receipt metadata."""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from typing import Any

ROLES = ("validator", "orchestrator", "coder", "tester")
STATES = {"started", "progress", "blocked", "completed", "ended"}
PHASES = {"starting", "started", "prompt-observed", "stop-reported"}
PROCESSES = {"alive", "running", "unavailable", "exited", "dead"}
TERMINAL = {
    "tests-passed",
    "tests-failed",
    "command-not-found",
    "command-not-executable",
    "tests-timed-out",
    "validation-failed",
    "validation-unavailable",
}


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed
    except ValueError:
        return None


def _object(value: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError("invalid metadata shape")
    return value


def report(raw: Any) -> dict[str, Any]:
    data = _object(raw, {"seats", "dash", "validation"})
    seats = _object(data.get("seats", {}), set(ROLES))
    dash = _object(data.get("dash", {}), set(ROLES))
    results = []
    for role in ROLES:
        seat = _object(seats.get(role, {}), {"phase", "process_state", "session_started"})
        row = _object(dash.get(role, {}), {"last_observed"})
        observed = _object(row.get("last_observed") or {}, {"state", "ts"})
        process = seat.get("process_state")
        phase = seat.get("phase")
        state = observed.get("state")
        timestamp = observed.get("ts")
        process = process if isinstance(process, str) and process in PROCESSES else "unknown"
        phase = phase if isinstance(phase, str) and phase in PHASES else "unknown"
        valid_observation = (
            isinstance(state, str) and state in STATES and _time(timestamp) is not None
        )
        results.append(
            {
                "role": role,
                "recorded_process": process,
                "recorded_session_phase": phase,
                "last_observed_state": state if valid_observation else "unknown",
                "last_observed_at": timestamp if valid_observation else None,
                "inference_activity": "unknown",
                "idle": "unknown",
            }
        )
    validation = data.get("validation", [])
    if not isinstance(validation, list) or len(validation) > 1000:
        raise ValueError("invalid receipt count")
    artifacts = []
    for raw_row in validation:
        row = _object(raw_row, {"status", "finished_at", "candidate", "requested_commit"})
        candidate = _object(row.get("candidate") or {}, {"commit"})
        commit = candidate.get("commit") or row.get("requested_commit")
        status = row.get("status")
        finished = _time(row.get("finished_at"))
        valid_commit = isinstance(commit, str) and re.fullmatch(
            r"[0-9a-f]{40}|[0-9a-f]{64}", commit
        )
        if finished is not None and isinstance(status, str) and status in TERMINAL:
            # The producer can fail before resolving any candidate commit.
            # That later terminal receipt still supersedes an older pass;
            # never manufacture or echo an unidentified commit.
            if valid_commit or status in {"validation-failed", "validation-unavailable"}:
                artifacts.append(
                    (finished, row["finished_at"], status, commit if valid_commit else None)
                )
    latest = None
    if artifacts:
        latest_time = max(row[0] for row in artifacts)
        tied = [row for row in artifacts if row[0] == latest_time]
        identities = {(row[2], row[3]) for row in tied}
        if len(identities) > 1:
            latest = {
                "finished_at": latest_time.astimezone(UTC).isoformat(),
                "status": "conflict",
                "commit": None,
            }
        else:
            status, commit = next(iter(identities))
            latest = {
                "finished_at": min(row[1] for row in tied),
                "status": status,
                "commit": commit,
            }
    return {
        "schema": "factory-attendance/1",
        "coverage": "exported-receipt-metadata-only",
        "workers": results,
        "last_terminal_validation": latest,
        "live_worker_activity": "unknown",
    }


def main() -> int:
    if sys.argv[1:]:
        return 64
    try:
        raw = sys.stdin.buffer.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("metadata too large")
        print(json.dumps(report(json.loads(raw)), sort_keys=True))
    except (ValueError, TypeError, UnicodeError):
        print("factory attendance: metadata unavailable", file=sys.stderr)
        return 65
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
