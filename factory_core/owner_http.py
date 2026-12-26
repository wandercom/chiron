"""Prove declared receiver syntax over the entire TypeScript module, including later bindings.

The only accepted roots are a single unaliased value import or a single lexical const
initialized by the specified imported factory. A second declaration anywhere is a gap,
even if resolving which references it shadows would be possible with a broader grammar.
"""

from collections import Counter, defaultdict
from collections.abc import Iterator
from functools import cache
from typing import Any, NamedTuple

from factory_core.advisory import Source
from factory_core.http_literals import body_proof, factory_options, string
from factory_core.manifest import digest_bytes, digest_obj
from factory_core.mutation_calls import Unsupported, valid_name
from factory_core.typescript_ast import Node, punctuation

type Row = dict[str, Any]
_FUNCTIONS = {"FunctionDeclaration", "FunctionExpression", "ArrowFunctionExpression"}
_CONTAINERS = _FUNCTIONS | {"ClassDeclaration", "ClassExpression", "StaticBlock"}
_UNSUPPORTED = {
    "WithStatement", "TSModuleDeclaration", "TSImportEqualsDeclaration", "TSExportAssignment",
    "Decorator", "Invalid",
}


# Deno strips parentheses. Check only punctuation between AST children, never search
# source text for a callee, route or field. Comments are trivia, not authorization.
def _arguments(call: Node, data: bytes) -> list[Node]:
    args = call.all("arguments")
    for i, arg in enumerate(args):
        if arg.type == "SpreadElement":
            raise Unsupported("unknown-overload")
        if i:
            prev = args[i - 1]
        else:
            prev = call.one("typeArguments") if call.all("typeArguments") else call.one("callee")
        if punctuation(data, prev.span[1], arg.span[0]) != ("," if i else "("):
            raise Unsupported("indirect-argument")
    if args and punctuation(data, args[-1].span[1], call.span[1]) not in (")", ",)"):
        raise Unsupported("indirect-argument")
    return args


def _inert_name(node: Node) -> bool:
    parent = node.parent
    if not parent or "computed" in parent.flags:
        return False
    if node.role == "property" and parent.type == "MemberExpression":
        return True
    return node.role == "key" and parent.type in (
        "Property", "MethodDefinition", "PropertyDefinition"
    )


def _declaration(node: Node) -> Node | None:
    """Find value binders, including patterns, rest parameters and defaults, in a first pass."""
    while (parent := node.parent) is not None:
        if (
            node.role in ("id", "params", "param", "parameter")
            or (node.role == "local" and parent.type.startswith("Import"))
        ):
            return parent
        if (
            parent.type in ("RestElement", "ObjectPattern", "ArrayPattern")
            or (parent.type == "AssignmentPattern" and node.role == "left")
            or (parent.type == "Property" and node.role == "value")
        ):
            node = parent
        else:
            break
    return None


def _check_variables(declarations: list[Node]) -> None:
    """Reject a lexical redeclaration even where lint delivers a tree without a diagnostic.

    Let/const bind the nearest lexical block. A var crosses blocks up to a function,
    class static block or module, regardless of where it appears in statement order.
    """
    if len(declarations) < 2:
        return
    scopes: dict[Node, bool] = {}
    for binder in declarations:
        if binder.type != "VariableDeclarator" or not binder.parent:
            continue
        hoisted = binder.parent.kind == "var"
        for scope in binder.ancestors():
            if scope.type in _FUNCTIONS:
                scope = scope.one("body")
                break
            if scope.type in ("Program", "StaticBlock"):
                break
            if not hoisted and scope.type in (
                "BlockStatement", "ForStatement", "ForInStatement", "ForOfStatement",
                "SwitchStatement",
            ):
                break
        else:
            raise Unsupported("unsupported-scope")
        if scope in scopes and not (hoisted and scopes[scope]):
            raise Unsupported("ambiguous-binding")
        scopes[scope] = hoisted


def _label(node: Node, data: bytes) -> tuple[str, Node] | None:
    """Use a named declaration, including a const arrow, or a unique callback slot."""
    parent = node.parent
    if not parent:
        return None
    if parent.type == "VariableDeclarator" and node.role == "init":
        return "variable", parent.one("id")
    if parent.type in ("MethodDefinition", "Property", "PropertyDefinition"):
        if node.role == "value" and "computed" not in parent.flags:
            return "static" if "static" in parent.flags else "property", parent.one("key")
    if node.all("id"):
        return node.type, node.one("id")
    if parent.type == "CallExpression" and node.role == "arguments":
        callee = parent.one("callee")
        names = []
        while callee.type == "MemberExpression" and not callee.flags:
            part = callee.one("property")
            if part.type != "Identifier":
                return None
            names.append(part.raw(data).decode())
            callee = callee.one("object")
        if callee.type == "Identifier":
            slot = parent.all("arguments").index(node)
            return digest_obj(["callback", names, slot]), callee
    return None


def _comparison_gap(data: bytes, start: int, end: int) -> str:
    # The sentinel must survive trivia removal: a line comment may not
    # continue across the next parser-reported token boundary.
    raw = data[start:end] + b"\0"
    rest = punctuation(raw, 0, len(raw))
    if not rest.endswith("\0"):
        raise Unsupported("comparison-uncertain")
    return rest[:-1]


def _template_gaps(
    data: bytes, children: list[Node], intervals: list[tuple[int, int]], gaps: list[str]
) -> None:
    if (
        [c.role for c in children] != ["quasis", "expressions"] * (len(children) // 2) + ["quasis"]
        or any(
            c.type != "TemplateElement" or c.children or c.kind or c.flags for c in children[::2]
        )
        or any(data[a:b] != b"`" for a, b in (intervals[0], intervals[-1]))
    ):
        raise Unsupported("comparison-uncertain")
    for index in range(1, len(children), 2):
        # TemplateElement ranges exclude both delimiter bytes. Preserve any
        # AST-elided balanced parentheses as comparison syntax, not trivia.
        left, right = (data[a:b] for a, b in intervals[index:index + 2])
        opening, closing = gaps[index:index + 2]
        parens = opening.removeprefix("${")
        if (
            not left.startswith(b"${") or not right.endswith(b"}") or not opening.startswith("${")
            or parens != "(" * len(parens) or closing != ")" * len(parens) + "}"
        ):
            raise Unsupported("comparison-uncertain")


def _shorthand(node: Node, data: bytes) -> list[Node]:
    if (
        node.role != "properties" or node.kind != "init" or len(node.children) != 2
        or not node.parent or node.parent.type != "ObjectExpression"
        or node.flags != {"shorthand"}
    ):
        raise Unsupported("comparison-uncertain")
    key, value = node.one("key"), node.one("value")
    if (
        any(
            leaf.type != "Identifier" or leaf.children or leaf.flags or leaf.kind
            or leaf.span != node.span for leaf in (key, value)
        )
        # The positively typed shorthand value is an IdentifierReference,
        # not a declaration. Strict module syntax already validated it.
        or not (valid_name(key.raw(data).decode(), binding=True)
                or key.raw(data) in (b"arguments", b"eval"))
    ):
        raise Unsupported("comparison-uncertain")
    return [key, value]


def _comparison_tree(node: Node, data: bytes) -> str:
    """Normalize only trivia outside positively projected literal and JSX text."""
    kind = [node.type, node.role, node.kind, sorted(node.flags)]
    if node.type == "Property" and "shorthand" in node.flags:
        leaves = [_comparison_tree(leaf, data) for leaf in _shorthand(node, data)]
        return digest_obj([kind, [], leaves])
    if not node.children:
        if node.type in ("TemplateLiteral", "JSXElement", "JSXFragment"):
            raise Unsupported("comparison-uncertain")
        return digest_obj([kind, node.raw(data).hex()])
    cursor, end = node.span
    children = sorted(node.children, key=lambda n: n.span)
    intervals = []
    for child in children:
        start, stop = child.span
        if not cursor <= start <= stop <= end:
            raise Unsupported("comparison-uncertain")
        intervals.append((cursor, start))
        cursor = stop
    intervals.append((cursor, end))
    if node.type in ("JSXElement", "JSXFragment"):
        # These ranges include opening/closing nodes and every text child.
        # Even whitespace in a missing text range must never be called trivia.
        if any(start != stop for start, stop in intervals):
            raise Unsupported("comparison-uncertain")
    gaps = [_comparison_gap(data, start, stop) for start, stop in intervals]
    if node.type == "TemplateLiteral":
        _template_gaps(data, children, intervals, gaps)
    return digest_obj([kind, gaps, [_comparison_tree(child, data) for child in children]])


class _Request(NamedTuple):
    rule: Row
    function: str
    call: Node
    proof: Row

    def comparison_identity(self, source: Source) -> str | None:
        try:
            return _comparison_tree(self.call, source.data)
        except (Unsupported, ValueError, RecursionError):
            return None

    def witness(self, source: Source) -> Row:
        args = self.call.all("arguments")
        if len(args) != self.rule["arity"]:
            raise Unsupported("unknown-overload")
        if self.rule["kind"] == "owner-api-route":
            return dict(
                violation=False, reason="declared-owner-route",
                transport_options="not-assessed", body_state="not-assessed", **self.proof,
            )
        body = body_proof(source, args[self.rule["argument"]], self.rule)
        return dict(**body, **self.proof)


class Module:
    """Census all names before using any. Never skip a callback, branch or hoisted var."""

    def __init__(self, source: Source, nodes: list[Node]):
        self.evidence = cache(source.evidence)
        self.data = source.data
        self.names: dict[str, list[Node]] = defaultdict(list)
        self.declarations: dict[str, list[Node]] = defaultdict(list)
        self.imports: list[Node] = []
        self.contexts: dict[Node, tuple[str, Node] | None] = {}
        self.counts: Counter[str] = Counter({"": 1})
        for node in nodes:
            if node.type in _UNSUPPORTED:
                raise Unsupported("unsupported-scope")
            if node.type in ("Identifier", "JSXIdentifier") and not _inert_name(node):
                name = node.raw(self.data).decode()
                if name == "eval":
                    # An exact shorthand reference is not an eval invocation.
                    parent = node.parent
                    if not (
                        parent and node.role == "value" and parent.type == "Property"
                        and "shorthand" in parent.flags and node in _shorthand(parent, self.data)
                    ):
                        raise Unsupported("dynamic-scope")
                self.names[name].append(node)
                if binding := _declaration(node):
                    self.declarations[name].append(binding)
            if node.type == "ImportDeclaration":
                self.imports.append(node)
            if node.type in _CONTAINERS:
                self.contexts[node] = self._context(node)
        for declarations in self.declarations.values():
            _check_variables(declarations)

    def _context(self, node: Node) -> tuple[str, Node] | None:
        label = _label(node, self.data)
        if not label or label[1].type != "Identifier":
            return None
        outer = next((n for n in node.ancestors() if n in self.contexts), None)
        parent = self.contexts.get(outer) if outer else None
        if outer and not parent:
            return None
        tag, name = label
        # Two callbacks at the same argument slot can belong to distinct named declarations.
        # Stop at the enclosing function so a name elsewhere cannot split this identity.
        for ancestor in node.ancestors():
            if ancestor.type in _CONTAINERS:
                break
            if ancestor.type == "VariableDeclarator":
                variable = ancestor.one("id")
                if variable.type != "Identifier":
                    return None
                if variable is not name:
                    tag = digest_obj([tag, digest_bytes(variable.raw(self.data))])
                break
        key = digest_obj([parent[0] if parent else "", tag, digest_bytes(name.raw(self.data))])
        self.counts[key] += 1
        return key, name

    def _caller(self, call: Node) -> tuple[str, list[Row]]:
        chain = []
        key = ""
        for node in call.ancestors():
            if node not in self.contexts:
                continue
            context = self.contexts[node]
            if not context or self.counts[context[0]] != 1:
                raise Unsupported("scope-ambiguous")
            key = key or context[0]
            chain.append(dict(
                declaration=self.evidence(*node.span),
                name=self.evidence(*context[1].span),
            ))
        return key, list(reversed(chain))

    def _import(self, origin: Row, name: str) -> Node | None:
        default = origin["export"] == "default"
        candidates = []
        for declaration in self.imports:
            if string(declaration.one("source"), self.data) != origin["module"]:
                continue
            for spec in declaration.all("specifiers"):
                if spec.type == "ImportSpecifier":
                    imported = spec.one("imported")
                    if imported.type != "Identifier":
                        raise Unsupported("unknown-origin")
                    if imported.raw(self.data) != origin["export"].encode():
                        continue
                    if (
                        default or spec.kind != "value"
                        or imported.span != spec.one("local").span
                        or spec.span != imported.span
                    ):
                        raise Unsupported("unknown-origin")
                elif spec.type == "ImportDefaultSpecifier":
                    if not default and spec.one("local").raw(self.data) != name.encode():
                        continue  # This default import cannot supply or shadow the named origin.
                    if not default:
                        raise Unsupported("unknown-origin")
                else:
                    raise Unsupported("unknown-origin")
                if (
                    declaration.kind != "value" or declaration.all("attributes")
                    or spec.one("local").raw(self.data) != name.encode()
                    or not declaration.parent or declaration.parent.type != "Program"
                ):
                    raise Unsupported("unknown-origin")
                candidates.append(spec)
        if not candidates and not self.names[name]:
            return None
        if len(candidates) != 1 or self.declarations[name] != candidates:
            raise Unsupported("ambiguous-binding")
        return candidates[0]

    def _receiver(self, origin: Row) -> tuple[Row, list[Node]] | None:
        name = origin.get("factory", origin["export"])
        receiver = origin.get("receiver", name)
        if not isinstance(name, str) or not isinstance(receiver, str):
            raise Unsupported("unknown-origin")
        spec = self._import(origin, name)
        if not spec or not spec.parent:
            if self.names[receiver]:
                raise Unsupported("unknown-origin")
            return None
        proof = dict(
            declaration=self.evidence(*spec.parent.span),
            binding=self.evidence(*spec.one("local").span),
        )
        uses = [n for n in self.names[name] if n.parent is not spec]
        if origin["kind"] == "named-import":
            return proof, uses

        declarations = self.declarations[receiver]
        if len(declarations) != 1:
            raise Unsupported("ambiguous-binding")
        declarator = declarations[0]
        statement = declarator.parent
        if (
            declarator.type != "VariableDeclarator" or declarator.flags
            or not statement or statement.type != "VariableDeclaration"
            or statement.kind != "const" or statement.flags
            or len(statement.all("declarations")) != 1
            or not statement.parent or statement.parent.type not in ("Program", "BlockStatement")
        ):
            raise Unsupported("unknown-initializer")
        binding, init = declarator.one("id"), declarator.one("init")
        if (
            binding.type != "Identifier" or binding.children
            or init.type not in ("CallExpression", "NewExpression") or init.flags
            or init.one("callee").type != "Identifier" or uses != [init.one("callee")]
            or declarator.span[1] != init.span[1]
            or digest_bytes(init.raw(self.data)) != origin["initializer_sha256"]
        ):
            raise Unsupported("unknown-initializer")
        _arguments(init, self.data)
        factory_options(init, self.data)
        references = [n for n in self.names[receiver] if n is not binding]
        for ref in references:
            if ref.span[0] < init.span[1] or statement.parent not in ref.ancestors():
                raise Unsupported("ambiguous-binding")
        proof.update(
            receiver_binding=self.evidence(*binding.span),
            receiver_declaration=self.evidence(*statement.span),
            initializer=self.evidence(*init.span),
            factory=self.evidence(*init.one("callee").span),
        )
        return proof, references

    def requests(
        self, rules: list[Row], applicable: set[str] | None = None,
    ) -> Iterator[_Request]:
        """Exhaust this iterator before trusting a single occurrence for this origin."""
        binding = self._receiver(rules[0]["origin"])
        if not binding:
            return
        proof, references = binding
        by_method = {r["method"]: r["route_argument"] for r in rules}
        by_route = {(r["method"], r["route"]): r for r in rules}
        evidence = self.evidence
        for ref in references:
            member = ref.parent
            if (
                ref.type != "Identifier" or ref.role != "object"
                or not member or member.type != "MemberExpression" or member.flags
                or member.role != "callee" or member.span[0] != ref.span[0]
            ):
                raise Unsupported("receiver-escape")
            call, method = member.parent, member.one("property")
            name = method.raw(self.data).decode()
            if (
                not call or call.type != "CallExpression" or call.flags
                or call.span[0] != ref.span[0] or method.type != "Identifier"
                or name not in by_method
            ):
                raise Unsupported("unsupported-method")
            args = _arguments(call, self.data)
            index = by_method[name]
            if len(args) <= index:
                raise Unsupported("unknown-overload")
            route = args[index]
            rule = by_route.get((name, string(route, self.data)))
            if not rule or (applicable is not None and rule["id"] not in applicable):
                continue
            function, chain = self._caller(call)
            yield _Request(rule, function, call, dict(
                **proof, receiver=evidence(*ref.span), call=evidence(*call.span),
                method=evidence(*method.span), route=evidence(*route.span), lexical=chain,
            ))
