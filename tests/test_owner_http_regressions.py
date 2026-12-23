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
