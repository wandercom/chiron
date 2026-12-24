"""Check module validity without execution and prove the intended return is the only AST edit."""

import ast
import re
import warnings
from codecs import BOM_UTF8
from typing import Any

from factory_core.advisory import Body, Source
from factory_core.manifest import digest_bytes, digest_obj

_BRANCH = re.compile(
    rb"(?P<i> +)if (?P<expr>[^#\\\n\r\t\f]+):\n"
    rb"(?P=i)(?P<step> +)return (?P<yes>True|False)\n"
    rb"(?P=i)else:\n(?P=i)(?P=step)return (?P<no>True|False)\n"
)
_UNSAFE = (ast.Await, ast.Yield, ast.YieldFrom, ast.NamedExpr, ast.BoolOp, ast.IfExp)


class PythonCompileError(ValueError):
    """The source parsed but failed the module compiler's additional checks."""


def _module(data: bytes) -> ast.Module:
    # Parsing alone accepts invalid scopes, such as a top-level break. Compile the
    # exact bytes under ordinary module rules and discard the code object.
    with warnings.catch_warnings(action="ignore", category=SyntaxWarning):
        module = ast.parse(data.decode("utf-8-sig"))
        try:
            compile(data, "<advisory>", "exec", dont_inherit=True, optimize=0)
        except (SyntaxError, ValueError) as exc:
            raise PythonCompileError("invalid Python module") from exc
    return module


def _signal(body: list[ast.stmt]) -> str | None:
    match body:
        case [] | [ast.Pass()]:
            return "empty-test"
        case [ast.Assert(test=ast.Constant(value=True))]:
            return "only-assert-true"
        case [
            ast.Assert(
                test=ast.Compare(
                    left=ast.Constant() as left,
                    ops=[ast.Eq()],
                    comparators=[ast.Constant() as right],
                )
            )
        ]:
            if ast.dump(left) == ast.dump(right):
                return "only-identical-literals"
    return None


def _hunk(source: Source, offset: int, line: bytes) -> bytes:
    """Anchor one edit at the proved lines, even in files full of repeated text."""
    lines = source.data.splitlines(keepends=True)
    first, last = max(0, offset - 3), min(len(lines), offset + 4 + 3)
    count = last - first
    header = (
        f"--- a/{source.path}\n+++ b/{source.path}\n"
        f"@@ -{first + 1},{count} +{first + 1},{count - 3} @@\n"
    ).encode()
    return b"".join(
        [
            header,
            *(b" " + s for s in lines[first:offset]),
            *(b"-" + s for s in lines[offset : offset + 4]),
            b"+" + line,
            *(b" " + s for s in lines[offset + 4 : last]),
        ]
    )


def _suggest(
    source: Source, module: ast.Module, fn: ast.FunctionDef | ast.AsyncFunctionDef, node: ast.If
) -> tuple[dict[str, Any], bytes] | None:
    data = source.data
    if (
        not data.endswith(b"\n")
        or b"\r" in data
        or b"\t" in data
        or node.end_lineno != node.lineno + 3
    ):
        return None
    start, end = source.lines[node.lineno - 1], source.lines[node.lineno + 3]
    match = _BRANCH.fullmatch(data[start:end])
    if not match or match["yes"] == match["no"]:
        return None

    # Moving a short-circuit expression into a value context can change truth tests.
    for part in ast.walk(node.test):
        if isinstance(part, _UNSAFE) or (isinstance(part, ast.Compare) and len(part.ops) != 1):
            return None
    # Never call a possibly shadowed bool(), or return an arbitrary truthy object.
    guaranteed = (
        isinstance(node.test, ast.Compare)
        and isinstance(node.test.ops[0], (ast.Is, ast.IsNot, ast.In, ast.NotIn))
    ) or (isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not))
    negations = (0 if guaranteed else 2) if match["yes"] == b"True" else 1
    line = match["i"] + b"return " + b"not " * negations + b"(" + match["expr"] + b")\n"
    result = data[:start] + line + data[end:]
    try:
        rewritten = _module(result)
    except (SyntaxError, ValueError):
        # A rejected edit says nothing about other guards in the valid source.
        return None
    expected = node.test
    for _ in range(negations):
        expected = ast.UnaryOp(op=ast.Not(), operand=expected)
    fn.body[-1] = ast.Return(value=expected)
    try:
        if ast.dump(module) != ast.dump(rewritten):
            return None
    finally:
        fn.body[-1] = node

    proposal = dict(
        kind="simplify-boolean-return",
        disposition="review-only",
        **source.evidence(start, end),
        source_sha256=digest_bytes(data),
        result_sha256=digest_bytes(result),
        patch=_hunk(source, node.lineno - 1, line).decode(),
        proof="Same condition, one truth decision, same boolean result.",
    )
    return proposal, line


def inspect_python(
    source: Source, previous: set[str] | None, budget: int,
    *, replacements: dict[tuple[str, int], bytes] | None = None,
) -> tuple[list[Body], set[str], list[dict[str, Any]]]:
    """Use the prior branch itself as baseline, independent of edits elsewhere in a function."""
    module = _module(source.data)
    bom_bytes = len(BOM_UTF8) if source.data.startswith(BOM_UTF8) else 0
    bodies = []
    branches = set()
    suggestions: list[dict[str, Any]] = []
    for fn in module.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if fn.decorator_list or fn.end_lineno is None or fn.end_col_offset is None:
            continue
        body = fn.body[1:] if ast.get_docstring(fn, clean=False) is not None else fn.body
        test = fn.name.startswith("test_")
        if test or len(body) >= 3:
            signature = [
                type(fn).__name__,
                ast.dump(fn.args),
                [ast.dump(p) for p in fn.type_params],
                ast.dump(fn.returns) if fn.returns else None,
                [ast.dump(s) for s in fn.body],
            ]
            start = source.lines[fn.lineno - 1] + fn.col_offset
            end = source.lines[fn.end_lineno - 1] + fn.end_col_offset
            # The AST omits the BOM; witnesses address the original UTF-8 bytes.
            if fn.lineno == 1:
                start += bom_bytes
            if fn.end_lineno == 1:
                end += bom_bytes
            bodies.append(
                Body(
                    fn.name,
                    "python-ast",
                    digest_obj(signature),
                    source.evidence(start, end),
                    test,
                    _signal(body) if test else None,
                )
            )

        if test:
            continue
        for stmt in body:
            if not isinstance(stmt, ast.If):
                continue
            key = digest_obj([fn.name, ast.dump(stmt)])
            branches.add(key)
            if (
                previous is not None
                and key not in previous
                and stmt is fn.body[-1]
                and len(suggestions) < budget
            ):
                if edit := _suggest(source, module, fn, stmt):
                    proposal, line = edit
                    suggestions.append(proposal)
                    # Keep the proved bytes out of the public advisory format and digest.
                    if replacements is not None:
                        replacements[source.path, proposal["span"]["start_byte"]] = line
    return bodies, branches, suggestions
