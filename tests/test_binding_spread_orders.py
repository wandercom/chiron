"""U-chiron-2131-1 regressions for docs/ARCH-LAYER-SCAN.md lines 23–36.

The fixtures enumerate live literals. Their quoted bytes locate the evidence,
including when an inert copy of the same specifier appears first.
The round-three C1/W5 cases distinguish yield and await as operators from
the same names used as dividends in ordinary, non-module scripts.
"""

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from random import Random
from typing import NamedTuple

import pytest

from factory_core.arch_layers import scan_layers
from tests.arch_scan_support import (
    REPO_ROOT,
    blob_id,
    git_text,
    identity,
    init_repo,
    occurrence,
    parse_report,
    run_git,
    specifier_span,
    write_files,
    write_policy,
)
from tests.test_independent_arch_layers import blobs, compiled, oid


class Target(NamedTuple):
    specifier: str
    resolution: str
    status: str


class Revision(NamedTuple):
    """Fixture bytes and their independently assigned inventory, before the scan."""

    commit: str
    tree: str
    files: dict[str, bytes]
    blob_ids: dict[str, str]


EXPLICIT = Target("../cloth/leaf.ts", "exact-relative-tree-path", "outward_exact_rule_match")
SHORT = Target("../cloth/leaf", "heuristic-relative", "outward_heuristic_candidate")
COMMIT = oid("commit")
TREE = oid("tree")


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    "comment", ["", "/**/", "/*" + "x" * 240 + "*/"], ids=["bare", "empty", "long"]
)
@pytest.mark.parametrize("form", ["direct", "parenthesized", "member"])
def test_spread_require_occurrences(seed: int, reverse: bool, comment: str, form: str) -> None:
    """Dropping a loader, counting a member or shifting a quoted span must fail."""
    rng = Random(seed)
    first, second = (EXPLICIT, SHORT) if seed % 2 == 0 else (SHORT, EXPLICIT)
    sources = {}
    expected = {}
    for path, style, target in [
        ("fold/a.ts", form, first),
        ("sew/b.ts", "parenthesized", second),
    ]:
        # Seed zero preserves the minimal reproducer. Unicode distinguishes byte offsets.
        prefix = "" if not seed else "/*" + "é" * rng.randint(1, 32) + "*/\n"
        quote = '"' if not seed else rng.choice(['"', "'"])
        literal = quote + target.specifier + quote
        call = f"require({literal})"
        expression = {"direct": call, "parenthesized": f"({call})", "member": f"book.{call}"}[style]
        sources[path] = (prefix + "const sheet = {..." + comment + expression + "};").encode()
        if style != "member":
            expected[path] = [(target, 0)]

    assert_scan(sources, reverse, expected)


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    ("left", "right"), [("", ""), ("(", ")")], ids=["direct", "parenthesized"]
)
def test_repeated_spreads_share_one_finding(reverse: bool, left: str, right: str) -> None:
    """Deduplication by target or substituting a member's span loses a real occurrence."""
    source = (
        "const sheet = {\n"
        '  ...book./*...*/require("../cloth/leaf.ts"),\n'
        '  ...book?.require("../cloth/leaf"),\n'
        f'  .../*é*/{left}require("../cloth/leaf.ts"){right},\n'
        f'  ...{left}require("../cloth/leaf"){right},\n'
        '  ...(require("../cloth/leaf.ts")),\n'
        '  ...book?./*...*/require("../cloth/leaf.ts"),\n'
        '  ...book.require?.("../cloth/leaf"),\n'
        "};"
    ).encode()
    # Copy zero of each spelling belongs to a member call.
    assert_scan(
        {"fold/a.ts": source},
        reverse,
        {"fold/a.ts": [(EXPLICIT, 1), (SHORT, 1), (EXPLICIT, 2)]},
    )


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_spread_and_member_across_comments(reverse: bool) -> None:
    """Dots in comments must neither create a spread nor hide one across a line break."""
    source = (
        b"const sheet = {\n"
        b'  ...// ...require("../cloth/leaf.ts")\r\n'
        b'    require("../cloth/leaf.ts"),\n'
        b"  ...book.// ...\r\n"
        b'    require("../cloth/leaf"),\n'
        b'  .../* ...require("../cloth/leaf") */ require("../cloth/leaf"),\n'
        b"};"
    )
    assert_scan({"fold/a.ts": source}, reverse, {"fold/a.ts": [(EXPLICIT, 1), (SHORT, 2)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize("source", [
    pytest.param(
        b'const sheet = {...<const T = "x",>(x: T) => require("../cloth/leaf.ts")};',
        id="quoted-default-after-spread",
    ),
    pytest.param(
        b"const sheet = <const T = 'x',>(x: T) => require('../cloth/leaf.ts');",
        id="quoted-default-after-assignment",
    ),
    pytest.param(
        b'const sheet = {...<const T,>(x: T) => require("../cloth/leaf.ts")};',
        id="direct",
    ),
    pytest.param(
        b'const sheet = {...<const T,>(x: T) => (require("../cloth/leaf.ts"))};',
        id="parenthesized",
    ),
    pytest.param(
        b'const sheet = {...<const T,>(x: T) => x};\nconst y = require("../cloth/leaf.ts");',
        id="subsequent",
    ),
    pytest.param(
        b'const sheet = <const T,>(x: T) => ({...require("../cloth/leaf.ts")});',
        id="spread-in-arrow",
    ),
])
def test_tsx_const_generic_spread(source: bytes, reverse: bool) -> None:
    """Treating a generic arrow as JSX loses the loader in its body or the next statement."""
    assert_scan({"fold/a.tsx": source}, reverse, {"fold/a.tsx": [(EXPLICIT, 0)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            b'const sheet = {...<Panel<Row> title="ok" />};\n'
            b'const leaf = require("../cloth/leaf.ts");',
            id="next-statement",
        ),
        pytest.param(
            b'const sheet = {...<Panel<Row> title="ok" />, ...require("../cloth/leaf.ts")};',
            id="next-spread",
        ),
        pytest.param(
            b'const sheet = {...<Panel<Row> title="ok" />, ...(require("../cloth/leaf.ts"))};',
            id="parenthesized-control",
        ),
        pytest.param(
            b'const view = <Panel<Row> title="ok" />;\n'
            b'const sheet = {...require("../cloth/leaf.ts")};',
            id="assigned-element-before-direct-spread",
        ),
        pytest.param(
            b'const view = <Panel<Row> title="ok" />;\n'
            b'const sheet = {...(require("../cloth/leaf.ts"))};',
            id="assigned-element-before-parenthesized-spread",
        ),
        pytest.param(
            b'const view = <Panel<List<Row>> title="ok" />;\n'
            b'const sheet = {...require("../cloth/leaf.ts")};',
            id="nested-type-arguments",
        ),
    ],
)
def test_tsx_generic_element_before_loader(source: bytes, reverse: bool) -> None:
    """Closing the opening tag at a type argument's '>' can swallow the next loader."""
    assert_scan({"fold/a.tsx": source}, reverse, {"fold/a.tsx": [(EXPLICIT, 0)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    ("source", "live_copy"),
    [
        pytest.param(
            b'const sheet = <Panel T="x">require("../cloth/leaf")</Panel>;\n'
            b'const leaf = require("../cloth/leaf.ts");',
            0,
            id="jsx-text",
        ),
        pytest.param(
            b"""const sheet = {...<Panel title='require("../cloth/leaf.ts")' />};\n"""
            b'const leaf = require("../cloth/leaf.ts");',
            1,
            id="single-quoted-attribute",
        ),
        pytest.param(
            b"""const sheet = {...<Panel title="{...require('../cloth/leaf.ts')}" """
            b"data={{...require('../cloth/leaf.ts')}} />};",
            1,
            id="double-quoted-attribute-and-object-expression",
        ),
        pytest.param(
            b"""const sheet = {...<Panel<Row> title='{require("../cloth/leaf.ts")}' """
            b'data={require("../cloth/leaf.ts")} />};',
            1,
            id="quoted-braces-and-expression-in-generic-tag",
        ),
        pytest.param(
            b'const sheet = <Panel {...require("../cloth/leaf.ts")} '
            b"""title='> {require("../cloth/leaf.ts")}' />;""",
            0,
            id="spread-attribute-before-quoted-delimiters",
        ),
    ],
)
def test_tsx_quoted_attribute(source: bytes, live_copy: int, reverse: bool) -> None:
    """Counting an attribute's literal instead of live code gives the wrong span or total."""
    assert_scan({"fold/a.tsx": source}, reverse, {"fold/a.tsx": [(EXPLICIT, live_copy)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    "expression",
    [
        pytest.param(b'yield / require("../cloth/leaf.ts")', id="divisor"),
        pytest.param(b'yield / (require("../cloth/leaf.ts")) / 2', id="grouped-divisor"),
        pytest.param(b'yield / 2, ...require("../cloth/leaf.ts")', id="next-spread"),
        pytest.param(b'yield / 2, ...(require("../cloth/leaf.ts"))', id="parenthesized-control"),
    ],
)
def test_spread_division_after_yield_parameter(expression: bytes, reverse: bool) -> None:
    """Treating division as the start of a regex hides the literal that follows it."""
    # In this non-generator script, yield names the parameter on the left of division.
    source = b"function fold(yield) { return {..." + expression + b"}; }"
    assert_scan({"fold/a.ts": source}, reverse, {"fold/a.ts": [(EXPLICIT, 0)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_regex_at_start_of_spread_is_inert(reverse: bool) -> None:
    """Treating every slash after spread as division exposes a fake require in regex text."""
    source = (
        b'const sheet = {.../require("decoy")/.exec(text), '
        b'...(require("../cloth/leaf.ts"))};'
    )
    assert_scan({"fold/a.ts": source}, reverse, {"fold/a.ts": [(EXPLICIT, 0)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize("source", [
    # In expression position TypeScript reads <Panel extends disabled> as a type
    # parameter list. A fragment puts that exact tag in JSX child position.
    pytest.param(
        b'const sheet = <><Panel extends disabled>require("../cloth/leaf")</Panel></>;\n'
        b'const leaf = require("../cloth/leaf.ts");',
        id="boolean-attributes-after-assignment",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends>require("../cloth/leaf")</Panel>};\n'
        b'const leaf = require("../cloth/leaf.ts");',
        id="boolean-extends-attribute",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends={true} disabled>(require("../cloth/leaf"))</Panel>};\n'
        b'const leaf = require("../cloth/leaf.ts");',
        id="parenthesized-jsx-text",
    ),
    pytest.param(
        b'const sheet = {...<Panel dim extends disabled>(require("../cloth/leaf"))</Panel>};\n'
        b'const leaf = require("../cloth/leaf.ts");',
        id="three-boolean-attributes",
    ),
    pytest.param(
        b'const sheet = {...<><Panel extends disabled>(require("../cloth/leaf"))'
        b'{() => require("../cloth/leaf.ts")}</Panel></>};',
        id="jsx-text-before-arrow-expression",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>(x: Panel) => require("../cloth/leaf.ts")};',
        id="constrained-arrow",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>(x: Panel = wrap(seed()))'
        b' => require("../cloth/leaf.ts")};',
        id="nested-parameters",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>(x: Panel = wrap(")"))'
        b' /* ) */ => require("../cloth/leaf.ts")};',
        id="quoted-and-commented-parentheses",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>(x: Panel = require("../cloth/leaf.ts"))'
        b' => x};',
        id="loader-in-parameter-default",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>(x: Panel): Panel'
        b' => require("../cloth/leaf.ts")};',
        id="annotated-arrow",
    ),
])
def test_tsx_spread_extends_boundary(source: bytes, reverse: bool) -> None:
    """Counting JSX text or skipping code in a constrained arrow changes the sole real edge."""
    assert_scan({"fold/a.tsx": source}, reverse, {"fold/a.tsx": [(EXPLICIT, 0)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_tsx_identical_literals_keep_the_expression_span(reverse: bool) -> None:
    """Counting the JSX text in place of the spread gives the right total at the wrong bytes."""
    source = (
        b'const sheet = {...<Panel extends>(require("../cloth/leaf"))'
        b'{render({...require("../cloth/leaf")})}</Panel>};'
    )
    assert_scan({"fold/a.tsx": source}, reverse, {"fold/a.tsx": [(SHORT, 1)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    ("source", "live_copy"),
    [
        pytest.param(
            b'const sheet = {...<Panel /* a > b */ title="ok" />, '
            b'...(require("../cloth/leaf.ts"))};',
            0,
            id="comparison-before-parenthesized-control",
        ),
        pytest.param(
            b'const view = <Panel /* a < b && b > c */ {...require("../cloth/leaf.ts")} />;',
            0,
            id="comparison-before-spread-attribute",
        ),
        pytest.param(
            b'const view = <Panel /* {require("../cloth/leaf.ts")} */ '
            b'data={require("../cloth/leaf.ts")} />;',
            1,
            id="expression-inside-block-comment",
        ),
        pytest.param(
            b'const view = <Panel // /> {require("../cloth/leaf.ts")}\n'
            b'data={{...require("../cloth/leaf.ts")}} />;',
            1,
            id="false-tag-end-inside-line-comment",
        ),
        pytest.param(
            b'const view = <Panel /**/>require("../cloth/leaf.ts")</Panel>;\n'
            b'const leaf = require("../cloth/leaf.ts");',
            1,
            id="comment-end-does-not-close-element",
        ),
        pytest.param(
            b'const sheet = {...<Panel<Row> /* {require("../cloth/leaf.ts")} */>'
            b'require("../cloth/leaf.ts"){render({...require("../cloth/leaf.ts")})}</Panel>};',
            2,
            id="comment-and-child-text-before-live-expression",
        ),
    ],
)
def test_tsx_tag_comments(source: bytes, live_copy: int, reverse: bool) -> None:
    """Reading comment punctuation as JSX can invent a loader or hide the live one."""
    assert_scan({"fold/a.tsx": source}, reverse, {"fold/a.tsx": [(EXPLICIT, live_copy)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            b'const await = 8; const sheet = {...await / require("../cloth/leaf")};',
            id="declared-dividend",
        ),
        pytest.param(
            b'let await = 8; const sheet = {...(await / 2), ...(require("../cloth/leaf"))};',
            id="grouped-division-before-parenthesized-control",
        ),
        pytest.param(
            b'const {await} = sizes; const sheet = {...(await / 2), ...require("../cloth/leaf")};',
            id="object-binding",
        ),
        pytest.param(
            b'const {width: await} = sizes; const sheet = {...(await / require("../cloth/leaf"))};',
            id="renamed-object-binding",
        ),
        pytest.param(
            b'const [await] = sizes; const sheet = {...await / 2, ...require("../cloth/leaf")};',
            id="array-binding",
        ),
        pytest.param(
            b'function fold(await) { return {...(await / 2), ...require("../cloth/leaf")}; }',
            id="grouped-parameter",
        ),
        pytest.param(
            b'function fold({await}) { return {...(await / require("../cloth/leaf"))}; }',
            id="destructured-parameter",
        ),
        pytest.param(
            b"function fold({width: await}, ratio = (await / 2)) { "
            b'return {...sizes[ratio], ...require("../cloth/leaf")}; }',
            id="renamed-binding-in-parameter-default",
        ),
        pytest.param(
            b"const await = 8;\n"
            b'function fold(n) { return {...(await / n), ...require("../cloth/leaf")}; }',
            id="outer-binding-across-function-header",
        ),
    ],
)
def test_spread_division_after_await_binding(source: bytes, reverse: bool) -> None:
    """In a non-module script, reading division as regex loses a divisor or later loader."""
    assert_scan({"sew/b.ts": source}, reverse, {"sew/b.ts": [(SHORT, 0)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            b"function fold(await) { return await; }\n"
            b'async function sew() { return {...await /require("decoy")/.exec(text), '
            b'...(require("../cloth/leaf"))}; }',
            id="binding-in-another-function",
        ),
        pytest.param(
            b"async function sew({await: text}) { "
            b'return {...(await /require("decoy")/.exec(text)), ...(require("../cloth/leaf"))}; }',
            id="property-key-is-not-a-binding",
        ),
    ],
)
def test_await_operator_keeps_regex_inert(source: bytes, reverse: bool) -> None:
    """Mistaking either name for a local await binding exposes a fake package edge."""
    assert_scan({"sew/b.ts": source}, reverse, {"sew/b.ts": [(SHORT, 0)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize("condition", ["if (yield)", "while (yield)"])
def test_generator_control_keeps_yield_as_operator(condition: str, reverse: bool) -> None:
    """Reading the condition as a binding exposes regex or JSX text around the live spread."""
    # Slashes are literal in a regex character class. All three copies have identical bytes.
    source = (
        "function* fold() {\n"
        f'  {condition} {{ yield /require("decoy")/.exec(text); }}\n'
        '  yield /[require("../cloth/leaf.ts")]/.test(text);\n'
        '  const sheet = {...require("../cloth/leaf.ts")};\n'
        '  yield <Panel>require("../cloth/leaf.ts")</Panel>;\n'
        "}"
    ).encode()
    assert_scan({"fold/a.tsx": source}, reverse, {"fold/a.tsx": [(EXPLICIT, 1)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    ("opening", "closing"),
    [
        pytest.param("const read = async () => { return ", "; };", id="block-arrow"),
        pytest.param("const read = async text => (", ");", id="expression-arrow"),
        pytest.param('const book = { async ["read"]() { return ', "; } };", id="object-method"),
        pytest.param("class Book { async [key]() { return ", "; } }", id="class-method"),
    ],
)
def test_async_scope_inside_await_binding(opening: str, closing: str, reverse: bool) -> None:
    """Leaking the outer binding invents edges. Leaking the operator hides the last call."""
    source = (
        "const await = 8;\n"
        f"{opening}"
        '{...await /require("decoy")/.exec(text),\n'
        ' ...require("../cloth/leaf.ts"),\n'
        ' ...await <Panel>require("../cloth/leaf.ts")</Panel>}'
        f"{closing}\n"
        'const next = {...(await / 2), ...(require("../cloth/leaf.ts"))};'
    ).encode()
    # The middle copy is JSX text. The last one follows division in the enclosing script.
    assert_scan({"sew/b.tsx": source}, reverse, {"sew/b.tsx": [(EXPLICIT, 0), (EXPLICIT, 2)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize(
    ("left", "right"), [("", ""), ("(", ")")], ids=["direct", "parenthesized"]
)
def test_awaited_spread_decoys(left: str, right: str, reverse: bool) -> None:
    """Treating spread as member access before await exposes a package or a second path."""
    # No outer binding or division here. Only the grouping around await changes.
    source = (
        "const read = async () => ({\n"
        f'  ...{left}await /require("decoy")/.exec(text){right},\n'
        '  ...(require("../cloth/leaf.ts")),\n'
        f'  ...{left}await <Panel>require("../cloth/leaf.ts")</Panel>{right}\n'
        "});"
    ).encode()
    assert_scan({"sew/b.tsx": source}, reverse, {"sew/b.tsx": [(EXPLICIT, 0)]})


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize("binding", [b"await", b"yield"])
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            b"function fold(dividend) { if (ready) { "
            b'return {...(dividend / 2), ...require("../cloth/leaf.ts")}; } }',
            id="parameter-inside-nested-block",
        ),
        pytest.param(
            b"function fold() { const dividend = 8; { const ratio = dividend / 2; "
            b'return {...(require("../cloth/leaf.ts"))}; } }',
            id="local-inside-nested-block",
        ),
        pytest.param(
            b"function fold() { const width = 2, dividend = 8; "
            b'return {...(dividend / width), ...require("../cloth/leaf.ts")}; }',
            id="second-declarator",
        ),
        pytest.param(
            b"function fold(dividend, width = 2, ratio = dividend / width, "
            b'sheet = {...require("../cloth/leaf.ts")}) { return sheet; }',
            id="later-parameter-default",
        ),
        pytest.param(
            b"function fold(dividend, width = 2, "
            b'ratio = dividend / require("../cloth/leaf.ts")) { return ratio; }',
            id="loader-as-default-divisor",
        ),
    ],
)
def test_ordinary_function_keeps_dividend(source: bytes, binding: bytes, reverse: bool) -> None:
    """Losing the identifier turns division into a regex and swallows the next loader."""
    script = source.replace(b"dividend", binding)
    assert_scan({"fold/a.ts": script}, reverse, {"fold/a.ts": [(EXPLICIT, 0)]})


def test_mixed_spread_reports_are_independent_of_blob_order() -> None:
    """Reordering blobs must preserve all eight occurrences and the same public report."""
    sources = {
        "fold/a.tsx": (
            b'const view = <Panel /* a > b */ {...require("../cloth/leaf.ts")} '
            b'/* label */>require("../cloth/leaf"){render({...require("../cloth/leaf")})}</Panel>;'
        ),
        "sew/b.tsx": (
            b'const view = <Panel<Row> /* {require("../cloth/leaf")} *//>;\n'
            b'const sheet = {...require("../cloth/leaf"), ...book.require("../cloth/leaf.ts"), '
            b'...(require("../cloth/leaf.ts"))};'
        ),
        "fold/c.ts": (
            b'function fold({await}) { return {...(await / require("../cloth/leaf")), '
            b'...require("../cloth/leaf.ts")}; }'
        ),
        "sew/d.ts": (
            b'function sew(await) { return {...(await / 2), ...require("../cloth/leaf.ts")}; }\n'
            b'async function read() { return {...await /require("decoy")/.exec(text), '
            b'...(require("../cloth/leaf"))}; }'
        ),
    }
    # One exact and one heuristic per importer. Skip JSX text, a comment and a member.
    expected = {
        "fold/a.tsx": [(EXPLICIT, 0), (SHORT, 1)],
        "sew/b.tsx": [(SHORT, 1), (EXPLICIT, 1)],
        "fold/c.ts": [(SHORT, 0), (EXPLICIT, 0)],
        "sew/d.ts": [(EXPLICIT, 0), (SHORT, 0)],
    }
    forward, revision = scan_sources(sources, reverse=False)
    reverse, _ = scan_sources(sources, reverse=True)
    assert forward == reverse
    assert_report(forward, revision, expected)


def declaration() -> dict:
    return {
        "schema": "factory-layer-direction/1",
        "revision": "r1",
        "layers": [
            {"id": name, "paths": [name + "/"]} for name in ("cloth", "gilt", "fold", "sew")
        ],
    }


def assert_scan(
    sources: dict[str, bytes],
    reverse: bool,
    expected: dict[str, list[tuple[Target, int]]],
) -> None:
    report, revision = scan_sources(sources, reverse)
    assert_report(report, revision, expected)


def scan_sources(sources: dict[str, bytes], reverse: bool) -> tuple[dict, Revision]:
    files = {"cloth/leaf.ts": b"export const leaf = 1;", "gilt/blank.ts": b"", **sources}
    revision = Revision(COMMIT, TREE, files, {path: oid(data) for path, data in files.items()})
    policy = compiled(declaration())
    entries, contents = blobs(files)
    if reverse:
        contents.reverse()
    return scan_layers(COMMIT, TREE, entries, iter(contents), policy), revision


def assert_report(
    report: dict, revision: Revision, expected: dict[str, list[tuple[Target, int]]]
) -> None:
    """Each importer lists (target, zero-based quoted copy) in source order."""
    coverage = report["layer_coverage"]
    snapshot = report["scanner_snapshot"]
    assert snapshot["commit"] == coverage["commit"] == revision.commit
    assert snapshot["tree"] == coverage["tree"] == revision.tree
    rows = coverage["files"]
    assert sorted((row["path"], row["blob"]) for row in rows) == sorted(
        revision.blob_ids.items()
    )
    scope = snapshot["scope"]
    assert scope["status"] == "conclusive", scope["partial"]
    assert scope["partial"] == []
    assert scope["files_scanned"] == len(revision.files)
    findings = snapshot["findings"]
    assert sorted(f["identity"]["source_path"] for f in findings) == sorted(expected)
    by_source = {f["identity"]["source_path"]: f for f in findings}
    for row in rows:
        path = row["path"]
        if path not in expected:
            assert row["edges"] == []
        else:
            assert_importer(revision, path, expected[path], row["edges"], by_source[path])

    totals = Counter(target.status for calls in expected.values() for target, _ in calls)
    counts = coverage["edge_counts"]
    assert counts["unresolved"] == 0
    assert sum(counts.values()) == totals.total()
    assert counts[EXPLICIT.status] == totals[EXPLICIT.status]
    assert counts[SHORT.status] == totals[SHORT.status]
    # All paths are declared. Only heuristic resolution can leave a coverage gap here.
    if not totals[SHORT.status]:
        assert coverage["partial"] == []
        assert coverage["file_counts"]["partial"] == 0
        assert coverage["status"] == "static-only"
        assert all(row["status"] == "static-only" for row in rows)


def assert_importer(
    revision: Revision,
    path: str,
    calls: list[tuple[Target, int]],
    edges: list[dict],
    finding: dict,
) -> None:
    """One identity can contain several occurrences with different resolution categories."""
    layer = path.split("/")[0]
    rule = f"layer-direction:{layer}:cloth"
    assert finding["identity"] == identity(
        source_path=path, target="path:cloth/leaf.ts", edge_kind="require", rule_id=rule
    )
    hits = finding["occurrences"]
    assert len(edges) == len(calls), path
    assert len(hits) == len(calls), path
    ordered = sorted(edges, key=lambda edge: edge["span"]["start_byte"])
    for (target, index), edge, hit in zip(calls, ordered, hits, strict=True):
        span = specifier_span(revision.files[path], target.specifier, occurrence=index)
        assert edge == {
            "kind": "require",
            "span": span,
            "source_layer": layer,
            "target": "path:cloth/leaf.ts",
            "target_blob": revision.blob_ids["cloth/leaf.ts"],
            "target_layer": "cloth",
            "resolution": target.resolution,
            "status": target.status,
            "rule_id": rule,
        }
        assert hit == occurrence(
            commit=revision.commit,
            tree=revision.tree,
            blob=revision.blob_ids[path],
            span=span,
            specifier=target.specifier,
        )


def pinned_revision(
    repo: Path, home: Path, files: dict[str, bytes], parent: str | None = None
) -> Revision:
    """Store a synthetic snapshot in a disposable object database without updating any ref."""
    write_files(repo, files)
    run_git(repo, ["add", "-A"], home=home)
    tree = git_text(repo, ["write-tree"], home=home)
    stamp = "fixture <fixture@example.invalid> 1000000000 +0000"
    ancestry = f"parent {parent}\n" if parent else ""
    data = f"tree {tree}\n{ancestry}author {stamp}\ncommitter {stamp}\n\nfixture\n".encode()
    result = run_git(
        repo, ["hash-object", "-w", "-t", "commit", "--stdin"], home=home, input_bytes=data
    )
    commit = result.stdout.decode().strip()
    ids = {path: blob_id(repo, commit, path, home=home) for path in files}
    return Revision(commit, tree, files, ids)


def repository_state(repo: Path) -> dict[Path, tuple[bytes, int, int]]:
    """A rewrite can leave the same bytes but change a file's mode or modification time."""
    state = {}
    for path in repo.rglob("*"):
        if path.is_file():
            info = path.stat()
            state[path.relative_to(repo)] = (path.read_bytes(), info.st_mode, info.st_mtime_ns)
    return state


@pytest.mark.parametrize("valid_pin", [True, False], ids=["findings", "wrong-declaration-pin"])
def test_spread_command_is_read_only(tmp_path: Path, valid_pin: bool) -> None:
    """Findings must reach stdout with exit 0. A bad pin must fail without a report or writes."""
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    marker = tmp_path / "executed"
    # The marker uses a member call, so it contributes no lexical dependency.
    sentinel = f'module.require("fs").writeFileSync({json.dumps(str(marker))}, "x");'
    files = {
        "cloth/leaf.ts": sentinel.encode(),
        "gilt/blank.ts": b"",
        "fold/a.ts": b'const sheet = {...(require("../cloth/leaf.ts"))};',
        "sew/b.ts": b'const sheet = {...(require("../cloth/leaf"))};',
    }
    base = pinned_revision(repo, home, files)
    changed = {**files, "fold/a.ts": b'const sheet = {...require("../cloth/leaf.ts")};'}
    head = pinned_revision(repo, home, changed, parent=base.commit)
    policy, pin = write_policy(tmp_path / "layers.json", declaration())
    # Re-reading the worktree would hide the direct call in the requested object.
    (repo / "fold/a.ts").write_bytes(b"")
    before = repository_state(repo)
    result = subprocess.run(
        [
            sys.executable, "-B", "-P", "-m", "factory_runtime.cli", "arch-layer-scan",
            "--repo", str(repo), "--base", base.commit, "--head", head.commit,
            "--declaration", str(policy), "--declaration-sha256", pin if valid_pin else "0" * 64,
        ],
        cwd=home,
        env={
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONPATH": str(REPO_ROOT),
        },
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert not marker.exists()
    assert repository_state(repo) == before
    if not valid_pin:
        assert result.returncode == 2
        assert result.stdout == ""
        assert result.stderr.strip()
        return

    report = parse_report(result)
    assert report["requested"] == {"base": base.commit, "head": head.commit}
    expected = {"fold/a.ts": [(EXPLICIT, 0)], "sew/b.ts": [(SHORT, 0)]}
    for side, revision, start, end in [("base", base, 27, 45), ("head", head, 26, 44)]:
        assert report[side]["layer_coverage"]["declaration_sha256"] == pin
        assert_report(report[side], revision, expected)
        # The ticket also gives literal offsets for this particular pair of files.
        findings = report[side]["scanner_snapshot"]["findings"]
        assert sorted(
            (finding["identity"]["source_path"], hit["span"]["start_byte"], hit["span"]["end_byte"])
            for finding in findings
            for hit in finding["occurrences"]
        ) == [("fold/a.ts", start, end), ("sew/b.ts", 27, 42)]
    # Removing only the grouping parentheses cannot resolve or introduce a dependency.
    assert sorted(
        (d["identity"]["source_path"], d["status"], d["base_occurrences"], d["head_occurrences"])
        for d in report["differential"]
    ) == [("fold/a.ts", "inherited", 1, 1), ("sew/b.ts", "inherited", 1, 1)]
