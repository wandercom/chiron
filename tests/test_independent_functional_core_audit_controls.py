"""Post-seal focused controls, supplementary to the blind acceptance suite."""

import pytest

from tests.arch_scan_support import commit_all, differential_by_identity, write_files
from tests.test_independent_functional_core_projection import (
    CORE,
    IMPORT,
    key,
    projection,
    repo_base,
    scan,
)


@pytest.mark.parametrize("specifier,target", [
    ("@fixture/alias", "package:@fixture/alias"),
    ("../shell/run", "path:src/shell/run.ts"),
])
def test_single_undeclared_target_alone_makes_recognized_core_partial(tmp_path, specifier, target):
    repo, home, base = repo_base(tmp_path)
    source = f'import {{ run }} from "{specifier}";\n'
    write_files(repo, {CORE: source})
    head = commit_all(repo, "single undeclared target", home=home)
    result, pin = scan(tmp_path, repo, home, base, head)
    value, files = projection(result["snapshots"]["head"], pin)
    # No unrelated undeclared files or dynamic-parser failure can mask the
    # projection's own classification of this statically parsed unknown edge.
    assert all(r["classification"] != "undeclared" for r in files.values())
    assert result["snapshots"]["head"]["scope"]["status"] == "conclusive"
    assert value["status"] == files[CORE]["status"] == "partial"
    assert len(files[CORE]["edges"]) == 1
    edge = files[CORE]["edges"][0]
    assert edge["target"] == target and edge["status"] == "undeclared_target"


def test_old_effect_is_inherited_and_literal_package_remains_new(tmp_path):
    repo, home, base = repo_base(tmp_path, {CORE: IMPORT})
    source = IMPORT + b'import pg from "pg";\n'
    write_files(repo, {CORE: source})
    head = commit_all(repo, "one new literal dependency", home=home)
    result, pin = scan(tmp_path, repo, home, base, head)
    before, _ = projection(result["snapshots"]["base"], pin)
    after, files = projection(result["snapshots"]["head"], pin)
    diff = differential_by_identity(result)
    assert diff[key()]["status"] == "inherited"
    assert diff[key(target="package:pg")]["status"] == "new"
    assert before["edge_counts"]["effect_dependency"] == 1
    assert after["edge_counts"]["effect_dependency"] == 2
    assert [edge["status"] for edge in files[CORE]["edges"]] == ["effect_dependency"] * 2
