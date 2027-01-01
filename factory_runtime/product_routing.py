"""Deterministic, fixture-only product-decision routing advice.

Supplied evidence pins and owner IDs are claims inside a synthetic document.
This module authenticates no identity, sends nothing, and grants no authority.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_MAX_INT = (1 << 53) - 1
_MAX_RECORDS = 4096
_SHA = re.compile(r"[a-f0-9]{64}")
_FIELDS = {
    "tenant", "scope_kind", "scope_id", "decision_type", "assignment_id", "revision",
    "owner_id", "channel_id", "source_kind", "source_ref", "source_sha256",
    "verified_fixture", "recorded_at", "observed_at", "effective_from", "effective_until",
    "supersedes", "digest",
}


def _obj(value: object, fields: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != fields:
        raise ValueError("invalid product routing fixture")
    return value


def _match(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError("invalid product routing fixture")
    return value


def _id(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("invalid product routing fixture")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("invalid product routing fixture")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError:
        raise ValueError("invalid product routing fixture") from None
    return value


def _integer(value: object, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= _MAX_INT:
        raise ValueError("invalid product routing fixture")
    return value


def _optional_time(value: object) -> int | None:
    return None if value is None else _integer(value)


def _sequence(value: object) -> list[Any]:
    if not isinstance(value, list) or len(value) > _MAX_RECORDS:
        raise ValueError("invalid product routing fixture")
    return value


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _assignment(value: object) -> dict[str, Any]:
    row = _obj(value, _FIELDS)
    for field in ("tenant", "scope_kind", "scope_id", "decision_type", "assignment_id",
                  "owner_id", "channel_id", "source_ref", "source_kind"):
        _id(row[field])
    if row["scope_kind"] not in {"issue", "project"}:
        raise ValueError("invalid product routing fixture")
    if row["source_kind"] not in {"confirmed-current", "routing-pointer"}:
        raise ValueError("invalid product routing fixture")
    for field in ("source_sha256", "digest"):
        _match(row[field], _SHA)
    _integer(row["revision"], 1)
    for field in ("recorded_at", "observed_at"):
        _integer(row[field])
    for field in ("effective_from", "effective_until"):
        _optional_time(row[field])
    if row["supersedes"] is not None:
        predecessor = _obj(row["supersedes"], {"assignment_id", "revision", "digest"})
        _id(predecessor["assignment_id"])
        _integer(predecessor["revision"], 1)
        _match(predecessor["digest"], _SHA)
    return row


def _key(row: dict[str, Any]) -> tuple[str, int]:
    return row["assignment_id"], row["revision"]


def _verified(row: dict[str, Any]) -> bool:
    return row["verified_fixture"] is True and row["source_kind"] == "confirmed-current"


def _valid_temporal(row: dict[str, Any]) -> bool:
    start, end = row["effective_from"], row["effective_until"]
    return (
        row["observed_at"] <= row["recorded_at"]
        and (start is None or end is None or start < end)
    )


def _begun(row: dict[str, Any], as_of: int) -> bool:
    return row["recorded_at"] <= as_of and (
        row["effective_from"] is None or row["effective_from"] <= as_of
    )


def _current(row: dict[str, Any], as_of: int, age: int) -> bool:
    return (
        _verified(row) and _begun(row, as_of)
        and as_of - row["observed_at"] <= age
        and (row["effective_until"] is None or as_of < row["effective_until"])
    )


def _retired_predecessors(
    indexed: dict[tuple[str, int], dict[str, Any]],
    successors: dict[tuple[str, int], tuple[str, int]],
    as_of: int,
) -> set[tuple[str, int]]:
    """Retirement passes through scheduled revisions and survives replacement expiry."""
    retired: set[tuple[str, int]] = set()
    for predecessor, successor in successors.items():
        if not _begun(indexed[successor], as_of):
            continue
        key = predecessor
        while key not in retired:
            retired.add(key)
            link = indexed[key]["supersedes"]
            if link is None:
                break
            key = _key(link)
    return retired


def _select(
    rows: list[dict[str, Any]], as_of: int, age: int,
) -> tuple[dict[str, Any] | None, str, str]:
    indexed: dict[tuple[str, int], dict[str, Any]] = {}
    for row in rows:
        if type(row["verified_fixture"]) is not bool:
            return None, "unknown", "invalid-assignment-witness"
        if _digest({k: v for k, v in row.items() if k != "digest"}) != row["digest"]:
            return None, "unknown", "invalid-assignment-evidence"
        if not _valid_temporal(row):
            return None, "unknown", "invalid-assignment-time"
        key = _key(row)
        if key in indexed and indexed[key] != row:
            return None, "conflict", "conflicting-assignment-revision"
        indexed[key] = row

    successors: dict[tuple[str, int], tuple[str, int]] = {}
    for key, row in indexed.items():
        link = row["supersedes"]
        if link is None or not _verified(row):
            continue
        old_key = _key(link)
        old = indexed.get(old_key)
        if (old is None or not _verified(old) or old["digest"] != link["digest"]
                or row["revision"] <= old["revision"]
                or row["recorded_at"] <= old["recorded_at"]):
            return None, "unknown", "invalid-assignment-predecessor"
        if old_key in successors and successors[old_key] != key:
            return None, "conflict", "forked-assignment-replacement"
        successors[old_key] = key

    retired = _retired_predecessors(indexed, successors, as_of)
    current = [row for key, row in indexed.items()
               if key not in retired and _current(row, as_of, age)]
    if len(current) > 1:
        return None, "conflict", "multiple-current-assignments"
    if not current:
        return None, "unknown", "no-current-assignment"
    return current[0], "resolved", ""


def resolve(case: object) -> dict[str, Any]:
    """Return a synthetic recommendation or a fixed unknown/conflict report."""
    data = _obj(case, {"schema", "mode", "query", "policy", "assignments", "prior_question_keys"})
    if data["schema"] != "factory-product-routing-fixture/1" or data["mode"] != "fixture-only":
        raise ValueError("invalid product routing fixture")
    query = _obj(data["query"], {
        "tenant", "request_id", "project_id", "issue_id", "decision_type",
        "question_sha256", "as_of",
    })
    for field in ("tenant", "request_id", "decision_type"):
        _id(query[field])
    for field in ("project_id", "issue_id"):
        if query[field] is not None:
            _id(query[field])
    scope_kind = "project" if query["project_id"] is not None else "issue"
    scope_id = _id(query[f"{scope_kind}_id"])
    _match(query["question_sha256"], _SHA)
    as_of = _integer(query["as_of"])
    policy = _obj(data["policy"], {"max_observation_age_ms"})
    age = _integer(policy["max_observation_age_ms"])
    prior = {_match(value, _SHA) for value in _sequence(data["prior_question_keys"])}
    rows = []
    for value in _sequence(data["assignments"]):
        row = _assignment(value)
        if (row["tenant"], row["scope_kind"], row["scope_id"], row["decision_type"]) == (
            query["tenant"], scope_kind, scope_id, query["decision_type"],
        ):
            rows.append(row)
    chosen, status, reason = _select(rows, as_of, age)
    result: dict[str, Any] = {
        "schema": "factory-product-routing-report/1", "fixture_only": True,
        "status": status, "reason": reason or None,
        "scope_kind": scope_kind, "scope_id": scope_id, "decision_type": query["decision_type"],
        "owner_id": None, "channel_id": None, "assignment_id": None,
        "assignment_revision": None, "assignment_digest": None,
        "effective_from": None, "effective_until": None,
        "question_key": None, "question_state": "unresolved", "authority": "none",
        "dispatch": False, "send": False, "acceptance": "not-evaluated",
    }
    if chosen is not None:
        question_key = _digest([
            "factory-product-question-v1", query["tenant"], query["request_id"], scope_kind,
            scope_id, query["decision_type"], query["question_sha256"], chosen["assignment_id"],
            chosen["revision"], chosen["owner_id"], chosen["channel_id"],
        ])
        result.update({
            "owner_id": chosen["owner_id"], "channel_id": chosen["channel_id"],
            "assignment_id": chosen["assignment_id"], "assignment_revision": chosen["revision"],
            "assignment_digest": chosen["digest"], "effective_from": chosen["effective_from"],
            "effective_until": chosen["effective_until"], "question_key": question_key,
            "question_state": "already-recorded" if question_key in prior else "new",
        })
    return result
