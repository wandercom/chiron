"""Only closed, pinned policy data can authorize a forbidden dependency finding."""

import json
import re
from typing import Any


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(items)) != len(items):
        raise ValueError("duplicate key")
    return dict(items)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _selector(value: Any, package: bool) -> bool:
    if not _text(value) or re.search(r"[\\*?\[\]\x00-\x1f]", value):
        return False
    if any(part in ("", ".", "..") for part in value.removesuffix("/").split("/")):
        return False
    if package:
        # json.loads combines valid UTF-16 pairs, so any remaining surrogate is unpaired.
        if re.search(r"[\ud800-\udfff]", value):
            return False
        return bool(re.fullmatch(r"(?:@[^/\s]+/)?[^@/\s][^/\s]*", value))
    return not re.match(r"^[a-zA-Z]:/", value)


def parse_policy(data: bytes) -> dict[str, Any]:
    policy = json.loads(data.decode(), object_pairs_hook=_unique)
    if (
        not isinstance(policy, dict)
        or policy.get("schema") not in ("factory-arch-policy/1", "factory-arch-policy/2")
        or policy.keys() != ({"schema", "revision", "rules", "functional_core"}
                             if policy.get("schema") == "factory-arch-policy/2"
                             else {"schema", "revision", "rules"})
        or not _text(policy["revision"])
        or not isinstance(policy["rules"], list)
    ):
        raise ValueError("invalid policy")
    seen = set()
    for rule in policy["rules"]:
        if (
            not isinstance(rule, dict)
            or rule.keys() - {"id", "kind", "from", "to", "to_packages"}
            or rule.get("kind") != "forbidden-dependency"
            or not _text(rule.get("id"))
            or rule["id"] in seen
            or not rule.get("from")
            or not (rule.get("to") or rule.get("to_packages"))
        ):
            raise ValueError("invalid rule")
        seen.add(rule["id"])
        for key in ("from", "to", "to_packages"):
            values = rule.get(key, [])
            if not isinstance(values, list) or not all(
                _selector(v, key == "to_packages") for v in values
            ):
                raise ValueError("invalid selector")
    if policy["schema"] == "factory-arch-policy/2":
        declaration = policy["functional_core"]
        if (
            not isinstance(declaration, dict)
            or declaration.keys() != {"rule_id", "shell"}
            or not _text(declaration["rule_id"])
            or declaration["rule_id"] not in seen
            or not isinstance(declaration["shell"], list)
            or not declaration["shell"]
            or not all(_selector(value, False) for value in declaration["shell"])
        ):
            raise ValueError("invalid functional core declaration")
    return policy


def matches(path: str, selectors: list[str]) -> bool:
    return any(path.startswith(s) if s.endswith("/") else path == s for s in selectors)


def forbids(rule: dict[str, Any], target: str) -> bool:
    kind, _, name = target.partition(":")
    if kind == "path":
        return matches(name, rule.get("to", []))
    return any(name == s or name.startswith(s + "/") for s in rule.get("to_packages", []))
