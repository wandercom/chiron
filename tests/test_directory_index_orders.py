"""U-chiron-1741-1: directory spelling must preserve source-specific evidence.

Expected classifications follow docs/ARCH-SCAN.md and docs/ARCH-LAYER-SCAN.md.
"""

import hashlib
import json
from random import Random

import pytest

from factory_core.arch_diff import compare
from factory_core.arch_layers import compare_layers, compile_layer_policy, scan_layers
from factory_core.arch_policy import parse_policy
from factory_core.arch_scan import scan
from tests.arch_scan_support import assert_summary_counts, specifier_span
from tests.test_independent_arch_layers import blobs, oid, parse


def policies(prefix):
    parents = [prefix + name for name in ("lift.ts", "drop.ts")]
    effects = [prefix + "index.ts"]
    raw = json.dumps({
        "schema": "factory-arch-policy/2", "revision": "r1",
        "rules": [{"id": "boundary", "kind": "forbidden-dependency",
                   "from": parents, "to": effects, "to_packages": ["parcel-kit"]}],
        "functional_core": {"rule_id": "boundary", "shell": ["pause.ts"]},
    }).encode()
    policy = {**parse_policy(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    layers = compile_layer_policy(parse({
        "schema": "factory-layer-direction/1", "revision": "r1",
        "layers": [{"id": "effect", "paths": effects},
                   {"id": "core", "paths": parents + ["pause.ts"]}],
    }))
    return policy, layers


def report(before, after, prefix, rng, layered):
    policy, layers = policies(prefix)
    snapshots, inventories = {}, {}
    scanner, settings = (scan_layers, layers) if layered else (scan, policy)
    for label, files in (("base", before), ("head", after)):
        paths = list(files)
        rng.shuffle(paths)
        entries, contents = blobs({path: files[path] for path in paths})
        rng.shuffle(contents)
        inventories[label] = {path: item[0] for path, item in entries.items()}
        args = oid(label), oid(json.dumps(inventories[label], sort_keys=True)), entries
        snapshots[label] = scanner(*args, iter(contents), settings)
    if layered:
        return compare_layers(snapshots["base"], snapshots["head"], inventories, layers)
    return {**snapshots, **compare(snapshots, inventories, policy["rules"], False)}


def source(spec):
    return f'import "{spec}";\n'.encode()


def fixture(prefix):
    files = {
        prefix + "lift.ts": source("./index.ts"),
        prefix + "drop.ts": source("./index.ts"),
        prefix + "index.ts": b"// effect\n",
        "pause.ts": b"// isolated\n",
    }
    if prefix:
        files["pkg.ts"] = b"// sibling\n"
    return files


def repeated(before, after, prefix, seed, layered):
    first = report(before, after, prefix, Random(seed), layered)
    assert report(before, after, prefix, Random(seed), layered) == first
    assert report(before, after, prefix, Random(seed + 10), layered) == first
    return first


def check_diff(report, rule, expected):
    assert_summary_counts(report)
    actual = []
    for row in report["differential"]:
        identity = row["identity"]
        assert identity["rule_id"] == rule
        assert identity["edge_kind"] == "import"
        actual.append((identity["source_path"], identity["target"], row["status"],
                       row["base_occurrences"], row["head_occurrences"]))
    assert sorted(actual) == sorted(expected)


def check_edges(coverage, expected):
    counts = dict.fromkeys(coverage["edge_counts"], 0)
    actual = {}
    for item in coverage["files"]:
        if item["edges"]:
            edge, = item["edges"]
            actual[item["path"]] = edge
    assert set(actual) == set(expected)
    for path, (spec, target, status, resolution) in expected.items():
        counts[status] += 1
        edge = actual[path]
        assert edge["kind"] == "import"
        assert edge["span"] == specifier_span(source(spec), spec)
        assert edge["target"] == target
        assert edge["status"] == status
        if resolution:
            assert edge["resolution"] == resolution
            local = target and target.startswith("path:")
            assert edge["target_blob"] == (oid(b"// effect\n") if local else None)
        else:
            assert edge["specifier"] == spec
    assert coverage["edge_counts"] == counts


INDEX = "path:index.ts"
EXACT = ("outward_exact_rule_match", "exact-relative-tree-path")
HEURISTIC = ("outward_heuristic_candidate", "heuristic-relative")


@pytest.mark.parametrize("layered", [False, True], ids=["standalone", "layers"])
@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("spec", [".", "./", "./index"])
@pytest.mark.parametrize("prefix", ["", "pkg/"], ids=["root", "sibling"])
def test_inherited_parents(seed, spec, prefix, layered):
    """One edit must not erase lift, merge it with drop, or select pkg.ts."""
    before = fixture(prefix)
    lift, drop = prefix + "lift.ts", prefix + "drop.ts"
    after = {**before, lift: source(spec)}
    result = repeated(before, after, prefix, seed, layered)
    target = "path:" + prefix + "index.ts"
    expected = [(path, target, "inherited", 1, 1) for path in (lift, drop)]
    check_diff(result, "layer-direction:core:effect" if layered else "boundary", expected)
    for label, spelling in (("base", "./index.ts"), ("head", spec)):
        if layered:
            check_edges(result[label]["layer_coverage"], {
                lift: (spelling, target, *(EXACT if label == "base" else HEURISTIC)),
                drop: ("./index.ts", target, *EXACT),
            })
        else:
            check_edges(result[label]["functional_core"], {
                lift: (spelling, target, "effect_dependency", None),
                drop: ("./index.ts", target, "effect_dependency", None),
            })


@pytest.mark.parametrize("layered", [False, True], ids=["standalone", "layers"])
@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("spec", [".", "./"])
@pytest.mark.parametrize("prefix", ["", "pkg/"])
def test_missing_index(seed, spec, prefix, layered):
    """Neither a symbolic package nor a sibling file can replace a deleted index."""
    before = fixture(prefix)
    lift, drop = prefix + "lift.ts", prefix + "drop.ts"
    after = {**before, lift: source(spec)}
    del after[prefix + "index.ts"]
    result = repeated(before, after, prefix, seed, layered)
    expected = [(path, "path:" + prefix + "index.ts", "coverage_lost", 1, 0)
                for path in (lift, drop)]
    check_diff(result, "layer-direction:core:effect" if layered else "boundary", expected)
    coverage = result["head"]["layer_coverage" if layered else "functional_core"]
    resolution = "unresolved" if layered else None
    assert coverage["status"] == "partial"
    check_edges(coverage, {
        lift: (spec, None, "unresolved", resolution),
        drop: ("./index.ts", None, "unresolved", resolution),
    })


def test_package_stays_symbolic():
    """A matching local directory must not capture an ordinary package import."""
    files = {**fixture(""), "parcel-kit/index.ts": b"// local\n",
             "lift.ts": source("parcel-kit")}
    plain = repeated(files, files, "", 0, False)
    layered = repeated(files, files, "", 0, True)
    package = "package:parcel-kit"
    drop = ("drop.ts", INDEX, "inherited", 1, 1)
    check_diff(plain, "boundary", [drop, ("lift.ts", package, "inherited", 1, 1)])
    check_diff(layered, "layer-direction:core:effect", [drop])
    check_edges(plain["head"]["functional_core"], {
        "lift.ts": ("parcel-kit", package, "effect_dependency", None),
        "drop.ts": ("./index.ts", INDEX, "effect_dependency", None),
    })
    check_edges(layered["head"]["layer_coverage"], {
        "lift.ts": ("parcel-kit", package, "unknown_target_role", "package-symbolic"),
        "drop.ts": ("./index.ts", INDEX, *EXACT),
    })
