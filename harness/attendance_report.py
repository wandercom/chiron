"""Report-only projection of explicitly exported nonsecret Factory receipt metadata."""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

ROLES = ("validator", "orchestrator", "coder", "tester")
STATES = {"started", "progress", "blocked", "completed", "ended"}
PHASES = {
    "starting", "started", "prompt-observed", "stop-reported",
    "waiting-for-input", "asking-operator",
}
PROCESSES = {"alive", "running", "unavailable", "exited", "dead", "stopped"}
TERMINAL = {
    "tests-passed",
    "tests-failed",
    "command-not-found",
    "command-not-executable",
    "tests-timed-out",
    "validation-failed",
    "validation-unavailable",
}


def _fraction(value: str) -> str:
    match = re.search(r"[.,]([0-9]+)$", value)
    return match[1] if match else ""


def _instant(parsed: datetime, value: str) -> tuple[datetime, str]:
    """Keep digits beyond datetime's microsecond limit in UTC order."""
    clock, sign, zone = re.split(r"([Z+-])", value)[-3:]
    # A dot or comma can also separate the date from a compact HHMMSS.
    # Only digits beyond those six are unambiguously extra precision.
    tail = _fraction(clock)[6:].rstrip("0")
    offset_fraction = _fraction(zone)
    if not offset_fraction:
        return parsed.astimezone(UTC), tail

    # Apply both fractions at the same scale before normalizing to UTC.
    # datetime can discard even the first six digits of a subsecond offset.
    whole_zone = zone[: -len(offset_fraction) - 1]
    whole = datetime.fromisoformat(value[: -len(zone)] + whole_zone).replace(microsecond=0)
    fraction = f"{parsed.microsecond:06d}{tail}"
    width = max(len(fraction), len(offset_fraction))
    local = int(fraction.ljust(width, "0"))
    offset = int(offset_fraction.ljust(width, "0"))
    seconds, remainder = divmod(local + (offset if sign == "-" else -offset), 10**width)
    digits = str(remainder).zfill(width).ljust(6, "0")
    utc = whole.astimezone(UTC) + timedelta(seconds=seconds, microseconds=int(digits[:6]))
    return utc, digits[6:].rstrip("0")


def _utc_isoformat(instant: tuple[datetime, str]) -> str:
    utc, tail = instant
    if not tail:
        return utc.isoformat()
    return utc.replace(tzinfo=None).isoformat(timespec="microseconds") + tail + "+00:00"


def _time(value: Any) -> tuple[datetime, str] | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
    except ValueError:
        return None
    try:
        return _instant(parsed, value)
    except (OverflowError, ValueError) as error:
        raise ValueError("invalid metadata instant") from error


def _object(value: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError("invalid metadata shape")
    return value


def _strings(row: dict[str, Any], keys: tuple[str, ...]) -> None:
    for key in keys:
        value = row.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError("invalid metadata scalar")


def _optional_object(value: Any, allowed: set[str]) -> dict[str, Any]:
    return _object({} if value is None else value, allowed)


def report(raw: Any) -> dict[str, Any]:
    data = _object(raw, {"seats", "dash", "validation"})
    seats = _object(data.get("seats", {}), set(ROLES))
    dash = _object(data.get("dash", {}), set(ROLES))
    results = []
    for role in ROLES:
        seat = _object(seats.get(role, {}), {"phase", "process_state", "session_started"})
        row = _object(dash.get(role, {}), {"last_observed"})
        observed = _optional_object(row.get("last_observed"), {"state", "ts"})
        _strings(seat, ("phase", "process_state"))
        started = seat.get("session_started")
        if started is not None and not isinstance(started, bool):
            raise ValueError("invalid metadata scalar")
        _strings(observed, ("state", "ts"))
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
        candidate = _optional_object(row.get("candidate"), {"commit"})
        _strings(row, ("status", "finished_at", "requested_commit"))
        _strings(candidate, ("commit",))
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
            if status == "tests-passed" and not valid_commit:
                raise ValueError("invalid passed receipt identity")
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
                "finished_at": _utc_isoformat(latest_time),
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
