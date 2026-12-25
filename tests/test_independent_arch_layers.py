"""Blind report-only layer rules, arbitrary source roles, and pinned fixtures."""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

import pytest

from factory_core.arch_layers import (
    compare_layers,
    compile_layer_policy,
    parse_layer_declaration,
    scan_layers,
)
from factory_core.arch_policy import parse_policy
from factory_core.arch_scan import scan


def raw(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def pin(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def declaration(revision: str = "fixture-1") -> dict[str, Any]:
    # Deliberately not company or architecture taxonomy specific.
    return {
        "schema": "factory-layer-direction/1",
        "revision": revision,
        "layers": [
            {"id": "shell", "paths": ["src/drivers/", "src/transport/"]},
            {"id": "logic", "paths": ["src/jobs/", "src/ports/"]},
            {"id": "kernel", "paths": ["src/calc/"]},
        ],
    }


def parse(value: Any) -> dict[str, Any]:
    payload = raw(value)
    return parse_layer_declaration(payload, pin(payload))


def test_pinned_decl_preserves_role_order_and_arbitrary_ids():
    d = declaration()
    assert parse(d) == {**d, "raw": raw(d), "declaration_sha256": pin(raw(d))}
    payload = raw(d)
    with pytest.raises(ValueError):
        parse_layer_declaration(payload, "0" * 64)
    with pytest.raises(ValueError):
        parse_layer_declaration(payload, pin(payload).upper())
    duplicate = payload.replace(b'"revision":"fixture-1"', b'"revision":"fixture-1","revision":"x"')
    assert duplicate != payload
    with pytest.raises(ValueError):
        parse_layer_declaration(duplicate, pin(duplicate))


@pytest.mark.parametrize("bad", [
    "",
    "/src/calc",
    "../src/calc/",
    "src/../calc/",
    "src/./calc",
    "src//calc/",
    "src\\calc/",
    "src/**",
    "src/calc?.ts",
    "src/[calc]",
    "C:/files",
    "src/\x00bad.ts",
])
def test_malformed_path_selector_refuses(bad):
    d = declaration()
    d["layers"][0]["paths"] = [bad]
    with pytest.raises(ValueError):
        parse(d)


@pytest.mark.parametrize("paths", [
    ["src/calc/"],
    ["src/calc/file.ts"],
    ["src/"],
    ["src/calc/nested/"],
    ["src/drivers/", "src/drivers/"],
])
def test_overlapping_roles_or_duplicates_refuse(paths):
    d = declaration()
    d["layers"][0]["paths"] = paths
    with pytest.raises(ValueError):
        parse(d)


def test_prefix_boundary_distinct_not_substring_role():
    d = declaration()
    d["layers"][0]["paths"] = ["src/calc-other/"]
    assert parse(d) == {**d, "raw": raw(d), "declaration_sha256": pin(raw(d))}


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(schema="factory-layer-direction/2"),
    lambda d: d.update(revision=""),
    lambda d: d.update(extra=True),
    lambda d: d.update(layers=[]),
    lambda d: d.update(layers=d["layers"][:1]),
    lambda d: d["layers"][0].update(id=d["layers"][2]["id"]),
    lambda d: d["layers"][0].update(id="a/b"),
    lambda d: d["layers"][0].update(id="a" * 65),
    lambda d: d["layers"][0].update(paths=[]),
    lambda d: d["layers"][0].update(paths=["other/" + str(i) for i in range(257)]),
    lambda d: d["layers"][0].update(kind="fake-inference"),
])
def test_closed_decl_and_bounded_role_records(mutate):
    d = copy.deepcopy(declaration())
    mutate(d)
    with pytest.raises(ValueError):
        parse(d)


def oid(label: str | bytes) -> str:
    contents = label.encode() if isinstance(label, str) else label
    return hashlib.sha1(contents).hexdigest()


def blobs(files: dict[str, bytes | tuple[str, int | None]]):
    """Synthetic immutable ID inventory; no actual Git repository or target execution."""
    entries = {}
    contents = {}
    for path, item in files.items():
        if isinstance(item, bytes):
            digest = oid(item)
            entries[path] = (digest, len(item))
            if path.endswith((".ts", ".tsx", ".mts", ".cts")) and len(item) <= 1048576:
                contents[digest] = item
        else:
            entries[path] = item
    return entries, list(contents.items())


OUTER = "src/drivers/store.ts"
PORT = "src/ports/contracts.ts"
JOB = "src/jobs/use.ts"
INNER = "src/calc/math.ts"
TYPE = b'import type { Row } from "../drivers/store.ts";\n'
VALUE = b'import { Row } from "../drivers/store.ts";\n'
PORT_EDGE = b'import type { Gateway } from "../ports/contracts.ts";\n'
INNER_EDGE = b'import { add } from "../calc/math.ts";\n'


def basic_files() -> dict[str, bytes | tuple[str, int | None]]:
    return {
        OUTER: b'export type Row = string;\n',
        PORT: b'export interface Gateway { read(): string }\n',
        INNER: b'export const add = 1;\n',
        JOB: TYPE + PORT_EDGE + INNER_EDGE,
    }


def compiled(d=None):
    return compile_layer_policy(parse(declaration() if d is None else d))


def snapshot(label, files, policy):
    entries, contents = blobs(files)
    return scan_layers(
        oid("commit-" + label), oid("tree-" + label), entries, iter(contents), policy
    )


def coverage(s):
    return s["layer_coverage"]


def rows(s, path):
    return next(r["edges"] for r in coverage(s)["files"] if r["path"] == path)


def comparison(before, after, policy, **kwargs):
    left = snapshot("base", before, policy)
    right = snapshot("head", after, policy)
    inventories = {
        "base": {k: v[0] for k, v in blobs(before)[0].items()},
        "head": {k: v[0] for k, v in blobs(after)[0].items()},
    }
    return compare_layers(left, right, inventories, policy, **kwargs)


def row(result, source=JOB, target="path:" + OUTER, kind="import"):
    return next(
        r for r in result["differential"]
        if r["identity"]["source_path"] == source
        and r["identity"]["target"] == target
        and r["identity"]["edge_kind"] == kind
    )


def classification(result, diff):
    return next(r["classification"] for r in result["layer_review"]
                if r["identity"] == diff["identity"])


def test_compiles_existing_policy_canonical_rules_no_company_names():
    p = compiled()
    assert set(p) == {"declaration", "policy", "policy_bytes", "policy_sha256",
                      "declaration_sha256", "rule_map"}
    assert p["declaration_sha256"] == pin(raw(declaration()))
    ids = ["layer-direction:kernel:logic", "layer-direction:kernel:shell",
           "layer-direction:logic:shell"]
    assert [r["id"] for r in p["policy"]["rules"]] == ids
    assert p["policy"]["sha256"] == p["policy_sha256"] == pin(p["policy_bytes"])
    public = parse_policy(p["policy_bytes"])
    assert p["policy_bytes"] == raw(public)
    assert public == {k: v for k, v in p["policy"].items() if k != "sha256"}
    assert public["schema"] == "factory-arch-policy/1"
    assert public["revision"] == "fixture-1"
    assert p["rule_map"] == {
        ids[0]: {"source_layer": "kernel", "target_layer": "logic"},
        ids[1]: {"source_layer": "kernel", "target_layer": "shell"},
        ids[2]: {"source_layer": "logic", "target_layer": "shell"},
    }
    for r in public["rules"]:
        assert r["kind"] == "forbidden-dependency"
        assert not r.get("to_packages")
    assert public["rules"][2]["from"] == ["src/jobs/", "src/ports/"]
    assert public["rules"][2]["to"] == ["src/drivers/", "src/transport/"]
    later = compiled(declaration("fixture-2"))
    assert later["policy_sha256"] != p["policy_sha256"]
    assert list(later["rule_map"]) == list(p["rule_map"])
    altered = parse(declaration())
    altered["layers"][0]["paths"].append("untrusted/")
    with pytest.raises(ValueError):
        compile_layer_policy(altered)


def test_observes_type_value_port_same_and_inward_exact_single_v1_scanner(monkeypatch):
    from factory_core import arch_scan

    p = compiled()
    files = basic_files()
    files[JOB] = (
        TYPE + VALUE
        + b'export type { Row } from "../drivers/store.ts";\n'
        + PORT_EDGE + INNER_EDGE
        + b'// import type { Fake } from "../drivers/fake.ts"\n'
        + b'const message = \'import { Fake } from "../drivers/fake.ts"\';\n'
    )
    entries, contents = blobs(files)
    expected = scan(oid("commit-base"), oid("tree-base"), entries, iter(contents), p["policy"])
    calls = []
    actual_scan = arch_scan.scan

    def observed(*args, **kwargs):
        calls.append(kwargs.get("observe"))
        assert callable(kwargs.get("observe"))
        return actual_scan(*args, **kwargs)

    # Support either existing scanner module reference or direct function import.
    import factory_core.arch_layers as wrapper

    for k, v in list(vars(wrapper).items()):
        if v is actual_scan:
            monkeypatch.setattr(wrapper, k, observed)
    monkeypatch.setattr(arch_scan, "scan", observed)
    r = snapshot("base", files, p)
    assert len(calls) == 1
    assert r["scanner_snapshot"] == expected
    assert r["layer_coverage"]["schema"] == "factory-layer-coverage/1"
    assert r["layer_coverage"]["status"] == "static-only"
    assert r["layer_coverage"]["edge_counts"]["outward_exact_rule_match"] == 3
    assert r["layer_coverage"]["edge_counts"]["inward_or_same_observed"] == 2
    assert r["layer_coverage"]["file_counts"] == {
        "declared": 4, "undeclared": 0, "partial": 0, "static_only": 4
    }
    assert set(r) == {"scanner_snapshot", "layer_coverage"}
    edge_list = rows(r, JOB)
    assert len(edge_list) == 5
    outward = [e for e in edge_list if e["status"] == "outward_exact_rule_match"]
    assert sorted(e["kind"] for e in outward) == ["export-from", "import", "import"]
    for e in outward:
        assert e["rule_id"] == "layer-direction:logic:shell"
        assert e["target"] == "path:" + OUTER
        assert e["target_blob"] == entries[OUTER][0]
        assert e["source_layer"] == "logic" and e["target_layer"] == "shell"
        assert e["resolution"] == "exact-relative-tree-path"
        assert set(e) == {"kind", "span", "target", "target_blob", "source_layer",
                          "target_layer", "resolution", "status", "rule_id"}
        assert files[JOB][e["span"]["start_byte"]:e["span"]["end_byte"]] == (
            b'"../drivers/store.ts"'
        )
    assert len(expected["findings"]) == 2
    import_findings = [f for f in expected["findings"] if f["identity"]["edge_kind"] == "import"]
    assert len(import_findings) == 1 and len(import_findings[0]["occurrences"]) == 2
    assert coverage(r)["commit"] == expected["commit"]
    assert coverage(r)["tree"] == expected["tree"]
    assert coverage(r)["declaration_sha256"] == p["declaration_sha256"]
    assert coverage(r)["inventory_sha256"] == pin(raw({k: v[0] for k, v in entries.items()}))


def test_unknown_alias_package_dynamic_external_heuristic_and_opaque_coverage():
    p = compiled()
    files = basic_files()
    files.update({
        JOB: (
            b'import type { Row } from "../drivers/store";\n'
            b'import { add } from "../calc/math";\n'
            b'import { opaque } from "../../unclassified/helper.ts";\n'
            b'import { alias } from "@internal/driver";\n'
            b'import fs from "node:fs";\n'
            b'import { absent } from "../drivers/not-present.ts";\n'
            b'const mod = import(someDynamicPath);\n'
        ),
        "unclassified/helper.ts": b'import type { Row } from "../src/drivers/store.ts";\n',
        "src/jobs/undecodable.ts": b'\xff',
        "src/jobs/notregular.ts": (oid("opaque"), None),
        "src/jobs/oversized.ts": (oid("oversized"), 1048577),
        "src/jobs/unsupported.py": b'import storage\n',
    })
    r = snapshot("unknowns", files, p)
    cov = coverage(r)
    assert cov["status"] == "partial"
    assert cov["outside_typescript_files"] == 1
    assert cov["file_counts"]["undeclared"] == 1
    assert cov["edge_counts"]["outward_heuristic_candidate"] == 1
    assert cov["edge_counts"]["heuristic_candidate"] == 1
    assert cov["edge_counts"]["unknown_target_role"] == 3
    assert cov["edge_counts"]["unresolved"] >= 2
    assert cov["edge_counts"]["unknown_source_role"] == 1
    assert cov["edge_counts"]["outward_exact_rule_match"] == 0
    assert cov["edge_counts"]["inward_or_same_observed"] == 0
    assert {f["path"] for f in cov["files"]} == set(files) - {"src/jobs/unsupported.py"}
    reasons = {i["reason"] for i in cov["partial"]}
    assert {"not-regular", "too-large", "undecodable"} <= reasons
    assert {e["resolution"] for e in rows(r, JOB)} == {
        "exact-relative-tree-path", "heuristic-relative", "package-symbolic", "unresolved"
    }
    assert all(f["status"] == "partial" for f in cov["files"]
               if f["path"] == JOB or f["path"].startswith("unclassified/"))
    assert len(r["scanner_snapshot"]["findings"]) == 1
    assert r["scanner_snapshot"]["findings"][0]["identity"]["target"] == "path:" + OUTER


def test_reject_missing_duplicate_unexpected_and_wrong_size_blob_without_false_clean():
    p = compiled()
    entries, contents = blobs(basic_files())
    for wrong in (
        contents[1:],
        contents + [contents[0]],
        contents + [("unrequested-blob", b"arbitrary")],
        [(contents[0][0], b"wrong length")] + contents[1:],
    ):
        with pytest.raises(ValueError):
            scan_layers(oid("c"), oid("t"), entries, iter(wrong), p)
    tampered = copy.deepcopy(p)
    tampered["policy"]["rules"] = []
    with pytest.raises(ValueError):
        scan_layers(oid("c"), oid("t"), entries, iter(contents), tampered)
    with pytest.raises(ValueError):
        scan_layers(oid("c"), oid("t"), {**entries, "../illegal.ts": (oid("bad"), 0)},
                    iter(contents), p)


def test_type_value_and_whitespace_inherited_then_worsened_count():
    p = compiled()
    before = basic_files()
    after = {**before, JOB: b"\n" + VALUE + PORT_EDGE + INNER_EDGE}
    inherited = comparison(before, after, p)
    r = row(inherited)
    assert r["status"] == "inherited" and classification(inherited, r) == "not_new"
    assert r["base_occurrences"] == r["head_occurrences"] == 1
    after[JOB] = TYPE + VALUE + PORT_EDGE + INNER_EDGE
    worsened = comparison(before, after, p)
    r = row(worsened)
    assert r["status"] == "worsened" and classification(worsened, r) == "new_exact_rule_match"
    assert r["base_occurrences"] == 1 and r["head_occurrences"] == 2


def test_new_resolved_and_partial_coverage_loss_not_clean_or_verified_new():
    p = compiled()
    complete = basic_files()
    clean = {**complete, JOB: PORT_EDGE + INNER_EDGE}
    fresh = comparison(clean, complete, p)
    r = row(fresh)
    assert r["status"] == "new" and classification(fresh, r) == "new_exact_rule_match"
    repaired = comparison(complete, clean, p)
    r = row(repaired)
    assert r["status"] == "resolved" and classification(repaired, r) == "not_new"
    gap = {**clean, JOB: b'import("unknown" + x);\n'}
    ambiguous_repair = comparison(complete, gap, p)
    r = row(ambiguous_repair)
    assert r["status"] == "coverage_lost"
    assert classification(ambiguous_repair, r) != "new_exact_rule_match"
    base_gap = comparison(gap, complete, p)
    r = row(base_gap)
    assert r["status"] == "coverage_lost"
    assert classification(base_gap, r) != "new_exact_rule_match"
    heuristic = comparison(clean, {**clean, JOB: b'import { Row } from "../drivers/store";'}, p)
    r = row(heuristic)
    assert classification(heuristic, r) == "candidate_only"


def test_same_blob_relocation_between_roles_reports_scope_transition():
    p = compiled()
    common = {OUTER: b"export type Row = string;"}
    # A relative specifier remains valid when moving between equally deep roles.
    old = "src/transport/moved.ts"
    new = "src/jobs/moved.ts"
    text = TYPE
    left = {**common, old: text}
    right = {**common, new: text}
    result = comparison(left, right, p)
    r = row(result, source=new)
    assert classification(result, r) == "scope_transition"
    assert classification(result, r) != "new_exact_rule_match"


def test_policy_only_introduction_retirement_no_code_change_and_mixed_pin_refused():
    first = compiled()
    changed = declaration("fixture-2")
    # Swapping outer and middle roles removes the prior outward direction.
    changed["layers"][0], changed["layers"][1] = changed["layers"][1], changed["layers"][0]
    second = compiled(changed)
    files = basic_files()
    a = snapshot("same", files, first)
    b = snapshot("same", files, second)
    inventory = {k: v[0] for k, v in blobs(files)[0].items()}
    inventories = {"base": inventory, "head": inventory.copy()}
    result = compare_layers(a, b, inventories, first, head_compiled=second, policy_only=True)
    assert result["mode"] == "policy-only"
    statuses = {r["status"] for r in result["differential"]}
    assert "policy_retired" in statuses
    assert all(r["classification"] == "policy_change_only" for r in result["layer_review"])
    assert result["base"] == a and result["head"] == b
    with pytest.raises(ValueError):
        compare_layers(a, b, inventories, first)
    changed_head = snapshot("different", files, second)
    with pytest.raises(ValueError):
        compare_layers(a, changed_head, inventories, first, head_compiled=second, policy_only=True)
    with pytest.raises(ValueError):
        compare_layers(a, a, inventories, first, head_compiled=first, policy_only=True)


def test_inventory_binds_outside_language_opaque_object_and_rejects_missing_or_changed():
    p = compiled()
    files = {**basic_files(), "docs/readme.md": b"unrelated outside-language file"}
    before = snapshot("base", files, p)
    after = snapshot("head", files, p)
    invent = {k: v[0] for k, v in blobs(files)[0].items()}
    expected = pin(raw(invent))
    assert coverage(before)["inventory_sha256"] == expected
    assert coverage(after)["inventory_sha256"] == expected
    result = compare_layers(before, after, {"base": invent, "head": invent.copy()}, p)
    assert result["base"] == before and result["head"] == after
    for change in ("missing", "replaced", "added"):
        wrong = invent.copy()
        if change == "missing":
            wrong.pop("docs/readme.md")
        elif change == "replaced":
            wrong["docs/readme.md"] = oid("different contents")
        else:
            wrong["docs/new.md"] = oid("new")
        with pytest.raises(ValueError):
            compare_layers(before, after, {"base": invent, "head": wrong}, p)
