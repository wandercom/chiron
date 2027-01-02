"""Locate a small set of JS/TS blocks lexically. Compare their actual source bytes."""

import re

from factory_core.advisory import Body, Source
from factory_core.arch_lexer import code_tokens
from factory_core.manifest import digest_bytes, digest_obj

_NAME = re.compile(rb"[a-zA-Z_$][\w$]*")
_OPEN = {b"(": b")", b"{": b"}", b"[": b"]"}


def _pairs(raw: list[bytes]) -> dict[int, int]:
    pairs = {}
    stack: list[int] = []
    for i, token in enumerate(raw):
        if token == b"jsx-element" or (token == b"/" and i and raw[i - 1] == b")"):
            raise ValueError("uncertain literal boundary")
        if token in _OPEN:
            stack.append(i)
        elif token in _OPEN.values():
            if not stack or _OPEN[raw[stack[-1]]] != token:
                raise ValueError("unbalanced delimiters")
            pairs[stack.pop()] = i
    if stack:
        raise ValueError("unbalanced delimiters")
    return pairs


def _is_literal_token(token: bytes) -> bool:
    return (
        token.startswith((b"'", b'"'))
        or token.isdigit()
        or token in (b"true", b"false", b"null")
    )


def _identical_decimals(body: list[bytes], positions: list[int]) -> bool:
    """Require identical digit tokens and contiguous source bytes on both sides."""
    left = body[2:5]
    right = body[9:12]
    whole, _, fraction = left
    # The lexer drops comments and whitespace, so matching tokens alone can hide gaps.
    return (
        left == right
        and whole.isdigit()
        and fraction.isdigit()
        and positions[4] - positions[2] == len(whole) + 1 == positions[11] - positions[9]
    )


def _signal(body: list[bytes], positions: list[int]) -> str | None:
    if body and body[-1] == b";":
        body = body[:-1]
    if not body:
        return "empty-test"
    match body:
        case [b"expect", b"(", left, b")", b".", b"toBe" | b"toEqual", b"(", right, b")"]:
            if left == right and _is_literal_token(left):
                return "only-identical-literals"
        case [
            b"expect", b"(", _, b".", _, b")", b".",
            b"toBe" | b"toEqual", b"(", _, b".", _, b")",
        ]:
            if _identical_decimals(body, positions):
                return "only-identical-literals"
    return None


def _block(
    raw: list[bytes], positions: list[int], pairs: dict[int, int], params: int, arrow: bool
) -> int | None:
    """Accept only a direct block after parameters and an optional simple return type."""
    if raw[params] == b"(":
        i = pairs[params] + 1
    elif arrow and _NAME.fullmatch(raw[params]):
        i = params + 1
    else:
        return None
    if raw[i] == b":" and _NAME.fullmatch(raw[i + 1]):
        i += 2
    if arrow:
        if raw[i : i + 2] != [b"=", b">"] or positions[i + 1] != positions[i] + 1:
            return None
        i += 2
    return i if raw[i] == b"{" else None


def inspect_javascript(source: Source) -> list[Body]:
    """Visit top-level declarations and direct test/it callbacks, including describe suites."""
    data = source.data
    tokens = list(code_tokens(data, tsx=source.path.endswith((".tsx", ".jsx", ".js"))))
    raw = [t for t, _ in tokens]
    positions = [p for _, p in tokens]
    pairs = _pairs(raw)
    # Sentinels make finite lookahead stop on a missing token, even at EOF.
    raw.extend([b""] * 8)
    bodies = []
    scopes = [(0, len(tokens))]
    while scopes:
        first, last = scopes.pop()
        i = first
        while i < last:
            start = i
            i = pairs.get(i, i) + 1  # never walk another expression's callback or object
            word = raw[start]
            call = word in (b"test", b"it", b"describe")
            if call:
                if (
                    raw[start - 1] in (b".", b"new")
                    or raw[start + 1] != b"("
                    or not raw[start + 2].startswith((b"'", b'"'))
                    or raw[start + 3] != b","
                ):
                    continue
                name = raw[start + 2]
                params = start + 4
                arrow = True
            elif first == 0 and word == b"function" and _NAME.fullmatch(raw[start + 1]):
                name = raw[start + 1]
                params = start + 2
                arrow = False
            elif (
                first == 0
                and word == b"const"
                and _NAME.fullmatch(raw[start + 1])
                and raw[start + 2] == b"="
            ):
                name = raw[start + 1]
                params = start + 3
                arrow = True
            else:
                continue
            modifier = params if arrow else start - 1
            asynchronous = raw[modifier] == b"async" and raw[modifier + 1] not in (b"", b"=")
            if asynchronous:
                gap = data[positions[modifier] + 5 : positions[modifier + 1]]
                if re.search(rb"[\r\n]|\xe2\x80[\xa8\xa9]", gap):
                    continue
                if arrow:
                    params += 1
                else:
                    start = modifier
            block = _block(raw, positions, pairs, params, arrow)
            if block is None:
                continue
            end = pairs[block]
            close = end
            if call:
                close = pairs[start + 1]
                if raw[end + 1 : close] not in ([], [b","]):
                    continue
                if word == b"describe":
                    scopes.append((block + 1, end))
                    continue
            if not call and end == block + 1:
                continue
            # Token views discard comments and template text. Never hash that lossy view.
            syntax = "js-arrow" if arrow else "js-function"
            begin, finish = positions[params], positions[end] + 1
            fingerprint = digest_obj([syntax, asynchronous, digest_bytes(data[begin:finish])])
            evidence = source.evidence(positions[start], positions[close] + 1)
            bodies.append(
                Body(
                    name.decode(),
                    syntax,
                    fingerprint,
                    evidence,
                    call,
                    _signal(raw[block + 1 : end], positions[block + 1 : end]) if call else None,
                )
            )
    return sorted(bodies, key=lambda b: b.evidence["span"]["start_byte"])
