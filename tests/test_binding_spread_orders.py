"""U-chiron-2131-1 and docs/ARCH-LAYER-SCAN.md, lexical occurrence accounting."""

from random import Random

import pytest

from factory_core.arch_layers import scan_layers
from tests.arch_scan_support import specifier_span
from tests.test_independent_arch_layers import blobs, compiled, oid

EXPLICIT = ("../cloth/leaf.ts", "exact-relative-tree-path", "outward_exact_rule_match")
SHORT = ("../cloth/leaf", "heuristic-relative", "outward_heuristic_candidate")


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize("comment", ["", "/**/", "/*" + "x" * 240 + "*/"],
                         ids=["bare", "empty", "long"])
@pytest.mark.parametrize("form", ["direct", "parenthesized", "member"])
def test_spread_require_occurrences(seed: int, reverse: bool, comment: str, form: str) -> None:
    """Dropping a loader, counting a member or shifting a quoted span must fail."""
    rng = Random(seed)
    first, second = (EXPLICIT, SHORT) if seed % 2 == 0 else (SHORT, EXPLICIT)
    files = {"cloth/leaf.ts": b"export const leaf = 1;", "gilt/blank.ts": b""}
    expected = []
    for path, style, target in [
        ("fold/a.ts", form, first),
        ("sew/b.ts", "parenthesized", second),
    ]:
        spec, resolution, status = target
        # Seed zero preserves the minimal reproducer. Unicode distinguishes byte offsets.
        prefix = "" if not seed else "/*" + "é" * rng.randint(1, 32) + "*/\n"
        quote = '"' if not seed else rng.choice(['"', "'"])
        literal = quote + spec + quote
        call = f"require({literal})"
        expression = {"direct": call, "parenthesized": f"({call})", "member": f"book.{call}"}[style]
        data = (prefix + "const sheet = {..." + comment + expression + "};").encode()
        files[path] = data
        if style != "member":
            span = specifier_span(data, spec)
            expected.append((path, spec, span, resolution, status))

    assert_scan(files, reverse, expected)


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
    path = "fold/a.tsx"
    files = {"cloth/leaf.ts": b"export const leaf = 1;", "gilt/blank.ts": b"", path: source}
    spec, resolution, status = EXPLICIT
    assert_scan(files, reverse, [(path, spec, specifier_span(source, spec), resolution, status)])


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_tsx_quoted_attribute(reverse: bool) -> None:
    """Reading JSX text as generic arrow code would invent a second dependency."""
    path = "fold/a.tsx"
    source = (
        b'const sheet = <Panel T="x">require("../cloth/leaf")</Panel>;\n'
        b'const leaf = require("../cloth/leaf.ts");'
    )
    files = {"cloth/leaf.ts": b"export const leaf = 1;", "gilt/blank.ts": b"", path: source}
    spec, resolution, status = EXPLICIT
    assert_scan(files, reverse, [(path, spec, specifier_span(source, spec), resolution, status)])


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize("source", [
    pytest.param(
        b'const sheet = <Panel extends disabled>require("../cloth/leaf")</Panel>;\n'
        b'const leaf = require("../cloth/leaf.ts");',
        id="boolean-attributes-after-assignment",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>require("../cloth/leaf")</Panel>};\n'
        b'const leaf = require("../cloth/leaf.ts");',
        id="boolean-attributes",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>(require("../cloth/leaf"))</Panel>};\n'
        b'const leaf = require("../cloth/leaf.ts");',
        id="parenthesized-jsx-text",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>(x: Panel) => require("../cloth/leaf.ts")};',
        id="constrained-arrow",
    ),
])
def test_tsx_spread_extends_boundary(source: bytes, reverse: bool) -> None:
    """Counting JSX text or skipping a constrained arrow body changes the sole real edge."""
    path = "fold/a.tsx"
    files = {"cloth/leaf.ts": b"export const leaf = 1;", "gilt/blank.ts": b"", path: source}
    spec, resolution, status = EXPLICIT
    assert_scan(files, reverse, [(path, spec, specifier_span(source, spec), resolution, status)])


def assert_scan(
    files: dict[str, bytes],
    reverse: bool,
    expected: list[tuple[str, str, dict[str, int], str, str]],
) -> None:
    policy = compiled({
        "schema": "factory-layer-direction/1",
        "revision": "r1",
        "layers": [
            {"id": name, "paths": [name + "/"]} for name in ("cloth", "gilt", "fold", "sew")
        ],
    })
    entries, contents = blobs(files)
    if reverse:
        contents.reverse()
    report = scan_layers(oid("commit"), oid("tree"), entries, iter(contents), policy)
    coverage = report["layer_coverage"]
    edges = [(row["path"], edge) for row in coverage["files"] for edge in row["edges"]]
    findings = report["scanner_snapshot"]["findings"]
    assert sorted(path for path, _ in edges) == [item[0] for item in expected]
    assert sorted(f["identity"]["source_path"] for f in findings) == [item[0] for item in expected]
    for path, spec, span, resolution, status in expected:
        rule = f"layer-direction:{path.split('/')[0]}:cloth"
        edge = next(e for source, e in edges if source == path)
        assert edge["kind"] == "require"
        assert edge["target"] == "path:cloth/leaf.ts"
        assert edge["rule_id"] == rule
        assert edge["span"] == span
        assert (edge["resolution"], edge["status"]) == (resolution, status)
        finding = next(f for f in findings if f["identity"]["source_path"] == path)
        assert finding["identity"] == {
            "source_path": path, "target": "path:cloth/leaf.ts",
            "edge_kind": "require", "rule_id": rule,
        }
        occurrence, = finding["occurrences"]
        assert occurrence["specifier"] == spec
        assert occurrence["span"] == span
        assert occurrence["blob"] == entries[path][0]

    counts = coverage["edge_counts"]
    assert counts["unresolved"] == 0
    assert sum(counts.values()) == len(expected)
    for category in (EXPLICIT[2], SHORT[2]):
        assert counts[category] == sum(item[4] == category for item in expected)
