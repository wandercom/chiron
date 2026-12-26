"""Regression authority: unrelated syntax does not erase a closed owner-HTTP witness.

Set FACTORY_OWNER_HTTP_TEST_DENO to the absolute policy-pinned Deno to run these
macOS Seatbelt tests. The parser sees inert source only; no JavaScript or HTTP
from a fixture runs. An explicitly configured but untrusted parser is a failure.
"""

import os
import sys
from pathlib import Path

import pytest

from factory_core.advisory import Source
from factory_core.manifest import digest_bytes
from factory_core.mutation_calls import Unsupported
from factory_core.owner_http import Module
from factory_runtime.owner_http_parser import PARSER, HttpParser

_RULE = dict(
    id="fixture-orders", kind="required-atomic-body",
    origin=dict(kind="named-import", module="fixture-store", export="client"),
    arity=2, method="post", route="/orders", route_argument=0, argument=1,
    body_path=["json"], allowed_options=["headers"], property="onlyMissing",
)
_NAMED = 'import { client } from "fixture-store";'
_MIXED = 'import unusedDefault, { client } from "fixture-store";'
_OTHER_MODULE = 'import unusedDefault from "other-store";\n' + _NAMED


@pytest.fixture(scope="module")
def parser() -> HttpParser:
    if sys.platform != "darwin":
        pytest.skip("qualified owner-HTTP parser requires macOS Seatbelt")
    binary = os.environ.get("FACTORY_OWNER_HTTP_TEST_DENO")
    if not binary:
        pytest.skip("FACTORY_OWNER_HTTP_TEST_DENO is not configured")
    return HttpParser.bind(
        Path(binary), PARSER["sha256"], PARSER, Path(__file__).resolve().parents[1]
    )


def _observe(parser: HttpParser, imports: str, headers: str, flag: str) -> dict:
    data = (
        imports + '\nclient.post("/orders", {headers: '
        + headers + ', json: {onlyMissing: ' + flag + '}});\n'
    ).encode()
    source = Source("src/route.ts", "fixture-blob", data)
    sites = list(Module(source, parser.parse(".ts", data)).requests([_RULE]))
    site, = sites
    return site.witness(source)


@pytest.mark.parametrize(
    ("imports", "headers", "flag", "violation"),
    [
        (_NAMED, '{Accept: "json"}', "false", True),
        (_NAMED, '{"Content-Type": "application/json"}', "true", False),
        (_MIXED, '{Accept: "json"}', "false", True),
        (_OTHER_MODULE, '{Accept: "json"}', "false", True),
    ],
    ids=["ordinary-header", "hyphenated-header", "same-module-default", "other-module-default"],
)
def test_static_headers_and_unique_named_binding_keep_body_evidence(
    parser: HttpParser, imports: str, headers: str, flag: str, violation: bool,
) -> None:
    witness = _observe(parser, imports, headers, flag)
    assert witness["violation"] is violation
    assert witness["reason"] == ("literal-false" if violation else "literal-true")
    assert witness["literal"]["span_sha256"] == digest_bytes(flag.encode())


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        ('{Accept: runtimeValue}', "nonliteral-value"),
        ('{"Content-Type": "json", "content-type": "xml"}', "ambiguous-object"),
        ('{"__proto__": "json"}', "ambiguous-object"),
        ('{"Content Type": "json"}', "ambiguous-object"),
    ],
    ids=["dynamic-value", "duplicate-field", "forbidden-key", "invalid-field-name"],
)
def test_headers_that_do_not_prove_a_closed_map_still_abstain(
    parser: HttpParser, headers: str, reason: str,
) -> None:
    with pytest.raises(Unsupported, match=f"^{reason}$"):
        _observe(parser, _NAMED, headers, "false")


def test_unrelated_default_does_not_relax_the_actual_binding_guard(parser: HttpParser) -> None:
    shadowed = _OTHER_MODULE + '\nfunction other(client) { return client.post("/orders", {}); }'
    with pytest.raises(Unsupported, match="^ambiguous-binding$"):
        _observe(parser, shadowed, '{Accept: "json"}', "true")


def _compare(parser: HttpParser, tmp_path: Path, before: str, after: str, *rules: dict) -> dict:
    from factory_runtime.mutation_policy import MutationPolicy
    from factory_runtime.review_mutations import mutations
    from factory_runtime.review_objects import read_pair
    from factory_runtime.review_scope import ReviewScope
    from tests.arch_scan_support import commit_all, init_repo, write_files

    repo = tmp_path / "fixture"
    init_repo(repo, home=tmp_path)
    path = "src/route.tsx"
    write_files(repo, {path: before})
    base = commit_all(repo, "before", home=tmp_path)
    write_files(repo, {path: after})
    head = commit_all(repo, "after", home=tmp_path)
    _, old, new = read_pair(repo, base, base, head)
    policy = dict(
        schema="factory-mutation-policy/3", call_grammar="owner-http/1",
        owners=[dict(prefix="src/", owner="fixture")], rules=list(rules),
    )
    return mutations(
        ReviewScope.read((path,), old, new),
        MutationPolicy(policy, dict(projection_digest="fixture"), parser),
    )


_BODY = {**_RULE, "from": ["src/"], "owner": "fixture", "value": True}
_ROUTE = {
    k: v for k, v in _BODY.items()
    if k not in ("argument", "body_path", "allowed_options", "property", "value")
}
_ROUTE["kind"] = "owner-api-route"


@pytest.mark.parametrize("related", [True, False])
def test_unpaired_caller_does_not_hide_identity_exchange(
    parser: HttpParser, tmp_path: Path, related: bool,
) -> None:
    def caller(name: str, value: int) -> str:
        return (
            f'function {name}() {{ client.post("/orders", '
            f'{{json: {{onlyMissing:false, id:{value}}}}}); }}\n'
        )

    before = _NAMED + "\n" + caller("first", 1)
    after = _NAMED + "\n" + caller("first", 2 if related else 1) + caller(
        "second", 1 if related else 2,
    )
    report = _compare(parser, tmp_path, before, after, _BODY)
    assert len(report["uncertain"]) == (2 if related else 1)
    assert [row["status"] for row in report["history"]] == ([] if related else ["inherited"])


@pytest.mark.parametrize(("literal", "other"), [
    ("\x60 raw /* literal */ \x60", "\x60 raw /* changed */ \x60"),
    ("<label> raw /* literal */ </label>", "<label> raw /* changed */ </label>"),
])
@pytest.mark.parametrize("same", [True, False])
def test_complex_http_call_identity_ignores_only_external_trivia(
    parser: HttpParser, tmp_path: Path, literal: str, other: str, same: bool,
) -> None:
    def caller(name: str, value: str, trivia: str = "") -> str:
        return f'function {name}() {{ client.post("/orders", {trivia}{value}); }}\n'

    before = _NAMED + "\n" + caller("first", literal) + caller("second", "123")
    after = _NAMED + "\n" + caller("first", "456") + caller(
        "second", literal if same else other, "/* outside */ ",
    )
    report = _compare(parser, tmp_path, before, after, _ROUTE)
    assert len(report["uncertain"]) == (2 if same else 0)
    if not same:
        assert len(report["non_violations"]) == 2
    else:
        assert all(row["reason"] == "scope-ambiguous" for row in report["uncertain"])


def test_receiver_checks_other_declared_methods_without_emitting_out_of_scope_rule(
    parser: HttpParser, tmp_path: Path,
) -> None:
    other = {**_ROUTE, "id": "other", "method": "get", "route": "/audit",
             "from": ["elsewhere/"], "arity": 1}
    data = _NAMED + '\nclient.get("/audit");\nclient.post("/orders", {});\n'
    report = _compare(parser, tmp_path, data, data, _ROUTE, other)
    witness, = report["non_violations"]
    assert witness["rule_id"] == _ROUTE["id"]
    assert not report["uncertain"]


@pytest.mark.parametrize(("value", "formatted", "changed"), [
    (
        "\x60draft${id} next ${slug}\x60",
        "\x60draft${ /* note */ id } next ${\n slug /* note */ }\x60",
        "\x60draft${id} next! ${slug}\x60",
    ),
    ("\x60${id}\x60", "\x60${id /* formatting */}\x60", "\x60${slug}\x60"),
    ("{id}", "{ /* cover */ id }", "{ id: id }"),
    ("{arguments}", "{ /* cover */ arguments }", "{ arguments: arguments }"),
    ("{eval}", "{ /* cover */ eval }", "{ eval: id }"),
])
@pytest.mark.parametrize("variant", ["trivia", "exchange", "different"])
def test_http_projected_literal_and_shorthand_comparison_is_exact(
    parser: HttpParser, tmp_path: Path, value: str, formatted: str, changed: str, variant: str,
) -> None:
    def caller(name: str, argument: str) -> str:
        return f'function {name}(id, slug) {{ client.post("/orders", {argument}); }}\n'

    before = _NAMED + "\n" + caller("first", value) + caller("second", "0")
    if variant == "trivia":
        after = _NAMED + "\n" + caller("first", formatted) + caller("second", "0")
        expected = [formatted, "0"]
    else:
        target = formatted if variant == "exchange" else changed
        after = _NAMED + "\n" + caller("first", "1") + caller("second", target)
        expected = ["1", target]
    report = _compare(parser, tmp_path, before, after, _ROUTE)
    if variant == "exchange":
        assert len(report["uncertain"]) == 2
        assert not report["non_violations"]
        assert {row["reason"] for row in report["uncertain"]} == {"scope-ambiguous"}
        return
    assert not report["uncertain"]
    rows = report["non_violations"]
    assert len(rows) == 2
    witnesses = [row["head"]["occurrences"][0]["call"] for row in rows]
    actual = []
    for witness in witnesses:
        start, stop = (witness["span"][name] for name in ("start_byte", "end_byte"))
        assert witness["path"] == "src/route.tsx"
        assert witness["blob"] == rows[0]["head"]["source"]["blob"]
        body = after.encode()[start:stop]
        assert witness["span_sha256"] == digest_bytes(body)
        actual.append(body.decode())
    assert set(actual) == {f'client.post("/orders", {arg})' for arg in expected}


@pytest.mark.parametrize("expression", ['eval(code)', '{eval: eval}'])
def test_unqualified_eval_outside_proven_shorthand_keeps_scope_guard(parser, expression):
    data = (
        _NAMED + '\nfunction check(code) { client.post("/orders", ' + expression + '); }'
    ).encode()
    source = Source("src/route.ts", "fixture-blob", data)
    with pytest.raises(Unsupported, match="dynamic-scope"):
        Module(source, parser.parse(".ts", data))
