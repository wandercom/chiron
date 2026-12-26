"""Normalize one bounded synthetic provider observation; never acquire account data."""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime
from typing import Any, NoReturn

MAX_BYTES = 16_384
MAX_DEPTH = 8
MAX_WINDOWS = 16
MAX_EPOCH = 253_402_300_799
FRESH_SECONDS = 900
SOURCES = {
    "codex_host_quota": "codex",
    "claude_auth_status": "claude",
    "claude_statusline": "claude",
    "cursor_status": "cursor",
    "grok_usage": "grok",
    "agy_login_status": "agy",
    "agy_usage": "agy",
    "muse_usage": "muse",
    "muse_model_profile": "muse",
    "owner_workspace_settings": "owner-workspace",
    "dot_quota": "dot",
    "duet_quota": "duet",
}
OBSERVED = {
    "codex_host_quota", "claude_auth_status", "claude_statusline",
    "cursor_status", "agy_login_status",
}
FAILURES = {
    "unavailable": {"unsupported-shape", "not-exposed", "no-structured-result",
                    "auth-unavailable"},
    "refused": {"permission-refused"},
    "timeout": {"timeout"},
    "not-probed": {"not-probed", "background-service-required"},
}
PLANS = {"free", "plus", "pro", "team", "business", "enterprise", "edu",
         "self_serve_business_prolite"}
AUTH_METHODS = {"none", "oauth", "apiKey", "cli", "claude.ai", "unknown"}
API_PROVIDERS = {"firstParty", "bedrock", "vertex", "gateway", "unknown"}
FIELDS = ("authentication", "billing", "plan", "model", "quota", "credits")
INVALID = "invalid-provider-observation-fixture"


def _invalid() -> NoReturn:
    raise ValueError(INVALID)


def _object(value: Any, allowed: set[str], required: set[str] | None = None) -> dict[str, Any]:
    if (type(value) is not dict or not set(value) <= allowed
            or not (required or set()) <= set(value)):
        raise ValueError(INVALID)
    return value


def _str(value: Any, pattern: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(INVALID)
    return value


def _choice(value: Any, choices: set[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(INVALID)
    return value


def _enum(value: Any, choices: set[str]) -> str | None:
    if value is None:
        return None
    item = _str(value, r"[A-Za-z0-9_.-]{1,40}")
    return item if item in choices and item != "unknown" else None


def _bool(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError(INVALID)
    return value


def _integer(value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(INVALID)
    return value


def _number(value: Any, low: int = 0, high: int | None = None) -> int | float:
    if type(value) not in (int, float):
        raise ValueError(INVALID)
    try:
        if not math.isfinite(value) or value < low or (high is not None and value > high):
            raise ValueError(INVALID)
    except OverflowError as exc:
        raise ValueError(INVALID) from exc
    return value


def _epoch(value: Any) -> int | None:
    return None if value is None else _integer(value, 0, MAX_EPOCH)


def _utc(value: Any) -> datetime:
    text = _str(value, r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as exc:
        raise ValueError(INVALID) from exc


def _bounded(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        _invalid()
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str:
                _invalid()
            _bounded(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _bounded(child, depth + 1)
    elif type(value) is float and not math.isfinite(value):
        _invalid()
    elif value is not None and type(value) not in (str, int, float, bool):
        _invalid()


def read_fixture(raw: bytes) -> dict[str, Any]:
    """Strict bounded JSON from fixture stdin, without retaining or echoing input."""
    if len(raw) > MAX_BYTES:
        raise ValueError(INVALID)

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                _invalid()
            result[key] = value
        return result

    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                            parse_constant=lambda _: _invalid())
        _bounded(result)
        if type(result) is not dict:
            _invalid()
        return result
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ValueError(INVALID) from exc


def _scope(value: Any) -> dict[str, Any]:
    s = _object(value, {"provider", "source_kind", "account_alias"},
                {"provider", "source_kind", "account_alias"})
    kind = _choice(s["source_kind"], set(SOURCES))
    provider = _choice(s["provider"], set(SOURCES.values()))
    # Invalid provider/source combinations are malformed, not identities.
    if SOURCES[kind] != provider:
        _invalid()
    alias = s["account_alias"]
    if alias is not None:
        _str(alias, r"fixture-account-[a-z0-9][a-z0-9-]{0,39}")
    return dict(s)


def _field(at: str, value: Any = None, *, status: str = "unknown",
           reason: str | None = "not-exposed") -> dict[str, Any]:
    if value is not None and status == "unknown":
        status, reason = "observed", None
    return {"status": status, "value": value, "reason": reason, "observed_at": at}


def _bucket_id(value: Any) -> str:
    return _str(value, r"codex|codex_other|fixture-bucket-[a-z0-9][a-z0-9-]{0,31}")


def _window(bucket: str, kind: str, used: int | float, minutes: int | None,
            reset: int | None, now: int, used_amount: Any = None,
            limit_amount: Any = None, period: str | None = None) -> dict[str, Any]:
    elapsed = reset is not None and reset <= now
    unit = "USD" if used_amount is not None or limit_amount is not None else "percent"
    return {
        "bucket_id": bucket, "window_kind": kind,
        "used_percent": None if elapsed else used,
        "remaining_percent": None if elapsed else 100 - used,
        "window_minutes": minutes, "resets_at": reset,
        "reset_status": "unknown" if reset is None else "elapsed" if elapsed else "future",
        "window_status": "elapsed" if elapsed else "current", "unit": unit,
        "used_amount": None if elapsed else used_amount,
        "limit_amount": None if elapsed else limit_amount, "period": period,
    }


def _credits(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    c = _object(value, {"hasCredits", "unlimited", "balance"}, {"hasCredits", "unlimited"})
    balance = c.get("balance")
    if balance is not None:
        _str(balance, r"[0-9]+(?:\.[0-9]{1,12})?")
        if len(balance) > 24:
            _invalid()
    return {"has_credits": _bool(c["hasCredits"]), "unlimited": _bool(c["unlimited"]),
            "balance": balance, "unit": "credits"}


def _codex_bucket(value: Any, now: int) -> tuple[str, list[dict[str, Any]], Any, Any]:
    b = _object(value, {"limitId", "limitName", "primary", "secondary", "credits",
                        "planType", "rateLimitReachedType"}, {"limitId"})
    bid = _bucket_id(b["limitId"])
    if b.get("limitName") is not None or b.get("rateLimitReachedType") is not None:
        _invalid()
    windows = []
    for kind in ("primary", "secondary"):
        if b.get(kind) is None:
            continue
        w = _object(b[kind], {"usedPercent", "windowDurationMins", "resetsAt"},
                    {"usedPercent", "windowDurationMins"})
        windows.append(_window(bid, kind, _number(w["usedPercent"], high=100),
                               _integer(w["windowDurationMins"], 1, 525600),
                               _epoch(w.get("resetsAt")), now))
    return bid, windows, _enum(b.get("planType"), PLANS), _credits(b.get("credits"))


def _codex(data: Any, at: str, now: int) -> dict[str, Any]:
    d = _object(data, {"rateLimitsByLimitId", "rateLimits", "accountId"})
    if d.get("accountId") is not None:
        _invalid()
    legacy = None if d.get("rateLimits") is None else _codex_bucket(d["rateLimits"], now)
    buckets = []
    multi = d.get("rateLimitsByLimitId")
    if multi is not None:
        if type(multi) is not dict or len(multi) > MAX_WINDOWS:
            _invalid()
        for key, value in multi.items():
            bid, windows, plan, credits = _codex_bucket(value, now)
            if _bucket_id(key) != bid:
                _invalid()
            buckets.append((bid, windows, plan, credits))
    elif legacy is not None:
        buckets.append(legacy)
    windows = [w for _, ws, _, _ in buckets for w in ws]
    if len(windows) > MAX_WINDOWS:
        _invalid()
    windows.sort(key=lambda w: (w["bucket_id"], w["window_kind"]))
    plans = {p for _, _, p, _ in buckets if p is not None}
    credits = [c for _, _, _, c in buckets if c is not None]
    result = {"quota": _field(at, windows or None)}
    if len(plans) == 1:
        result["plan"] = _field(at, next(iter(plans)))
    elif len(plans) > 1:
        result["plan"] = _field(at, reason="conflicting-plan")
    if credits:
        if all(c == credits[0] for c in credits):
            result["credits"] = _field(at, credits[0])
        else:
            result["credits"] = _field(at, reason="conflicting-credits")
    return result


def _auth(data: Any, kind: str, at: str) -> dict[str, Any]:
    if kind == "claude_auth_status":
        d = _object(data, {"loggedIn", "authMethod", "apiProvider"}, {"loggedIn"})
        signed_in = _bool(d["loggedIn"])
        method = _enum(d.get("authMethod"), AUTH_METHODS)
        provider = _enum(d.get("apiProvider"), API_PROVIDERS)
    elif kind == "cursor_status":
        d = _object(data, {"isAuthenticated", "status"}, {"isAuthenticated"})
        signed_in = _bool(d["isAuthenticated"])
        _enum(d.get("status"), {"authenticated", "unauthenticated", "unknown"})
        method = provider = None
    else:
        d = _object(data, {"signed_in"}, {"signed_in"})
        signed_in = _bool(d["signed_in"])
        method = provider = None
    return {"authentication": _field(at, {"signed_in": signed_in, "auth_method": method,
                                         "api_provider": provider})}


def _claude_statusline(data: Any, at: str, now: int) -> dict[str, Any]:
    d = _object(data, {"model", "rate_limits"})
    result = {}
    if d.get("model") is not None:
        m = _object(d["model"], {"id"}, {"id"})
        model = _str(m["id"], r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
        result["model"] = _field(at, {"id": model, "kind": "actual-session"})
    if d.get("rate_limits") is None:
        return result
    r = _object(d["rate_limits"], {"five_hour", "seven_day", "spend_limit"})
    windows = []
    for kind, mins in (("five_hour", 300), ("seven_day", 10080), ("spend_limit", None)):
        if r.get(kind) is None:
            continue
        keys = {"used_percentage", "resets_at"}
        if kind == "spend_limit":
            keys |= {"used_usd", "limit_usd", "period"}
        w = _object(r[kind], keys, {"used_percentage"})
        amounts = [None if w.get(key) is None else _number(w[key])
                   for key in ("used_usd", "limit_usd")]
        period = _enum(w.get("period"), {"monthly", "weekly", "daily"})
        windows.append(_window("claude", kind, _number(w["used_percentage"], high=100),
                               mins, _epoch(w.get("resets_at")), now,
                               amounts[0], amounts[1], period))
    windows.sort(key=lambda w: (w["bucket_id"], w["window_kind"]))
    result["quota"] = _field(at, windows or None)
    return result


def normalize_fixture(document: Any, observed_at: str, evaluation_at: str) -> dict[str, Any]:
    """Return one minimized fixture receipt, not real provider evidence."""
    _bounded(document)
    try:
        if len(json.dumps(document, ensure_ascii=True, allow_nan=False).encode()) > MAX_BYTES:
            _invalid()
    except (ValueError, OverflowError, RecursionError) as exc:
        raise ValueError(INVALID) from exc
    keys = {"schema", "source", "expected_scope", "observed_scope", "status", "reason", "fields"}
    d = _object(document, keys, keys)
    if d["schema"] != "factory-provider-observation-fixture/1":
        _invalid()
    source = _object(d["source"], {"kind", "version"}, {"kind", "version"})
    kind = _choice(source["kind"], set(SOURCES))
    version = _str(source["version"], r"[0-9][A-Za-z0-9.-]{0,31}")
    expected, actual = _scope(d["expected_scope"]), _scope(d["observed_scope"])
    observed, evaluation = _utc(observed_at), _utc(evaluation_at)
    age = int((evaluation - observed).total_seconds())
    if age < 0:
        _invalid()
    now = int(evaluation.timestamp())
    fresh = age <= FRESH_SECONDS
    status = _choice(d["status"], {"observed", *FAILURES})
    reason = d["reason"]
    values = d["fields"]
    if status == "observed":
        if reason is not None or kind not in OBSERVED or type(values) is not dict:
            _invalid()
        if kind == "codex_host_quota":
            observed_fields = _codex(values, observed_at, now)
        elif kind == "claude_statusline":
            observed_fields = _claude_statusline(values, observed_at, now)
        else:
            observed_fields = _auth(values, kind, observed_at)
    else:
        if values is not None:
            _invalid()
        reason = _choice(reason, FAILURES[status])
        observed_fields = {}
    if kind == "owner_workspace_settings" and (status, reason) != ("refused", "permission-refused"):
        _invalid()
    if kind in {"dot_quota", "duet_quota"} and (status, reason) not in {
        ("unavailable", "not-exposed"), ("not-probed", "not-probed"),
    }:
        _invalid()

    mismatch = expected != actual or expected["source_kind"] != kind
    alias = None if mismatch else expected["account_alias"]
    if mismatch:
        status, reason = "scope-mismatch", "scope-mismatch"
    elif status == "observed" and not fresh:
        status, reason = "stale", "stale-observation"

    field_status = "refused" if status == "refused" else "stale" if status == "stale" else "unknown"
    field_reason = reason if status != "observed" else "not-exposed"
    fields = {name: _field(observed_at, status=field_status, reason=field_reason)
              for name in FIELDS}
    if status == "observed":
        fields.update(observed_fields)
    return {
        "schema": "factory-provider-observation/1", "fixture_only": True, "authority": "none",
        "source": {"kind": kind, "version": version}, "scope": expected,
        "observed_at": observed_at, "evaluated_at": evaluation_at, "age_seconds": age,
        "freshness": "current" if fresh else "stale", "status": status, "reason": reason,
        "account": {"identity_status": "unknown" if alias is None else "synthetic-bound",
                    "scope_alias": alias},
        **fields,
        "effects": {"provider_turns": 0, "network_calls": 0, "writes": 0,
                    "authority_granted": False},
    }
