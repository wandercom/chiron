"""A pinned owner can bound one advisory edit. No policy field grants execution."""

import json
import re
from typing import Any

from factory_core.arch_policy import matches, parse_policy
from factory_core.manifest import digest_obj

KIND = "simplify-boolean-return"
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
_PATH = re.compile(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*")
_REACH = {"disposition", "entrypoints", "paths", "resolver", "public_external_entrypoints"}


class Refusal(ValueError):
    """Only a stable reason code, never input bytes or a host path."""


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(items) != len(dict(items)):
        raise ValueError("duplicate field")
    return dict(items)


def document(data: bytes) -> dict[str, Any]:
    value = json.loads(data.decode(), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("expected object")
    return value


def identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def literal(path: Any) -> bool:
    return (
        isinstance(path, str)
        and len(path) <= 1024
        and bool(_PATH.fullmatch(path))
        and not {".", "..", ".git"}.intersection(path.lower().split("/"))
        and all(len(part) <= 255 for part in path.split("/"))
    )


def _selector(value: Any) -> bool:
    return isinstance(value, str) and literal(value.removesuffix("/"))


def _paths(values: Any, *, files: bool = False) -> bool:
    return (
        isinstance(values, list)
        and 0 < len(values) <= 64
        and all((literal if files else _selector)(v) for v in values)
        and len(values) == len(set(values))
    )


def owner_of(policy: dict[str, Any], path: str) -> str | None:
    """A slash-terminated selector is a directory. Equal prefixes are rejected at load."""
    domains = (row for row in policy["owners"] if matches(path, [row["prefix"]]))
    selected = max(domains, key=lambda row: len(row["prefix"]), default=None)
    return selected["owner"] if selected and selected["owner"] != "unknown" else None


def parse_owner_policy(data: bytes, repo: str, merge_base: str) -> dict[str, Any]:
    policy = document(data)
    required = {
        "schema",
        "repo",
        "effective_merge_base",
        "revision",
        "owners",
        "refactors",
        "architecture",
    }
    if (
        set(policy) - {"reachability"} != required
        or policy["schema"] != "factory-owner-refactor/1"
        or policy["repo"] != repo
        or policy["effective_merge_base"] != merge_base
        or not identifier(policy["revision"])
        or not isinstance(policy["owners"], list)
        or not isinstance(policy["refactors"], list)
        or max(len(policy["owners"]), len(policy["refactors"])) > 64
    ):
        raise Refusal("policy-invalid")
    prefixes: set[str] = set()
    owners: set[str] = set()
    for row in policy["owners"]:
        if (
            not isinstance(row, dict)
            or row.keys() != {"owner", "prefix"}
            or not _selector(row["prefix"])
            or row["prefix"] in prefixes
            or (row["owner"] is not None and not identifier(row["owner"]))
        ):
            raise Refusal("owner-unknown")
        prefixes.add(row["prefix"])
        if row["owner"] not in (None, "unknown"):
            owners.add(row["owner"])
    seen: set[str] = set()
    for row in policy["refactors"]:
        if (
            not isinstance(row, dict)
            or row.keys() != {"kind", "owner", "max_changed_lines", "paths"}
            or row["kind"] != KIND
            or not identifier(row["owner"])
            or row["owner"] in seen
            or type(row["max_changed_lines"]) is not int
            or row["max_changed_lines"] <= 0
            or not _paths(row["paths"])
        ):
            raise Refusal("policy-invalid")
        if row["owner"] not in owners:
            raise Refusal("owner-unknown")
        seen.add(row["owner"])

    arch = parse_policy(json.dumps(policy["architecture"], allow_nan=False).encode())
    if (
        not identifier(arch["revision"])
        or len(arch["rules"]) > 64
        or any(not identifier(r["id"]) for r in arch["rules"])
    ):
        raise Refusal("policy-invalid")
    if "reachability" in policy:
        scope = policy["reachability"]
        if (
            not isinstance(scope, dict)
            or scope.keys() != _REACH
            or scope["disposition"] != "report-only"
            or not _paths(scope["paths"])
            or not _paths(scope["entrypoints"], files=True)
            or not isinstance(scope["resolver"], str)
            or not isinstance(scope["public_external_entrypoints"], str)
        ):
            raise Refusal("policy-invalid")
    return policy


def projection(policy: dict[str, Any]) -> dict[str, Any]:
    """An embedded policy has no standalone file. Address its canonical JSON bytes."""
    arch = policy["architecture"]
    return {**arch, "sha256": digest_obj(arch).removeprefix("sha256:")}


def permitted_owner(policy: dict[str, Any], path: str, changed_lines: int) -> str:
    owner = owner_of(policy, path)
    if owner is None:
        raise Refusal("owner-unknown")
    for rule in policy["refactors"]:
        if (
            owner == rule["owner"]
            and matches(path, rule["paths"])
            and changed_lines <= rule["max_changed_lines"]
        ):
            return owner
    raise Refusal("patch-out-of-scope")
