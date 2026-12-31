"""Only code tokens yield edges. Uncertain literal boundaries end lexical coverage."""

import re
from bisect import bisect_right
from collections.abc import Generator, Iterator
from typing import NamedTuple

_LINE = re.compile(rb"\r\n?|[\n]|\xe2\x80[\xa8\xa9]")
_CONTROL = {b"if", b"while", b"for", b"with", b"switch", b"catch"}
_DECLARATIONS = {b"const", b"let", b"var"}
_CONTEXTUAL = frozenset({b"await", b"yield"})
_CLOSE = {b"(": b")", b"[": b"]", b"{": b"}"}
# ECMAScript Space_Separator characters, BOM and the two Unicode line
# terminators. Share the bytes with the word boundary to preserve UTF-8 offsets.
_NON_ASCII_SPACE = (
    rb"\xc2\xa0|\xe1\x9a\x80|\xe2\x80[\x80-\x8a\xa8\xa9\xaf]"
    rb"|\xe2\x81\x9f|\xe3\x80\x80|\xef\xbb\xbf"
)
_WORD = re.compile(rb"(?:[\w$]|(?!" + _NON_ASCII_SPACE + rb")[\x80-\xff])+")
_SPACE = re.compile(rb"(?:\s|" + _NON_ASCII_SPACE + rb")+")
_MULTI_PUNCTUATOR = re.compile(rb"\.\.\.|\+\+|--")
_RESTRICTED = {b"break", b"continue"}
_COMPLETE_STATEMENT = _RESTRICTED | {b"debugger"}
_PREFIX = set(
    b"( [ { , ; : = ! ? + - * / % & | ^ ~ < > ... return throw yield await case "
    b"delete void typeof in of instanceof else do default".split()
) | {b""}


class _Token(NamedTuple):
    raw: bytes
    start: int


def _literal(data: bytes, start: int) -> int:
    quote = data[start]
    i = start + 1
    in_class = False
    while i < len(data):
        c = data[i]
        if c == 92:
            continuation = _LINE.match(data, i + 1)
            if continuation and quote == 47:
                raise ValueError(start)
            i = continuation.end() if continuation else i + 2
            continue
        if c == quote and not in_class:
            return i + 1
        if c in (10, 13) or (quote == 47 and _LINE.match(data, i)):
            raise ValueError(start)
        elif quote == 47:
            if c == 91:
                in_class = True
            elif c == 93:
                in_class = False
        i += 1
    raise ValueError(start)


def _expression(
    data: bytes, start: int, tsx: bool, operands: frozenset[bytes],
) -> Generator[_Token, None, int]:
    """Expose code between balanced braces at its original byte offsets."""
    yield _Token(b"{", start)
    depth = 0
    for token in _tokens(data, start + 1, tsx=tsx, operands=operands):
        yield token
        if token.raw == b"{":
            depth += 1
        elif token.raw == b"}":
            if not depth:
                return token.start + 1
            depth -= 1
    raise ValueError(start)


def _template(
    data: bytes, start: int, tsx: bool, operands: frozenset[bytes],
) -> Generator[_Token, None, int]:
    i = start + 1
    while i < len(data):
        if data[i] == 92:
            i += 2
        elif data[i] == 96:
            return i + 1
        elif data.startswith(b"${", i):
            i = yield from _expression(data, i + 1, tsx, operands)
        else:
            i += 1
    raise ValueError(start)


def _jsx(data: bytes, start: int, operands: frozenset[bytes]) -> Generator[_Token, None, int]:
    """Keep JSX text and quoted attributes separate from embedded TypeScript."""
    i = start
    depth = 0
    while i < len(data):
        c = data[i : i + 1]
        if c == b"{":
            i = yield from _expression(data, i, tsx=True, operands=operands)
        elif c == b"<":
            closing = data.startswith(b"</", i)
            i, self_closing = yield from _jsx_tag(data, i, operands)
            if closing:
                depth -= 1
            elif not self_closing:
                depth += 1
            if depth == 0:
                return i
        else:
            i += 1
    raise ValueError(start)


def _jsx_tag(
    data: bytes, start: int, operands: frozenset[bytes],
) -> Generator[_Token, None, tuple[int, bool]]:
    """Only tag punctuation outside comments, values and type arguments closes a tag."""
    i = start + 1
    while (i := _skip_trivia(data, i)) < len(data):
        # A comment ending immediately before '>' also ends in a slash.
        if data.startswith(b"/>", i):
            return i + 2, True
        c = data[i : i + 1]
        if c == b">":
            return i + 1, False
        if c == b"=":
            i = _skip_trivia(data, i + 1)
            if data.startswith(b"<", i):
                i = yield from _jsx(data, i, operands)
        elif c == b"<":
            # Type arguments can themselves contain import types.
            yield _Token(c, i)
            i = yield from _signature_group(data, _tokens(data, i + 1), b">", i)
        elif c == b"{":
            i = yield from _expression(data, i, tsx=True, operands=operands)
        elif c in (b"'", b'"'):
            quote = data.find(c, i + 1)
            if quote < 0:
                raise ValueError(i)
            i = quote + 1
        else:
            i += 1
    raise ValueError(start)


class _Group(NamedTuple):
    """Save outer names while collecting a possible header or crossing its return type."""

    close: bytes
    outer: frozenset[bytes]
    pattern: bool = False
    control: bool = False
    parameters: frozenset[bytes] | None = None


class _Delimiters:
    """Distinguish script bindings of await and yield from prefix operators."""

    def __init__(self, operands: frozenset[bytes]) -> None:
        self.groups: list[_Group] = []
        self.operands = operands
        self.parameters: frozenset[bytes] | None = None
        self.return_type = False
        self.older = b""
        self.async_function = False
        self.generic_operators: frozenset[bytes] = frozenset()

    def observe(self, earlier: bytes, previous: bytes, raw: bytes) -> bool:
        """Return whether a control header just ended."""
        older, self.older = self.older, earlier
        if raw == b"function":
            self.async_function = previous == b"async"
        if raw == b"<":
            self.generic_operators = self._header_operators(older, earlier, previous)
        if previous in _CONTEXTUAL and self._binding_position(earlier, raw):
            self._bind(previous)
        if raw == b"(":
            self._open_paren(older, earlier, previous)
        elif raw in (b"{", b"["):
            self._open_group(previous, raw)
        elif self.groups and raw == self.groups[-1].close:
            return self._close_group()
        else:
            self._header_token(older, earlier, previous, raw)
            return False
        self.parameters = None
        self.return_type = False
        return False

    def _open_paren(self, older: bytes, earlier: bytes, previous: bytes) -> None:
        control = (
            (previous in _CONTROL and earlier not in (b".", b"#"))
            or (previous == b"await" and earlier == b"for")
        )
        parameters = self.operands
        if parameters:
            parameters -= self._header_operators(older, earlier, previous)
        self.groups.append(_Group(b")", self.operands, control=control, parameters=parameters))
        if earlier == b"=" and previous == b">" and self.parameters is not None:
            self.operands = self.parameters

    def _header_operators(self, older: bytes, earlier: bytes, previous: bytes) -> frozenset[bytes]:
        """A nested async or generator body can use an outer name as an operator."""
        if previous == b">":
            return self.generic_operators
        asynchronous = b"async" in (earlier, previous) or (
            b"function" in (older, earlier) and self.async_function
        )
        if b"*" in (earlier, previous):
            if asynchronous or older == b"async":
                return _CONTEXTUAL
            return frozenset({b"yield"})
        if asynchronous:
            return frozenset({b"await"})
        return frozenset()

    def _binding_position(self, before: bytes, after: bytes) -> bool:
        if before in _DECLARATIONS or (before == b"," and after == b"="):
            return True
        if not self.groups:
            return False
        group = self.groups[-1]
        if group.pattern:
            # In a pattern, {key: await} binds await, but {await: key} does not.
            return (
                before in (b"{", b"[", b",", b":", b"...")
                and after in (b"}", b"]", b",", b"=")
            )
        return (
            group.close == b")" and before in (b"(", b",", b"...")
            and after in (b")", b",", b":", b"?", b"=")
        )

    def _bind(self, name: bytes) -> None:
        if self.groups:
            group = self.groups[-1]
            if group.parameters is not None and (group.close == b")" or group.pattern):
                self.groups[-1] = group._replace(parameters=group.parameters | {name})
                # A bare yield can also be an expression in an argument list.
                # Await requires an operand, so a bare await is already a name.
                if name == b"yield":
                    return
        self.operands |= {name}

    def _starts_pattern(self, previous: bytes) -> bool:
        if previous in _DECLARATIONS:
            return True
        if not self.groups:
            return previous == b","
        parent = self.groups[-1]
        if previous == b",":
            return parent.pattern or parent.close != b"]"
        if parent.close == b")":
            return previous in (b"(", b"...")
        return parent.pattern and previous in (b"[", b":", b"...")

    def _open_group(self, previous: bytes, raw: bytes) -> None:
        # In `): { ... }` this brace can open a type literal or a conditional's
        # alternate. In neither case does it begin the function body.
        if self.return_type and (previous == b":" or raw == b"["):
            self.groups.append(_Group(_CLOSE[raw], self.operands, parameters=self.parameters))
            return
        pattern = self._starts_pattern(previous)
        names = self.groups[-1].parameters if pattern and self.groups else None
        self.groups.append(_Group(_CLOSE[raw], self.operands, pattern=pattern, parameters=names))
        if self.parameters is not None and (raw == b"{" or previous == b">"):
            self.operands = self.parameters

    def _close_group(self) -> bool:
        group = self.groups.pop()
        if group.pattern:
            # A nested pattern contributes its bindings to the enclosing header.
            if group.parameters is not None:
                self.groups[-1] = self.groups[-1]._replace(parameters=group.parameters)
            self.parameters = None
        else:
            self.operands = group.outer
            self.parameters = group.parameters
        self.return_type = group.close != b")" and self.parameters is not None
        return group.control

    def _header_token(self, older: bytes, earlier: bytes, previous: bytes, raw: bytes) -> None:
        # An arrow ends the return type and may have a single unparenthesized parameter.
        if (previous, raw) == (b"=", b">"):
            self.return_type = False
            if self.parameters is None:
                self.parameters = self.operands - {b"await"} if older == b"async" else self.operands
                if earlier in _CONTEXTUAL:
                    self.parameters |= {earlier}
        elif (previous, raw) == (b")", b":"):
            self.return_type = True
        elif raw == b";" or (not self.return_type and raw not in (b"=", b">")):
            self.parameters = None
            self.return_type = False

    def expression_start(self, earlier: bytes, previous: bytes, statement_end: bool) -> bool:
        # A bound name can be the left operand of division or comparison.
        # Immediately after spread, "of" cannot separate a for-of header either.
        if previous in self.operands or (earlier == b"..." and previous == b"of"):
            return False
        return previous in _PREFIX or statement_end


def _starts_jsx(data: bytes, start: int, *, in_signature: bool) -> bool:
    """Distinguish TSX type parameters from elements at any expression start."""
    name = _WORD.match(data, _skip_trivia(data, start + 1))
    if not name:
        return True
    marker = _skip_trivia(data, name.end())
    # Neither a comma nor a default can follow a JSX tag name.
    if data.startswith((b",", b"="), marker):
        return False
    second = _WORD.match(data, marker)
    if not second or (name[0] != b"const" and second[0] != b"extends"):
        return True
    if name[0] == b"const" and data.startswith(b",", _skip_trivia(data, second.end())):
        return False
    # "const" can be a tag and "extends" a boolean attribute. Even a
    # parenthesized child is text unless the signature ends in an arrow.
    try:
        return not _generic_arrow(data, marker, jsx_defaults=not in_signature)
    except ValueError:
        # JSX text and quoted attributes need not be valid TypeScript tokens.
        return True


def _generic_arrow(data: bytes, start: int, *, jsx_defaults: bool) -> bool:
    """Look for a complete signature before treating an ambiguous tag as code."""
    tokens = _tokens(data, start)
    _skip_signature_group(data, tokens, b">", start)
    params = next(tokens, None)
    if not params or params.raw != b"(":
        return False
    # Parameters can contain JSX defaults. Check nested signatures as plain
    # TypeScript so their lookahead cannot recursively re-scan the same suffix.
    tokens = _tokens(data, params.start + 1, tsx=jsx_defaults, in_signature=True)
    _skip_signature_group(data, tokens, b")", params.start)
    after = next(tokens, None)
    if not after:
        return False
    if after.raw == b":":
        return _arrow_after_return_type(data, tokens)
    return data.startswith(b"=>", after.start)


def _arrow_after_return_type(data: bytes, tokens: Iterator[_Token]) -> bool:
    """A return type can contain grouped types with their own arrows."""
    for raw, pos in tokens:
        if data.startswith(b"=>", pos):
            return True
        if raw in (b";", b")", b"]", b"}") or data.startswith(b"</", pos):
            return False
        if raw in _CLOSE:
            _skip_signature_group(data, tokens, _CLOSE[raw], pos)
    return False


def _skip_signature_group(
    data: bytes, tokens: Iterator[_Token], closing: bytes, start: int,
) -> None:
    """Lookahead only advances the iterator. The main scan emits the tokens once."""
    for _ in _signature_group(data, tokens, closing, start):
        pass


def _signature_group(
    data: bytes, tokens: Iterator[_Token], closing: bytes, start: int,
) -> Generator[_Token, None, int]:
    """Only type arguments nest angles. Parameter defaults may contain JSX or comparisons."""
    stack = [closing]
    for token in tokens:
        raw, pos = token
        if data.startswith(b"</", pos):
            raise ValueError(start)
        if raw in _CLOSE:
            stack.append(_CLOSE[raw])
        elif raw == b"<" and stack[-1] == b">":
            stack.append(b">")
        elif raw == stack[-1] and not data.startswith(b"=>", pos - 1):
            stack.pop()
        elif raw in (b")", b"]", b"}"):
            raise ValueError(start)
        yield token
        if not stack:
            return pos + 1
    raise ValueError(start)


def _skip_trivia(data: bytes, i: int) -> int:
    """Use the same comment and whitespace boundaries for lookahead and scanning."""
    while i < len(data):
        if space := _SPACE.match(data, i):
            i = space.end()
        elif data.startswith(b"//", i) or (i == 0 and data.startswith(b"#!")):
            end = _LINE.search(data, i)
            i = end.end() if end else len(data)
        elif data.startswith(b"/*", i):
            end_comment = data.find(b"*/", i + 2)
            if end_comment < 0:
                raise ValueError(i)
            i = end_comment + 2
        else:
            break
    return i


def _tokens(
    data: bytes, i: int = 0, *, tsx: bool = False, in_signature: bool = False,
    operands: frozenset[bytes] = frozenset(),
) -> Iterator[_Token]:
    previous = earlier = b""
    delimiters = _Delimiters(operands)
    control_end = statement_label = uncertain_label = False
    while i < len(data):
        before = i
        i = _skip_trivia(data, i)
        if i == len(data):
            break
        line_break = _LINE.search(data, before, i) is not None
        start = i
        c = data[i : i + 1]
        # A member's IdentifierName is an operand even when it looks like a
        # keyword. A restricted statement's label belongs to that statement
        # only when no line terminator separates it from the keyword.
        member_name = earlier in (b".", b"#")
        statement_end = line_break and (statement_label or previous in _COMPLETE_STATEMENT)
        expression_start = control_end or not member_name and delimiters.expression_start(
            earlier, previous, statement_end
        )
        label_position = not line_break and not member_name and previous in _RESTRICTED
        if line_break and uncertain_label and (c == b"/" or (tsx and c == b"<")):
            raise ValueError(start)
        statement_label = uncertain_label = False
        control_end = False
        if tsx and c == b"<" and expression_start and _starts_jsx(
            data, i, in_signature=in_signature
        ):
            yield _Token(b"<", i)
            i = yield from _jsx(data, i, delimiters.operands)
            earlier, previous = previous, b"jsx-element"
            yield _Token(previous, i - 1)
            continue
        if c == b"\x60":
            yield _Token(c, i)
            i = yield from _template(data, i, tsx, delimiters.operands)
            earlier, previous = previous, c
            yield _Token(c, i - 1)
            continue
        if c in (b"'", b'"'):
            i = _literal(data, i)
        elif c == b"/" and expression_start and not data.startswith(b"</", i - 1):
            i = _literal(data, i)
        elif c == b"/" and previous in (b"}", b"++", b"--"):
            raise ValueError(i)
        elif c == b"\\":
            raise ValueError(i)
        elif word := _WORD.match(data, i):
            i = word.end()
            if label_position:
                identifier = word[0].decode().replace("$", "_")
                # Python's XID is only a sufficient check here, not the
                # ECMAScript ID grammar. An uncertified label may still end
                # the statement, changing the next slash from division to regex.
                statement_label = (
                    not identifier.startswith(("\u200c", "\u200d"))
                    and identifier.replace("\u200c", "_").replace("\u200d", "_").isidentifier()
                )
                uncertain_label = not statement_label
        elif punctuator := _MULTI_PUNCTUATOR.match(data, i):
            i = punctuator.end()
        else:
            i += 1
        raw = data[start:i]
        control_end = delimiters.observe(earlier, previous, raw)
        earlier, previous = previous, raw
        yield _Token(previous, start)


def code_tokens(data: bytes, *, tsx: bool) -> Iterator[tuple[bytes, int]]:
    """Expose the same raw tokens and byte offsets, propagating uncertain boundaries."""
    return _tokens(data, tsx=tsx)


def _string(raw: bytes) -> bool:
    return raw.startswith((b"'", b'"'))


def _specifier(token: _Token) -> str:
    raw = token.raw[1:-1].decode()
    escapes = dict(n="\n", t="\t", r="\r", b="\b", f="\f", v="\v")

    def replace(match: re.Match[str]) -> str:
        value = match[1]
        if value.startswith(("x", "u")):
            try:
                return chr(int(value[1:].strip("{}"), 16))
            except (ValueError, OverflowError) as exc:
                raise ValueError(token.start) from exc
        if value.isdigit():
            raise ValueError(token.start)
        if value in ("\n", "\r", "\r\n", "\u2028", "\u2029"):
            return ""
        return escapes.get(value, value)

    decoded = re.sub(
        r"\\(u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|\r\n|.)",
        replace, raw, flags=re.S,
    )
    # Escapes in ECMAScript strings may encode two UTF-16 code units. Turn only
    # a valid pair into a scalar; an unpaired unit cannot name a UTF-8 target.
    if re.search(r"[\ud800-\udfff]", decoded):
        try:
            return decoded.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
        except UnicodeError as exc:
            raise ValueError(token.start) from exc
    return decoded


def _declaration(tokens: list[_Token], i: int) -> _Token | None:
    """Stop at the end of the import/export clause, including optional type modifiers."""
    importing = tokens[i].raw == b"import"
    i += 1
    if importing and _string(tokens[i].raw):
        return tokens[i]
    # In `import type from` and `import type, …`, type is the default binding.
    if tokens[i].raw == b"type" and tokens[i + 1].raw not in (b"from", b","):
        i += 1
    combined = False
    if importing and _WORD.fullmatch(tokens[i].raw):
        i += 1
        if tokens[i].raw == b",":
            combined = True
            i += 1
    end = _bindings_end(tokens, i, required=combined)
    if end is not None and tokens[end].raw == b"from" and _string(tokens[end + 1].raw):
        return tokens[end + 1]
    return None


def _bindings_end(tokens: list[_Token], i: int, *, required: bool) -> int | None:
    """A default binding's comma requires a complete named or namespace clause."""
    if tokens[i].raw == b"{":
        i += 1
        while tokens[i].raw not in (b"}", b"", b";", b"{"):
            i += 1
        if required and tokens[i].raw != b"}":
            return None
        return i + 1
    if tokens[i].raw == b"*":
        i += 1
        if required and (tokens[i].raw != b"as" or not _WORD.fullmatch(tokens[i + 1].raw)):
            return None
        if tokens[i].raw == b"as":
            return i + 2
    elif required:
        return None
    return i


def _balanced_groups(tokens: list[_Token]) -> dict[int, int]:
    ends: dict[int, int] = {}
    stack: list[tuple[int, bytes]] = []
    for i, token in enumerate(tokens):
        if token.raw in _CLOSE:
            stack.append((i, _CLOSE[token.raw]))
        elif token.raw in (b")", b"]", b"}"):
            if stack and stack[-1][1] == token.raw:
                start, _ = stack.pop()
                ends[start] = i
            else:
                stack.clear()
    return ends


def _import_options(tokens: list[_Token], ends: dict[int, int], start: int) -> bool:
    """Accept one lexically bounded second argument, with an optional trailing comma."""
    close = ends.get(start - 3, start)  # import ( first , start… )
    if close <= start:
        return False
    i = start
    while i < close:
        raw = tokens[i].raw
        if raw in (b"", b";"):
            return False
        if raw == b",":
            return start < i == close - 1
        i = ends.get(i, i) + 1
    return True


def _non_loader_name(data: bytes, tokens: list[_Token], i: int) -> bool:
    """Recognize only the private name or a proven restricted label reference."""
    if i == 0:
        return False
    previous, current = tokens[i - 1:i + 1]
    if previous.raw == b"#" and previous.start + 1 == current.start:
        return True
    if previous.raw not in _RESTRICTED or (i >= 2 and tokens[i - 2].raw in (b".", b"#")):
        return False
    following = tokens[i + 1]
    return (
        not _LINE.search(data, previous.start + len(previous.raw), current.start)
        and (
            following.raw in (b";", b"}", b"")
            or _LINE.search(data, current.start + len(current.raw), following.start) is not None
        )
    )


def _calls(data: bytes, tokens: list[_Token]) -> Iterator[tuple[str, _Token]]:
    ends = None
    for i, t in enumerate(tokens):
        if (t.raw not in (b"require", b"import", b"export")
                or tokens[i - 1].raw == b"." or _non_loader_name(data, tokens, i)):
            continue
        if tokens[i + 1].raw == b"(" and t.raw != b"export":
            arg = tokens[i + 2]
            end = i + 3
            options = tokens[end].raw == b"," and t.raw == b"import"
            if tokens[end].raw == b",":
                end += 1
            if options and ends is None:
                ends = _balanced_groups(tokens)
            if not arg.raw or (_string(arg.raw) and not tokens[end].raw):
                yield "unparseable", t
            elif not _string(arg.raw) or (
                tokens[end].raw != b")"
                and not (options and ends is not None and _import_options(tokens, ends, end))
            ):
                yield "dynamic-specifier", arg if arg.raw else t
            elif t.raw == b"import":
                yield "dynamic-import", arg
            elif tokens[i - 1].raw == b"=" and (
                tokens[i - 3].raw == b"import"
                or (tokens[i - 4].raw == b"import" and tokens[i - 3].raw == b"type")
            ):
                yield "import", arg
            else:
                yield "require", arg
        elif t.raw != b"require" and (spec := _declaration(tokens, i)):
            yield "import" if t.raw == b"import" else "export-from", spec


def edges(data: bytes, *, tsx: bool) -> Iterator[tuple[str, str | None, dict[str, int]]]:
    lines = [0, *(m.end() for m in _LINE.finditer(data))]

    def span(t: _Token) -> dict[str, int]:
        line = bisect_right(lines, t.start)
        return dict(
            start_byte=t.start,
            end_byte=t.start + len(t.raw),
            line=line,
            column=t.start - lines[line - 1] + 1,
        )

    tokens: list[_Token] = []
    failure = None
    try:
        tokens.extend(_tokens(data, tsx=tsx))
    except ValueError as exc:
        failure = exc.args[0]
    except RecursionError:
        failure = tokens[-1].start if tokens else 0
    tokens.extend([_Token(b"", len(data))] * 6)
    for kind, t in _calls(data, tokens):
        try:
            if kind == "unparseable" and failure is not None:
                continue
            spec = None if kind in ("dynamic-specifier", "unparseable") else _specifier(t)
            yield kind, spec, span(t)
        except ValueError:
            yield "unparseable", None, span(t)
    if failure is not None:
        yield "unparseable", None, span(_Token(data[failure : failure + 1], failure))


def literal_edges_complete(data: bytes, *, tsx: bool, specifiers: dict[int, str]) -> bool:
    """Narrower than edge discovery. Require a receipt for every admitted module form.

    In particular a bare require alias or import.meta can yield *no* ordinary edge.
    Uncertain lexical boundaries, directives and computed loading cannot certify absence.
    """
    if not data.isascii() or b"\0" in data or b"///" in data:
        return False
    try:
        tokens = list(_tokens(data, tsx=tsx))
    except (ValueError, RecursionError):
        return False
    tokens.extend([_Token(b"", len(data))] * 6)
    seen: dict[int, str] = {}
    for i, token in enumerate(tokens):
        raw = token.raw
        if raw in (
            b"eval", b"Function", b"module", b"createRequire", b"importScripts",
            b"Reflect", b"constructor", b"getBuiltinModule", b"Worker", b"URL",
            b"jsx-element", b"\x60",
        ) or raw.startswith(b"/"):
            return False
        # A computed member can hide the loader name entirely.
        if raw == b"[" and tokens[i - 1].raw not in _PREFIX:
            return False
        if raw == b"from" and _string(tokens[i + 1].raw):
            if tokens[i + 1].start not in specifiers:
                return False
        if raw not in (b"require", b"import", b"export"):
            continue
        if _non_loader_name(data, tokens, i):
            continue
        if tokens[i - 1].raw == b".":
            return False
        if raw == b"require":
            if tokens[i + 1].raw != b"(" or not _string(tokens[i + 2].raw):
                return False
            spec = tokens[i + 2]
        else:
            declared = _declaration(tokens, i)
            if declared is None:
                if raw == b"export":
                    if tokens[i + 1].raw == b"*":
                        return False
                    continue
                # import [type] X = require("...") is anchored at the require call.
                j = i + 1 + (tokens[i + 1].raw == b"type")
                if tokens[j + 1].raw != b"=" or tokens[j + 2].raw != b"require":
                    return False
                continue
            spec = declared
        seen[spec.start] = spec.raw[1:-1].decode("ascii")
    return seen == specifiers
