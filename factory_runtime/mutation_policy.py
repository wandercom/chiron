"""Only a separately pinned, closed merge-base policy can name a mutation callable."""

import argparse
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from factory_core.manifest import digest_obj
from factory_core.mutation_calls import valid_name
from factory_core.refactor_policy import Refusal, document, literal
from factory_runtime.refactor_objects import pin
from factory_runtime.review_objects import Catalog
from factory_runtime.review_policy import pinned_files, public_id, rule_witnesses

if TYPE_CHECKING:
    from factory_runtime.owner_http_parser import HttpParser

_MODULE = re.compile(r"(?:@[\w.-]+/)?[\w.-]+(?:/[\w.-]+)*", re.ASCII)
_POLICY = {"schema", "revision", "owners", "rules"}
_COMMON = {"id", "kind", "from", "owner", "module", "export", "arity"}
_ATOMIC = _COMMON | {"argument", "property", "value"}


def _selector(value: Any) -> bool:
    return (
        isinstance(value, str)
        and literal(value.removesuffix("/"))
        and value.removesuffix("/").count("/") < 64
    )


def _rows(value: Any) -> bool:
    return isinstance(value, list) and 1 <= len(value) <= 64


_HTTP = {"id", "kind", "from", "owner", "origin", "method", "route", "arity", "route_argument"}
_BODY = _HTTP | {"argument", "body_path", "allowed_options", "property", "value"}
_NAMED = {"kind", "module", "export"}
_FACTORY = _NAMED | {"factory", "receiver", "initializer_sha256"}
_OPTIONS = {"cache", "credentials", "headers", "keepalive", "mode", "redirect", "referrerPolicy"}
# This is the spelling in a declaration. No path or package resolution follows.
_SPECIFIER = re.compile(r"(?:(?:\.\.?/)+|[@~#]/?)?[\w.-]+(?:/[\w.-]+)*", re.ASCII)
_ROUTE = re.compile(r"/[a-zA-Z0-9_./{}:-]*")


def _field(name: Any) -> bool:
    return valid_name(name, binding=False) and name != "toJSON"


def _origin(origin: Any) -> bool:
    if (
        not isinstance(origin, dict)
        or not isinstance(origin.get("module"), str)
        or len(origin["module"]) > 1024
        or not _SPECIFIER.fullmatch(origin["module"])
    ):
        return False
    if origin.keys() == _NAMED and origin["kind"] == "named-import":
        return valid_name(origin["export"], binding=True)
    return (
        origin.keys() == _FACTORY
        and origin["kind"] == "factory-const"
        and valid_name(origin["factory"], binding=True)
        and valid_name(origin["receiver"], binding=True)
        and origin["export"] in ("default", origin["factory"])
        and origin["receiver"] != origin["factory"]
        and isinstance(origin["initializer_sha256"], str)
        and bool(re.fullmatch("sha256:[0-9a-f]{64}", origin["initializer_sha256"]))
    )


def _http_rules(policy: dict[str, Any]) -> None:
    from factory_runtime.owner_http_parser import PARSER

    if policy["parser"] != PARSER:
        raise Refusal("mutation-policy-invalid")
    ids = set()
    routes = set()
    indices: dict[tuple[str, str], int] = {}
    for rule in policy["rules"]:
        atomic = isinstance(rule, dict) and rule.get("kind") == "required-atomic-body"
        if (
            not isinstance(rule, dict)
            or rule.keys() != (_BODY if atomic else _HTTP)
            or (not atomic and rule["kind"] != "owner-api-route")
            or not public_id(rule["id"])
            or rule["id"] in ids
            or not public_id(rule["owner"])
            or rule["owner"] == "unknown"
            or not _rows(rule["from"])
            or not all(map(_selector, rule["from"]))
            or len(set(map(str.casefold, rule["from"]))) != len(rule["from"])
            or not _origin(rule["origin"])
            or not _field(rule["method"])
            or not isinstance(rule["route"], str)
            or len(rule["route"]) > 1024
            or not _ROUTE.fullmatch(rule["route"])
            or type(rule["arity"]) is not int
            or not 1 <= rule["arity"] <= 32
            or type(rule["route_argument"]) is not int
            or not 0 <= rule["route_argument"] < rule["arity"]
        ):
            raise Refusal("mutation-policy-invalid")
        if atomic:
            path, options = rule["body_path"], rule["allowed_options"]
            if (
                rule["arity"] != 2
                or type(rule["argument"]) is not int
                or rule["argument"] != 1 - rule["route_argument"]
                or not _rows(path)
                or len(path) > 8
                or not all(map(_field, path))
                or not isinstance(options, list)
                or not all(isinstance(k, str) and k in _OPTIONS for k in options)
                or len(options) != len(set(options))
                or path[0] in options
                or not _field(rule["property"])
                or rule["value"] is not True
            ):
                raise Refusal("mutation-policy-invalid")
        key = digest_obj(rule["origin"]), rule["method"]
        pair = key, rule["route"]
        index = rule["route_argument"]
        if pair in routes or indices.setdefault(key, index) != index:
            raise Refusal("mutation-policy-invalid")
        routes.add(pair)
        ids.add(rule["id"])


def _parse(data: bytes) -> dict[str, Any]:
    policy = document(data)
    flat = policy.keys() == _POLICY and policy["schema"] == "factory-mutation-policy/1"
    nested = (
        policy.keys() == _POLICY | {"call_grammar"}
        and policy["schema"] == "factory-mutation-policy/2"
        and policy["call_grammar"] == "nested-explicit/1"
    )
    http = (
        policy.keys() == _POLICY | {"call_grammar", "parser"}
        and policy["schema"] == "factory-mutation-policy/3"
        and policy["call_grammar"] == "owner-http/1"
    )
    if (
        not (flat or nested or http)
        or not public_id(policy["revision"])
        or not _rows(policy["owners"])
        or not _rows(policy["rules"])
    ):
        raise Refusal("mutation-policy-invalid")
    prefixes: set[str] = set()
    for row in policy["owners"]:
        if (
            not isinstance(row, dict)
            or row.keys() != {"prefix", "owner"}
            or not _selector(row["prefix"])
            or row["prefix"].casefold() in prefixes
            or not public_id(row["owner"])
            or row["owner"] == "unknown"
        ):
            raise Refusal("mutation-policy-invalid")
        prefixes.add(row["prefix"].casefold())
    if http:
        _http_rules(policy)
        return policy
    ids: set[str] = set()
    origins: set[tuple[str, str]] = set()
    for rule in policy["rules"]:
        if not isinstance(rule, dict):
            raise Refusal("mutation-policy-invalid")
        atomic = rule.get("kind") == "required-atomic-argument"
        if (
            rule.keys() != (_ATOMIC if atomic else _COMMON)
            or (not atomic and rule["kind"] != "direct-foreign-mutation")
            or not public_id(rule["id"])
            or rule["id"] in ids
            or not public_id(rule["owner"])
            or rule["owner"] == "unknown"
            or not _rows(rule["from"])
            or not all(map(_selector, rule["from"]))
            or len(set(map(str.casefold, rule["from"]))) != len(rule["from"])
            or not isinstance(rule["module"], str)
            or not _MODULE.fullmatch(rule["module"])
            or not literal(rule["module"].removeprefix("@"))
            or not valid_name(rule["export"], binding=True)
            or (rule["module"], rule["export"]) in origins
            or type(rule["arity"]) is not int
            or not 0 <= rule["arity"] <= 32
        ):
            raise Refusal("mutation-policy-invalid")
        if atomic and (
            type(rule["argument"]) is not int
            or not 0 <= rule["argument"] < rule["arity"]
            or not valid_name(rule["property"], binding=False)
            or rule["value"] is not True
        ):
            raise Refusal("mutation-policy-invalid")
        ids.add(rule["id"])
        origins.add((rule["module"], rule["export"]))
    return policy


@dataclass(frozen=True)
class MutationPolicy:
    policy: dict[str, Any]
    evidence: dict[str, Any]
    parser: "HttpParser | None" = None

    @classmethod
    def read(
        cls, repo: Path, args: argparse.Namespace, base: Catalog, head: Catalog
    ) -> "MutationPolicy | None":
        path, blob = args.mutation_anchor_path, args.mutation_anchor_blob
        values = (
            args.mutation_policy,
            args.mutation_policy_sha256,
            path,
            blob,
            args.mutation_anchor_sha256,
        )
        binary = getattr(args, "mutation_parser", None)
        supplied = getattr(args, "mutation_parser_sha256", None)
        if (binary is None) != (supplied is None):
            raise Refusal("invalid-request")
        if all(value is None for value in values) and binary is None:
            return None
        if None in values or not literal(path) or path.count("/") >= 64:
            raise Refusal("invalid-request")
        expected = pin(args.mutation_policy_sha256, "policy-digest-mismatch")
        anchor_pin = pin(args.mutation_anchor_sha256, "anchor-mismatch")
        data, anchor = pinned_files(
            repo, base, args.mutation_policy, expected, path, blob, anchor_pin
        )
        policy = _parse(data)
        if _parse(anchor.data) != policy:
            raise Refusal("anchor-mismatch")
        evidence = dict(
            schema=policy["schema"],
            revision=policy["revision"],
            sha256=expected,
            projection_digest=digest_obj(policy),
            owners_digest=digest_obj(policy["owners"]),
            scope_digest=digest_obj(dict(repo_id=args.repo_id, paths=sorted(args.path))),
            anchor=dict(
                commit=base.commit,
                tree=base.tree,
                sha256=anchor_pin,
                **anchor.evidence(0, len(anchor.data)),
            ),
            rules=rule_witnesses(anchor, policy["rules"]),
            head=dict(path=path, **head.describe(path)),
        )
        if "call_grammar" in policy:
            evidence["call_grammar"] = policy["call_grammar"]
        if (binary is not None) != ("parser" in policy):
            raise Refusal("invalid-request")
        if binary is not None and supplied is not None:
            from factory_runtime.owner_http_parser import HttpParser

            parser = HttpParser.bind(binary, supplied, policy["parser"], repo)
            evidence["parser"] = parser.evidence()
            return cls(policy, evidence, parser)
        return cls(policy, evidence)
