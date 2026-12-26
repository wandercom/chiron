"""Attest only direct HTTP calls and closed source literals, never transmitted requests."""

import re
from typing import Any

from factory_core.advisory import Source
from factory_core.mutation_calls import Unsupported, valid_name
from factory_core.typescript_ast import Node

type Row = dict[str, Any]
_NUMBER = re.compile(rb"(?:0|[1-9][0-9]*)(?:[.][0-9]+)?")
_FACTORY_KEYS = {"baseUrl", "baseURL", "basePath", "prefixUrl", "headers"}
_FIELD_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def string(node: Node, data: bytes) -> str:
    raw = node.raw(data)
    if (
        node.type != "Literal"
        or raw[:1] not in (b"'", b'"')
        or raw[-1:] != raw[:1]
        or b"\\" in raw
    ):
        raise Unsupported("nonliteral-string")
    return raw[1:-1].decode()


def _properties(obj: Node, data: bytes, *, headers: bool = False) -> dict[str, Node]:
    if (
        obj.type != "ObjectExpression"
        or data[obj.span[0] : obj.span[0] + 1] != b"{"
        or data[obj.span[1] - 1 : obj.span[1]] != b"}"
    ):
        raise Unsupported("nonliteral-object")
    fields: dict[str, Node] = {}
    for prop in obj.children:
        if (
            prop.type != "Property"
            or prop.role != "properties"
            or prop.kind != "init"
            or prop.flags - {"shorthand"}
        ):
            raise Unsupported("ambiguous-object")
        key = prop.one("key")
        name = key.raw(data).decode() if key.type == "Identifier" else string(key, data)
        if headers:
            valid = _FIELD_NAME.fullmatch(name) is not None
            name = name.lower()
            valid = valid and name not in ("__proto__", "tojson")
        else:
            valid = valid_name(name, binding=False) and name != "toJSON"
        if (
            not valid
            or name in fields
            or prop.span != (key.span[0], prop.one("value").span[1])
        ):
            raise Unsupported("ambiguous-object")
        fields[name] = prop
    return fields


def _scalar(node: Node, data: bytes) -> None:
    if node.type == "Literal":
        raw = node.raw(data)
        if raw in (b"true", b"false", b"null") or _NUMBER.fullmatch(raw):
            return
        string(node, data)
        return
    raise Unsupported("nonliteral-value")


def _option(name: str, prop: Node, data: bytes) -> None:
    value = prop.one("value")
    if name == "headers":
        for header in _properties(value, data, headers=True).values():
            _scalar(header.one("value"), data)
    else:
        _scalar(value, data)


def factory_options(call: Node, data: bytes) -> None:
    """Even a pinned initializer admits no callbacks, spreads or runtime option values."""
    args = call.all("arguments")
    if not args:
        return
    if len(args) != 1:
        raise Unsupported("factory-options")
    if args[0].type == "Literal":
        string(args[0], data)
        return
    for name, prop in _properties(args[0], data).items():
        if name not in _FACTORY_KEYS:
            raise Unsupported("factory-options")
        _option(name, prop, data)


def _datum(node: Node, data: bytes) -> None:
    # Only incidental fields may be shorthand or data reads. They prove no value.
    while node.type == "MemberExpression" and not node.flags:
        if node.one("property").type != "Identifier":
            raise Unsupported("nonliteral-value")
        node = node.one("object")
    if node.type == "Identifier":
        return
    _scalar(node, data)


def body_proof(source: Source, options: Node, rule: Row) -> Row:
    """Only the final whole object can prove omission. A missing container is a gap."""
    data = source.data
    body = options
    path = []
    for i, name in enumerate(rule["body_path"]):
        fields = _properties(body, data)
        if name not in fields:
            raise Unsupported("unknown-body")
        prop = fields.pop(name)
        for key, extra in fields.items():
            if i or key not in rule["allowed_options"]:
                raise Unsupported("unknown-option")
            _option(key, extra, data)
        path.append(source.evidence(*prop.one("key").span))
        body = prop.one("value")
    fields = _properties(body, data)
    flag = fields.pop(rule["property"], None)
    for field in fields.values():
        _datum(field.one("value"), data)
    proof = dict(
        argument=source.evidence(*options.span), body_path=path, body=source.evidence(*body.span)
    )
    if flag is None:
        end = body.span[1]
        return dict(
            violation=True, reason="missing-property",
            missing_at=source.evidence(end - 1, end), **proof,
        )
    value = flag.one("value")
    if value.type != "Literal" or value.raw(data) not in (b"true", b"false") or flag.flags:
        raise Unsupported("unknown-boolean")
    false = value.raw(data) == b"false"
    return dict(
        violation=false, reason="literal-false" if false else "literal-true",
        property=source.evidence(*flag.one("key").span), literal=source.evidence(*value.span),
        **proof,
    )
