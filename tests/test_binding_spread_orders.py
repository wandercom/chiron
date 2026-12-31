"""U-chiron-2131-1 regressions for docs/ARCH-LAYER-SCAN.md lines 23–36.

The fixtures enumerate live literals. Their quoted bytes locate the evidence,
including when an inert copy of the same specifier appears first.
The round-three cases cover generic JSX, quoted attributes and division
after a contextual parameter name. All are supported lexical inputs.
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
        b'const sheet = {...<Panel extends disabled dim>(require("../cloth/leaf"))</Panel>};\n'
        b'const leaf = require("../cloth/leaf.ts");',
        id="three-boolean-attributes",
    ),
    pytest.param(
        b'const sheet = {...<Panel extends disabled>(require("../cloth/leaf"))'
        b'{() => require("../cloth/leaf.ts")}</Panel>};',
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
        b'const sheet = {...<Panel extends disabled>(require("../cloth/leaf"))'
        b'{render({...require("../cloth/leaf")})}</Panel>};'
    )
    assert_scan({"fold/a.tsx": source}, reverse, {"fold/a.tsx": [(SHORT, 1)]})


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
    """Each importer lists (target, zero-based quoted copy) in source order."""
    files = {"cloth/leaf.ts": b"export const leaf = 1;", "gilt/blank.ts": b"", **sources}
    policy = compiled(declaration())
    entries, contents = blobs(files)
    if reverse:
        contents.reverse()
    report = scan_layers(COMMIT, TREE, entries, iter(contents), policy)
    coverage = report["layer_coverage"]
    rows = coverage["files"]
    assert sorted((row["path"], row["blob"]) for row in rows) == sorted(
        (path, oid(data)) for path, data in files.items()
    )
    snapshot = report["scanner_snapshot"]
    scope = snapshot["scope"]
    assert scope["status"] == "conclusive", scope["partial"]
    assert scope["partial"] == []
    findings = snapshot["findings"]
    assert sorted(f["identity"]["source_path"] for f in findings) == sorted(expected)
    by_source = {f["identity"]["source_path"]: f for f in findings}
    for row in rows:
        path = row["path"]
        if path not in expected:
            assert row["edges"] == []
        else:
            assert_importer(files, path, expected[path], row["edges"], by_source[path])

    totals = Counter(target.status for calls in expected.values() for target, _ in calls)
    counts = coverage["edge_counts"]
    assert counts["unresolved"] == 0
    assert sum(counts.values()) == totals.total()
    assert counts[EXPLICIT.status] == totals[EXPLICIT.status]
    assert counts[SHORT.status] == totals[SHORT.status]


def assert_importer(
    files: dict[str, bytes],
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
    assert len(edges) == len(hits) == len(calls)
    ordered = sorted(edges, key=lambda edge: edge["span"]["start_byte"])
    for (target, index), edge, hit in zip(calls, ordered, hits, strict=True):
        span = specifier_span(files[path], target.specifier, occurrence=index)
        assert edge == {
            "kind": "require",
            "span": span,
            "source_layer": layer,
            "target": "path:cloth/leaf.ts",
            "target_blob": oid(files["cloth/leaf.ts"]),
            "target_layer": "cloth",
            "resolution": target.resolution,
            "status": target.status,
            "rule_id": rule,
        }
        assert hit == occurrence(
            commit=COMMIT, tree=TREE, blob=oid(files[path]), span=span, specifier=target.specifier
        )


def pinned_revision(repo: Path, home: Path, parent: str | None = None) -> str:
    """Store a synthetic snapshot in a disposable object database without updating any ref."""
    run_git(repo, ["add", "-A"], home=home)
    tree = git_text(repo, ["write-tree"], home=home)
    stamp = "fixture <fixture@example.invalid> 1000000000 +0000"
    ancestry = f"parent {parent}\n" if parent else ""
    data = f"tree {tree}\n{ancestry}author {stamp}\ncommitter {stamp}\n\nfixture\n".encode()
    result = run_git(
        repo, ["hash-object", "-w", "-t", "commit", "--stdin"], home=home, input_bytes=data
    )
    return result.stdout.decode().strip()


def repository_bytes(repo: Path) -> dict[Path, bytes]:
    return {path.relative_to(repo): path.read_bytes() for path in repo.rglob("*") if path.is_file()}


@pytest.mark.parametrize("valid_pin", [True, False], ids=["findings", "wrong-declaration-pin"])
def test_spread_command_is_read_only(tmp_path: Path, valid_pin: bool) -> None:
    """Findings must reach stdout with exit 0. A bad pin must fail without a report or writes."""
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    marker = tmp_path / "executed"
    # The marker uses a member call, so it contributes no lexical dependency.
    write_files(
        repo,
        {
            "cloth/leaf.ts": f'module.require("fs").writeFileSync({json.dumps(str(marker))}, "x");',
            "gilt/blank.ts": b"",
            "fold/a.ts": b'const sheet = {...(require("../cloth/leaf.ts"))};',
            "sew/b.ts": b'const sheet = {...(require("../cloth/leaf"))};',
        },
    )
    base = pinned_revision(repo, home)
    write_files(repo, {"fold/a.ts": b'const sheet = {...require("../cloth/leaf.ts")};'})
    head = pinned_revision(repo, home, parent=base)
    policy, pin = write_policy(tmp_path / "layers.json", declaration())
    # Re-reading the worktree would hide the direct call in the requested object.
    (repo / "fold/a.ts").write_bytes(b"")
    before = repository_bytes(repo)
    result = subprocess.run(
        [
            sys.executable, "-B", "-P", "-m", "factory_runtime.cli", "arch-layer-scan",
            "--repo", str(repo), "--base", base, "--head", head,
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
    assert repository_bytes(repo) == before
    if not valid_pin:
        assert result.returncode == 2
        assert result.stdout == ""
        assert result.stderr.strip()
        return

    report = parse_report(result)
    assert report["requested"] == {"base": base, "head": head}
    for side, start, end in [("base", 27, 45), ("head", 26, 44)]:
        snapshot = report[side]["scanner_snapshot"]
        assert snapshot["commit"] == report["requested"][side]
        assert snapshot["scope"]["status"] == "conclusive"
        coverage = report[side]["layer_coverage"]
        assert coverage["declaration_sha256"] == pin
        findings = snapshot["findings"]
        assert sorted(
            (finding["identity"]["source_path"], hit["span"]["start_byte"], hit["span"]["end_byte"])
            for finding in findings
            for hit in finding["occurrences"]
        ) == [("fold/a.ts", start, end), ("sew/b.ts", 27, 42)]
        assert sorted(
            (row["path"], edge["resolution"], edge["status"])
            for row in coverage["files"]
            for edge in row["edges"]
        ) == [
            ("fold/a.ts", EXPLICIT.resolution, EXPLICIT.status),
            ("sew/b.ts", SHORT.resolution, SHORT.status),
        ]
        counts = coverage["edge_counts"]
        assert (counts[EXPLICIT.status], counts[SHORT.status], counts["unresolved"]) == (1, 1, 0)
        assert sum(counts.values()) == 2
    # Removing only the grouping parentheses cannot resolve or introduce a dependency.
    assert sorted(
        (d["identity"]["source_path"], d["status"], d["base_occurrences"], d["head_occurrences"])
        for d in report["differential"]
    ) == [("fold/a.ts", "inherited", 1, 1), ("sew/b.ts", "inherited", 1, 1)]
