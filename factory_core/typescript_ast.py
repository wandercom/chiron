"""Read a complete parent-first lint projection against the original UTF-8 blob.

The plugin sends structure, never identifier or literal text. Its ranges count UTF-16 units.
Only the source bytes can supply names, exact spellings and half-open evidence ranges.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from factory_core.mutation_calls import Span, Unsupported, valid_name

_TOKEN = re.compile(r"[a-zA-Z][a-zA-Z0-9]*")
_FLAGS = {"computed", "optional", "shorthand", "method", "declare", "static", "definite"}
MAX_NODES = 24000
_TRIVIA = re.compile(r"/\*[\s\S]*?\*/|//[^\r\n\u2028\u2029]*|[\s\ufeff]+")
_LISTS = {
    "Program": re.compile(r";*"),
    "BlockStatement": re.compile(r"\{;*\}"),
    "ClassBody": re.compile(r"\{;*\}"),
    "StaticBlock": re.compile(r"(?:static)?\{;*\}|static"),
    "SwitchCase": re.compile(r"(?:case[(]*[)]*|default):;*"),
    "ArrayExpression": re.compile(r"\[[,()]*\]"),
    "ArrayPattern": re.compile(r"\[[,()]*\]"),
    "ObjectExpression": re.compile(r"\{,*\}"),
}
_DEFAULT = re.compile(
    rb"""(?:true|false|null|(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|"[^"\\\r\n]*"|'[^'\\\r\n]*')"""
)


@dataclass(eq=False, slots=True)
class Node:
    type: str
    role: str
    parent: Node | None
    span: Span
    kind: str
    flags: frozenset[str]
    children: list[Node] = field(default_factory=list)

    def all(self, role: str) -> list[Node]:
        return [child for child in self.children if child.role == role]

    def one(self, role: str) -> Node:
        items = self.all(role)
        if len(items) != 1:
            raise Unsupported("unsupported-syntax")
        return items[0]

    def ancestors(self) -> Iterator[Node]:
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def raw(self, data: bytes) -> bytes:
        return data[slice(*self.span)]


def punctuation(data: bytes, start: int, end: int) -> str:
    return _TRIVIA.sub("", data[start:end].decode())


def _check_child(parent: Node, child: Node) -> None:
    """An in-file offset is insufficient. A witness must belong to its enclosing syntax."""
    start, end = child.span
    if parent.span[0] <= start <= end <= parent.span[1]:
        return
    # Identifier ranges stop before the type annotation. Deno can also report
    # just the dots for a spread. Both tails must still fit the containing node.
    annotation = child.role == "typeAnnotation" and parent.type in (
        "Identifier", "ArrayPattern", "ObjectPattern", "RestElement"
    )
    spread = child.role == "argument" and parent.type in ("SpreadElement", "RestElement")
    if (
        not (annotation or spread)
        or not parent.parent
        or not parent.span[1] <= start <= end <= parent.parent.span[1]
    ):
        raise Unsupported("parser-protocol")


def _pattern_gap(data: bytes, start: int, end: int) -> str:
    # Source NULs are forbidden. If a line comment consumes this sentinel it also
    # covers the next claimed token, so the gap cannot justify that boundary.
    rest = _TRIVIA.sub("", data[start:end].decode() + "\0")
    if start > end or not rest.endswith("\0"):
        raise Unsupported("incomplete-syntax")
    return rest[:-1]


def _pattern_field(pattern: Node, prop: Node, data: bytes) -> Span:
    """Deno 2.9.8 may repeat the entire pattern range for every shorthand Property.

    Use only the exact binding leaves for coverage. Keep the original nodes intact
    so the whole-module census still sees every binding, including defaulted ones.
    """
    if (
        prop.type != "Property" or prop.role != "properties" or prop.kind != "init"
        or prop.flags - {"shorthand"} or len(prop.children) != 2
    ):
        raise Unsupported("unsupported-object-pattern")
    key, value = prop.one("key"), prop.one("value")
    binding = value
    if value.type == "AssignmentPattern":
        binding, default = value.one("left"), value.one("right")
        if (
            len(value.children) != 2 or value.flags or value.kind
            or default.type != "Literal" or default.children or default.flags or default.kind
            or value.span != (key.span[0], default.span[1])
            or _pattern_gap(data, key.span[1], default.span[0]) != "="
            or not _DEFAULT.fullmatch(default.raw(data))
        ):
            raise Unsupported("unsupported-object-pattern")
    interval = key.span[0], value.span[1]
    if (
        key.type != "Identifier" or key.children or key.flags or key.kind
        or binding.type != "Identifier" or binding.children or binding.flags or binding.kind
        or binding.span != key.span or not valid_name(key.raw(data).decode(), binding=True)
        or prop.span not in (interval, pattern.span)
    ):
        raise Unsupported("unsupported-object-pattern")
    return interval


def _pattern_tail(node: Node, data: bytes) -> tuple[int, str]:
    """Account for the colon once, whether the annotation is inside or after the range."""
    end = node.span[1]
    annotation = node.one("typeAnnotation") if node.all("typeAnnotation") else None
    # A clipped pattern can end at the brace. A following colon without a
    # corresponding child is missing syntax, even across intervening comments.
    boundary = annotation.span[1] if annotation else end
    if node.parent and data[boundary : boundary + 1] not in (b")", b",", b"="):
        tail = data[boundary : node.parent.span[1]].decode()
        pos = 0
        while trivia := _TRIVIA.match(tail, pos):
            pos = trivia.end()
        if tail.startswith(":", pos):
            raise Unsupported("incomplete-syntax")
    if not annotation:
        return end, "}"
    inner = annotation.one("typeAnnotation")
    raw = inner.raw(data)
    if (
        annotation.type != "TSTypeAnnotation" or len(annotation.children) != 1
        or annotation.flags or annotation.kind or inner.span[1] != annotation.span[1]
        or not inner.type.startswith("TS") or not raw or raw.strip() != raw
        or (inner.type == "TSTypeLiteral" and (raw[:1] != b"{" or raw[-1:] != b"}"))
    ):
        raise Unsupported("unsupported-object-pattern")
    attached = annotation.span[0] < end
    if attached:
        if annotation.span[1] != end:
            raise Unsupported("incomplete-syntax")
        end = annotation.span[0]
    separator = _pattern_gap(data, end, inner.span[0])
    if attached and not separator:
        return end, "}:"
    if separator != ":":
        raise Unsupported("incomplete-syntax")
    return end, "}"


def _complete_pattern(node: Node, data: bytes) -> None:
    if node.flags or node.kind:
        raise Unsupported("unsupported-object-pattern")
    cursor = node.span[0]
    end, suffix = _pattern_tail(node, data)
    seen: set[bytes] = set()
    for prop in node.children:
        if prop.role == "typeAnnotation":
            continue
        first, last = _pattern_field(node, prop, data)
        name = prop.one("key").raw(data)
        if (
            name in seen or not cursor <= first < last <= end
            or _pattern_gap(data, cursor, first) != ("," if seen else "{")
        ):
            raise Unsupported("incomplete-syntax")
        seen.add(name)
        cursor = last
    tails = (suffix, "," + suffix) if seen else ("{" + suffix,)
    if _pattern_gap(data, cursor, end) not in tails:
        raise Unsupported("incomplete-syntax")


def _complete_lists(nodes: list[Node], data: bytes) -> None:
    """Deno 2.9.8 can silently stop a statement list at an empty statement or an array
    at an elision. Account for the spaces between *and after* the returned children.
    The only admissible remainder is the enclosing syntax and trivia.
    """
    for node in nodes:
        if node.type == "ObjectPattern":
            _complete_pattern(node, data)
            continue
        grammar = _LISTS.get(node.type)
        if not grammar:
            continue
        cursor, end = (0, len(data)) if node.type == "Program" else node.span
        gaps: list[str] = []
        for child in sorted(node.children, key=lambda c: c.span):
            if child.role == "typeAnnotation" and child.span[0] >= end:
                continue
            first, last = child.span
            if child.type in ("SpreadElement", "RestElement"):
                # Some lint ranges cover just the three dots.
                last = max(last, child.one("argument").span[1])
            if not cursor <= first < last <= end:
                raise Unsupported("incomplete-syntax")
            gaps.append(punctuation(data, cursor, first))
            cursor = last
        gaps.append(punctuation(data, cursor, end))
        if not grammar.fullmatch("".join(gaps)):
            raise Unsupported("incomplete-syntax")


def _offsets(data: bytes) -> list[int]:
    positions = [0]
    for char in data.decode():
        end = positions[-1] + len(char.encode())
        if ord(char) > 0xFFFF:
            positions.append(-1)  # A surrogate pair has no interior byte boundary.
        positions.append(end)
    return positions


def projection(data: bytes, result: dict[str, Any]) -> list[Node]:
    """Validate the complete protocol before inspecting even the first reference."""
    positions = _offsets(data)
    if (
        result.keys() != {"units", "nodes"}
        or type(result["units"]) is not int
        or result["units"] != len(positions) - 1
        or not isinstance(result["nodes"], list)
        or not 1 <= len(result["nodes"]) <= MAX_NODES
    ):
        raise Unsupported("parser-protocol")
    nodes: list[Node] = []
    depths: list[int] = []
    for row in result["nodes"]:
        if not isinstance(row, list) or len(row) != 7:
            raise Unsupported("parser-protocol")
        name, role, index, start, end, kind, flags = row
        if (
            not all(isinstance(v, str) and _TOKEN.fullmatch(v) for v in (name, role))
            or not isinstance(kind, str)
            or (kind and not _TOKEN.fullmatch(kind))
            or not isinstance(flags, list)
            or not all(isinstance(f, str) and f in _FLAGS for f in flags)
            or len(set(flags)) != len(flags)
            or not all(type(n) is int for n in (index, start, end))
            or not 0 <= start <= end < len(positions)
            or (name in ("Identifier", "JSXIdentifier", "Literal") and start == end)
            or min(positions[start], positions[end]) < 0
            or (not nodes and (name, role, index) != ("Program", "root", -1))
            or (nodes and (name == "Program" or role == "root" or not 0 <= index < len(nodes)))
        ):
            raise Unsupported("parser-protocol")
        parent = nodes[index] if nodes else None
        depth = depths[index] + 1 if nodes else 0
        if depth > 128:
            raise Unsupported("syntax-limit")
        span = positions[start], positions[end]
        node = Node(name, role, parent, span, kind, frozenset(flags))
        if parent:
            _check_child(parent, node)
            parent.children.append(node)
        nodes.append(node)
        depths.append(depth)
    _complete_lists(nodes, data)
    return nodes
