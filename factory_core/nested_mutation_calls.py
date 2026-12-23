"""Close the entire module before resolving a direct call under nested-explicit/1.

All declarations are explicit. A later declaration can shadow an earlier use, even
in a child block parsed before its parent is complete. Never skip an unknown body.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import NamedTuple

from factory_core.mutation_calls import (
    _NEWLINE,
    Call,
    Span,
    Unsupported,
    _Argument,
    _Module,
    _string,
    valid_name,
)

_MAX_BLOCKS = 32


class Location(NamedTuple):
    callee: Span
    function: Span | None
    function_name: Span | None
    blocks: tuple[Span, ...]


class _Function(NamedTuple):
    start: int
    name: Span
    asynchronous: bool


@dataclass
class _Scope:
    parent: _Scope | None = None
    function: _Function | None = None
    start: int = 0
    end: int = 0
    data: dict[str, int] = field(default_factory=dict)
    reads: list[tuple[str, int]] = field(default_factory=list)

    def chain(self) -> Iterator[_Scope]:
        scope: _Scope | None = self
        while scope is not None:
            yield scope
            scope = scope.parent

    def lookup(self, name: str) -> int | None:
        return next((s.data[name] for s in self.chain() if name in s.data), None)


class _Site(NamedTuple):
    scope: _Scope
    name: str
    callee: Span
    end: int
    arguments: list[_Argument]


class _Nested(_Module):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.scope = _Scope()
        self.scopes = [self.scope]
        self.sites: list[_Site] = []
        self.depth = 0

    def _newline(self) -> bool:
        return bool(_NEWLINE.search(self.data, self.end, self.tokens[self.i][1]))

    def _data_name(self) -> str:
        if self.scope.parent is None:
            return self.declare()[0]  # Shares the namespace of imports and named functions.
        name = self.take()[0].decode()
        if not valid_name(name, binding=True) or name in self.scope.data:
            raise Unsupported("ambiguous-binding")
        return name

    def scalar(self) -> bytes:
        """A data read can fill a value slot, but can never witness a Boolean literal."""
        name = self.current.decode()
        if not valid_name(name, binding=True):
            return super().scalar()
        _, start = self.take()
        self.scope.reads.append((name, start))
        while self.current == b".":
            self.take()
            if not valid_name(self.take()[0].decode(), binding=False):
                raise Unsupported("unsupported-member")
        return b""

    def _guard(self) -> None:
        self.take(b"(")
        if self.current == b"!":
            self.take()
        self.scalar()
        # The lexer emits punctuation one byte at a time. Whitespace cannot join an operator.
        if self.current in (b"!", b"="):
            offset = self.tokens[self.i][1]
            if not self.data.startswith((b"==", b"!="), offset):
                raise Unsupported("unsupported-guard")
            self.take()
            self.take(b"=")
            if self.data.startswith(b"=", self.end):
                self.take(b"=")
            self.scalar()
        self.take(b")")

    def _call(self) -> None:
        if self.current == b"await":
            if not self.scope.function or not self.scope.function.asynchronous:
                raise Unsupported("unsupported-await")
            self.take()
        raw, start = self.take()
        name = raw.decode()
        if not valid_name(name, binding=True) or self.current != b"(":
            raise Unsupported("unsupported-call-or-statement")
        callee = (start, self.end)
        args = self.arguments()
        self.sites.append(_Site(self.scope, name, callee, self.end, args))

    def _constant(self) -> None:
        self.take(b"const")
        name = self._data_name()
        self.take(b"=")
        if self.current == b"await":
            self._call()
        else:
            super().scalar()  # No aliases, destructuring or implicit callable bindings.
        self.scope.data[name] = self.end

    def _block(self, function: _Function | None = None) -> None:
        if self.depth >= _MAX_BLOCKS:
            raise Unsupported("nesting-limit")
        parent = self.scope
        self.scope = _Scope(parent, function or parent.function)
        self.scopes.append(self.scope)
        self.depth += 1
        if function:
            self.take(b"(")
            while self.current != b")":
                name = self._data_name()
                self.scope.data[name] = self.end
                if self.current != b",":
                    break
                self.take()
            self.take(b")")
        _, self.scope.start = self.take(b"{")
        while self.current != b"}":
            self._statement()
        self.take()
        self.scope.end = self.end
        self.scope = parent
        self.depth -= 1

    def _statement(self) -> None:
        if self.current == b";":
            self.take()
            return
        module = self.scope.parent is None
        start = self.tokens[self.i][1]
        exported = module and self.current == b"export"
        if exported:
            self.take()
        asynchronous = self.current == b"async" and self.tokens[self.i + 1][0] == b"function"
        if module and (self.current == b"function" or asynchronous):
            if asynchronous:
                self.take()
                if self._newline():
                    raise Unsupported("unsupported-statement-boundary")
            self.take(b"function")
            _, span = self.declare()
            self._block(_Function(start, span, asynchronous))
            return
        if self.current == b"const":
            self._constant()
        elif exported:
            self.take(b"{")
            self.take(b"}")
        elif module and self.current == b"import":
            self.named_import()
        elif self.current == b"{":
            self._block()
            return
        elif self.current == b"if":
            self.take()
            self._guard()
            self._block()
            if self.current == b"else":
                self.take()
                self._block()
            return
        elif _string(self.current):
            self.take()
        else:
            if self.current == b"return":
                self.take()
                if not self.scope.function or self._newline():
                    raise Unsupported("unsupported-return")
            self._call()
        if self.current not in (b"", b";", b"}") and not self._newline():
            raise Unsupported("unsupported-statement-boundary")

    def _resolve(self, site: _Site) -> tuple[Call, Location]:
        binding = self.imports.get(site.name)
        if binding is None:
            raise Unsupported("unsupported-call-or-statement")
        call = Call(binding, (site.callee[0], site.end), site.arguments)
        blocks = tuple((s.start, s.end) for s in site.scope.chain() if s.parent)[::-1]
        function = site.scope.function
        return call, Location(
            site.callee,
            (function.start, blocks[0][1]) if function else None,
            function.name if function else None,
            blocks,
        )

    def collect(self) -> list[tuple[Call, Location]]:
        while self.current:
            self._statement()
        for scope in self.scopes:
            if scope.parent:
                for name in scope.data:
                    if name in self.names or scope.parent.lookup(name) is not None:
                        raise Unsupported("ambiguous-binding")
            for name, start in scope.reads:
                # This also rejects any use of an imported binding as data.
                declared = scope.lookup(name)
                if declared is None or declared > start:
                    raise Unsupported("unknown-data-binding")
        return [self._resolve(site) for site in self.sites]


def nested_calls(data: bytes) -> list[tuple[Call, Location]]:
    """Return no observations at all unless every lexical scope is closed and supported."""
    if b"\0" in data:
        raise Unsupported("invalid-source")
    try:
        data.decode()
        return _Nested(data).collect()
    except Unsupported:
        raise
    except (ValueError, RecursionError) as exc:
        raise Unsupported("parse-uncertain") from exc
