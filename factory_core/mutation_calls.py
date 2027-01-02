"""Recognize whole, flat modules. A skipped statement could change the binding of every call.

Only the Factory lexer sees source. No symbol lookup, project configuration, execution or
recovery after a syntax gap. All ranges are half-open offsets into the original bytes.
"""

import re
from typing import NamedTuple

from factory_core.arch_lexer import code_tokens

_NAME = re.compile(r"[a-zA-Z_$][\w$]*", re.ASCII)
_RESERVED = frozenset(
    "arguments await break case catch class const continue debugger default delete do else enum "
    "eval export extends false finally for function if implements import in instanceof interface "
    "let new null package private protected public return static super switch this throw true "
    "try typeof var void while with yield".split()
)
_NEWLINE = re.compile(rb"[\r\n]|\xe2\x80[\xa8\xa9]")
type Span = tuple[int, int]


class Unsupported(ValueError):
    """Only fixed reason codes may leave the parser."""


class _Binding(NamedTuple):
    module: str
    export: str
    declaration: Span
    name: Span


class _Field(NamedTuple):
    key: Span
    literal: Span
    value: bytes


class _Argument(NamedTuple):
    span: Span
    fields: dict[str, _Field] | None


class Call(NamedTuple):
    binding: _Binding
    span: Span
    arguments: list[_Argument]


def valid_name(name: object, *, binding: bool) -> bool:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        return False
    return name not in _RESERVED if binding else name != "__proto__"


def _string(raw: bytes) -> bool:
    return raw.startswith((b"'", b'"')) and b"\\" not in raw


class _Module:
    def __init__(self, data: bytes):
        self.data = data
        self.tokens = list(code_tokens(data, tsx=False))
        self.tokens.append((b"", len(data)))
        self.i = 0
        self.names: set[str] = set()
        self.imports: dict[str, _Binding] = {}

    @property
    def current(self) -> bytes:
        return self.tokens[self.i][0]

    @property
    def end(self) -> int:
        raw, start = self.tokens[self.i - 1]
        return start + len(raw)

    def take(self, expected: bytes | None = None) -> tuple[bytes, int]:
        token = self.tokens[self.i]
        if not token[0] or (expected is not None and token[0] != expected):
            raise Unsupported("unsupported-syntax")
        self.i += 1
        return token

    def declare(self) -> tuple[str, Span]:
        raw, start = self.take()
        name = raw.decode()
        if not valid_name(name, binding=True) or name in self.names:
            raise Unsupported("ambiguous-binding")
        self.names.add(name)
        return name, (start, self.end)

    def named_import(self) -> None:
        _, start = self.take(b"import")
        self.take(b"{")
        names = []
        while self.current != b"}":
            names.append(self.declare())
            if self.current == b"as":
                raise Unsupported("import-alias")
            if self.current != b",":
                break
            self.take()
        self.take(b"}")
        self.take(b"from")
        raw, _ = self.take()
        if not _string(raw):
            raise Unsupported("unknown-origin")
        module = raw[1:-1].decode()
        for name, span in names:
            self.imports[name] = _Binding(module, name, (start, self.end), span)

    def scalar(self) -> bytes:
        raw, _ = self.take()
        if _string(raw) or raw in (b"true", b"false", b"null") or re.fullmatch(rb"0|[1-9]\d*", raw):
            return raw
        raise Unsupported("nonliteral-value")

    def argument(self) -> _Argument:
        start = self.tokens[self.i][1]
        if self.current != b"{":
            self.scalar()
            return _Argument((start, self.end), None)
        self.take()
        fields: dict[str, _Field] = {}
        while self.current != b"}":
            raw, pos = self.take()
            key = (raw[1:-1] if _string(raw) else raw).decode()
            if not valid_name(key, binding=False) or key in fields:
                raise Unsupported("ambiguous-object")
            key_span = (pos, self.end)
            self.take(b":")
            offset = self.tokens[self.i][1]
            value = self.scalar()
            fields[key] = _Field(key_span, (offset, self.end), value)
            if self.current != b",":
                break
            self.take()
        self.take(b"}")
        return _Argument((start, self.end), fields)

    def arguments(self) -> list[_Argument]:
        self.take(b"(")
        args = []
        while self.current != b")":
            args.append(self.argument())
            if self.current != b",":
                break
            self.take()
        self.take(b")")
        return args

    def call_site(self) -> tuple[str, Span, list[_Argument]]:
        raw, start = self.take()
        name = raw.decode()
        if not valid_name(name, binding=True) or self.current != b"(":
            raise Unsupported("unsupported-call-or-statement")
        args = self.arguments()
        return name, (start, self.end), args

    def imported_binding(self, name: str) -> _Binding:
        binding = self.imports.get(name)
        if binding is None:
            raise Unsupported("unsupported-call-or-statement")
        return binding

    def parse(self) -> list[Call]:
        sites = []
        while self.current:
            if self.current == b";":
                self.take()
                continue
            if self.current == b"import":
                self.named_import()
            elif self.current in (b"const", b"export"):
                exported = self.current == b"export"
                if exported:
                    self.take()
                if exported and self.current == b"{":
                    self.take()
                    self.take(b"}")  # Empty module marker only.
                else:
                    self.take(b"const")
                    self.declare()
                    self.take(b"=")
                    self.scalar()
            elif _string(self.current):
                self.take()
            else:
                sites.append(self.call_site())
            if self.current not in (b"", b";") and not _NEWLINE.search(
                self.data, self.end, self.tokens[self.i][1]
            ):
                raise Unsupported("unsupported-statement-boundary")
        # Static imports bind throughout the module, including before their declarations.
        return [Call(self.imported_binding(name), span, args) for name, span, args in sites]


def direct_calls(data: bytes) -> list[Call]:
    """Return a complete parse or abstain, including for malformed or unsupported tails."""
    if b"\0" in data:
        raise Unsupported("invalid-source")
    try:
        data.decode()
        return _Module(data).parse()
    except Unsupported:
        raise
    except (ValueError, RecursionError) as exc:
        raise Unsupported("parse-uncertain") from exc
