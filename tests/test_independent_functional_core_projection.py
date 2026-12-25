"""Independent declared dependency coverage; does not assert behavioral purity."""

from __future__ import annotations

import copy

import pytest

from tests.arch_scan_support import (
    assert_refusal,
    blob_id,
    commit_all,
    differential_by_identity,
    findings_by_identity,
    identity,
    identity_key,
    init_repo,
    parse_report,
    run_scan,
    specifier_span,
    tree_id,
    write_files,
    write_policy,
)

CORE = "src/core/decision.ts"
SHELL = "src/shell/run.ts"
EFFECT = "src/effect/store.ts"
OTHER = "src/other/unknown.ts"
RULE = "functional-core-no-effect"
IMPORT = b'import { persist as save } from "../effect/store";\nexport const action = save;\n'


def policy():
    return {
        "schema": "factory-arch-policy/2",
        "revision": "synthetic-functional-core-v1",
        "rules": [
            {"id": RULE, "kind": "forbidden-dependency", "from": ["src/core/"],
             "to": ["src/effect/"], "to_packages": ["pg"]}
        ],
        "functional_core": {"rule_id": RULE, "shell": ["src/shell/"]},
    }


def repo_base(tmp_path, files=None):
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    init_repo(repo, home=home)
    base_files = {
        CORE: "export const decide = (input: number) => input + 1;\n",
        SHELL: "export const start = 0;\n",
        EFFECT: "export const persist = (value: number) => value;\n",
    }
    base_files.update(files or {})
    write_files(repo, base_files)
    base = commit_all(repo, "base", home=home)
    return repo, home, base


def scan(tmp_path, repo, home, base, head, settings=None):
    path, pin = write_policy(tmp_path / "policy.json", settings or policy())
    proc = run_scan(repo=repo, home=home, base=base, head=head,
                    policy=path, policy_sha256=pin)
    result = parse_report(proc)
    return result, pin


def key(path=CORE, target="path:src/effect/store.ts", kind="import"):
    return identity_key(identity(source_path=path, target=target, edge_kind=kind, rule_id=RULE))


def test_exact_pinned_dependency_is_introduced_only_from_declared_core(tmp_path):
    repo, home, base = repo_base(tmp_path)
    write_files(repo, {CORE: IMPORT, SHELL: IMPORT})
    head = commit_all(repo, "same edge syntax in two roles", home=home)
    # Uncommitted working-tree rewrite and proposed policy cannot self-authorize.
    write_files(repo, {CORE: "export const clean = 1;\n",
                       "self-authorize.json": '{"schema":"fixture"}'})
    result, pin = scan(tmp_path, repo, home, base, head)
    snapshots = result["snapshots"]
    for name, commit in (("base", base), ("head", head)):
        assert snapshots[name]["commit"] == commit
        assert snapshots[name]["tree"] == tree_id(repo, commit, home=home)
        assert snapshots[name]["policy"]["sha256"] == pin
        assert snapshots[name]["policy"]["revision"] == policy()["revision"]
    assert not findings_by_identity(snapshots["base"])
    findings = findings_by_identity(snapshots["head"])
    assert set(findings) == {key()}
    (actual,) = findings[key()]["occurrences"]
    assert actual["commit"] == head
    assert actual["tree"] == tree_id(repo, head, home=home)
    assert actual["blob"] == blob_id(repo, head, CORE, home=home)
    assert actual["span"] == specifier_span(IMPORT, "../effect/store")
    assert actual["specifier"] == "../effect/store"
    assert differential_by_identity(result)[key()]["status"] == "new"


def test_core_positive_becomes_unknown_when_literal_edge_not_resolvable(tmp_path):
    repo, home, base = repo_base(tmp_path, {CORE: IMPORT})
    write_files(repo, {CORE: 'const spec = "../effect/store";\nimport(spec);\n'})
    head = commit_all(repo, "dynamic dependency", home=home)
    result, _ = scan(tmp_path, repo, home, base, head)
    assert differential_by_identity(result)[key()]["status"] == "coverage_lost"
    scope = result["snapshots"]["head"]["scope"]
    assert scope["status"] == "partial"
    assert any(item["path"] == CORE for item in scope["partial"])


def test_comments_and_injected_pure_collaborator_do_not_invent_effect_dependency(tmp_path):
    repo, home, base = repo_base(tmp_path)
    source = (
        '// import pg from "pg";\n'
        'const text = "import pg";\n'
        "export const decide = (save: (n: number) => number, n: number) => save(n);\n"
    )
    write_files(repo, {CORE: source})
    head = commit_all(repo, "pure injected collaborator", home=home)
    result, _ = scan(tmp_path, repo, home, base, head)
    assert not findings_by_identity(result["snapshots"]["head"])


@pytest.mark.parametrize("change", ["unknown-rule", "bad-shell", "extra", "missing"])
def test_v2_policy_schema_closed_and_exact(tmp_path, change):
    repo, home, base = repo_base(tmp_path)
    data = copy.deepcopy(policy())
    if change == "unknown-rule":
        data["functional_core"]["rule_id"] = "unknown"
    elif change == "bad-shell":
        data["functional_core"]["shell"] = ["src/*/"]
    elif change == "extra":
        data["functional_core"]["exclude"] = ["src/core/"]
    else:
        del data["functional_core"]["shell"]
    path, pin = write_policy(tmp_path / "policy.json", data)
    proc = run_scan(repo=repo, home=home, base=base, head=base,
                    policy=path, policy_sha256=pin)
    assert_refusal(proc, "policy-malformed")


def test_v1_remains_without_v2_projection(tmp_path):
    repo, home, base = repo_base(tmp_path, {CORE: IMPORT})
    v1 = policy()
    v1["schema"] = "factory-arch-policy/1"
    del v1["functional_core"]
    result, _ = scan(tmp_path, repo, home, base, base, v1)
    assert "functional_core" not in result
    assert all("functional_core" not in snapshot for snapshot in result["snapshots"].values())
    assert set(findings_by_identity(result["snapshots"]["head"])) == {key()}


def projection(snapshot, pin):
    value = snapshot["functional_core"]
    assert set(value) == {
        "schema", "rule_id", "policy", "status", "outside_typescript_files", "files",
        "edge_counts",
    }
    assert value["schema"] == "factory-functional-core-evidence/1"
    assert value["rule_id"] == RULE
    assert value["policy"] == {"sha256": pin, "revision": policy()["revision"]}
    assert value["status"] in {"partial", "static-only"}
    assert type(value["outside_typescript_files"]) is int
    assert [r["path"] for r in value["files"]] == sorted(r["path"] for r in value["files"])
    counts = dict.fromkeys(("effect_dependency", "declared_core", "undeclared_target",
                           "unresolved", "ambiguous_source"), 0)
    for row in value["files"]:
        assert set(row) == {"path", "blob", "classification", "status", "edges"}
        for edge in row["edges"]:
            assert set(edge) == {"kind", "specifier", "target", "span", "status"}
            counts[edge["status"]] += 1
    assert value["edge_counts"] == counts
    return value, {r["path"]: r for r in value["files"]}


def test_projection_is_static_only_for_declared_direct_edges_and_noncore_shell(tmp_path):
    helper = "src/core/helper.ts"
    repo, home, base = repo_base(tmp_path, {helper: "export const calculate = 1;\n"})
    source = b'import { calculate } from "./helper";\n' + IMPORT
    write_files(repo, {CORE: source, SHELL: IMPORT, "readme.md": "# fixture only\n"})
    head = commit_all(repo, "roles and exact edge evidence", home=home)
    result, pin = scan(tmp_path, repo, home, base, head)
    before, _ = projection(result["snapshots"]["base"], pin)
    after, files = projection(result["snapshots"]["head"], pin)
    assert before["status"] == after["status"] == "static-only"
    assert after["outside_typescript_files"] == 1
    assert set(files) == {CORE, SHELL, EFFECT, helper}
    for path, role, status in (
        (CORE, "core", "static-only"), (helper, "core", "static-only"),
        (SHELL, "shell", "not-core"), (EFFECT, "effect", "not-core"),
    ):
        assert files[path]["classification"] == role
        assert files[path]["status"] == status
        assert files[path]["blob"] == blob_id(repo, head, path, home=home)
    assert files[SHELL]["edges"] == files[EFFECT]["edges"] == []
    assert files[CORE]["edges"] == [
        {"kind": "import", "specifier": "./helper", "target": "path:src/core/helper.ts",
         "span": specifier_span(source, "./helper"), "status": "declared_core"},
        {"kind": "import", "specifier": "../effect/store", "target": "path:src/effect/store.ts",
         "span": specifier_span(source, "../effect/store"), "status": "effect_dependency"},
    ]
    assert set(findings_by_identity(result["snapshots"]["head"])) == {key()}


def test_unclassified_and_dynamic_edges_visible_not_clean(tmp_path):
    repo, home, base = repo_base(tmp_path)
    source = (
        b'import { unknown } from "../other/unknown";\n'
        b'import { helper } from "@fixture/alias";\n'
        b'import { missing } from "./missing";\n'
        b'const spec = "./whatever";\nimport(spec);\n'
    )
    write_files(repo, {CORE: source, OTHER: "export const unknown = 1;\n"})
    head = commit_all(repo, "unsupported/undeclared edges", home=home)
    result, pin = scan(tmp_path, repo, home, base, head)
    after, files = projection(result["snapshots"]["head"], pin)
    assert after["status"] == "partial"
    assert files[OTHER]["classification"] == "undeclared"
    assert files[OTHER]["status"] == "partial"
    assert files[CORE]["status"] == "partial"
    edges = files[CORE]["edges"]
    assert len(edges) == 4
    assert edges[0]["status"] == "undeclared_target"
    assert edges[0]["target"] == "path:src/other/unknown.ts"
    assert edges[1]["status"] == "undeclared_target"
    assert edges[1]["target"] == "package:@fixture/alias"
    assert edges[2]["status"] == "unresolved" and edges[2]["target"] is None
    assert edges[3]["status"] == "unresolved" and edges[3]["specifier"] is None
    assert not findings_by_identity(result["snapshots"]["head"])


@pytest.mark.parametrize("overlap", ["core-shell", "core-effect", "shell-effect"])
def test_overlapping_declarations_always_partial(tmp_path, overlap):
    repo, home, base = repo_base(tmp_path, {CORE: IMPORT, SHELL: IMPORT})
    settings = policy()
    if overlap == "core-shell":
        settings["functional_core"]["shell"].append("src/core/")
        selected = CORE
    elif overlap == "core-effect":
        settings["rules"][0]["to"].append("src/core/")
        selected = CORE
    else:
        settings["rules"][0]["to"].append("src/shell/")
        selected = SHELL
    result, pin = scan(tmp_path, repo, home, base, base, settings)
    value, files = projection(result["snapshots"]["head"], pin)
    assert value["status"] == "partial"
    assert files[selected]["status"] == "partial"
    if overlap == "shell-effect":
        assert files[selected]["classification"] == "shell-effect"
        assert files[selected]["edges"] == []
    else:
        assert files[selected]["classification"] == "ambiguous"
        assert len(files[selected]["edges"]) == 1
        assert files[selected]["edges"][0]["status"] == "ambiguous_source"


def test_noncore_parser_failure_remains_partial(tmp_path):
    repo, home, base = repo_base(tmp_path)
    write_files(repo, {SHELL: b"\xff\xfe"})
    head = commit_all(repo, "unsupported shell bytes", home=home)
    result, pin = scan(tmp_path, repo, home, base, head)
    after, files = projection(result["snapshots"]["head"], pin)
    assert after["status"] == "partial"
    assert files[SHELL]["classification"] == "shell"
    assert files[SHELL]["status"] == "partial"
    assert not files[SHELL]["edges"]


def test_policy_digest_mismatch_still_refuses(tmp_path):
    repo, home, base = repo_base(tmp_path)
    path, pin = write_policy(tmp_path / "policy.json", policy())
    path.write_bytes(path.read_bytes() + b" ")
    proc = run_scan(repo=repo, home=home, base=base, head=base,
                    policy=path, policy_sha256=pin)
    assert_refusal(proc, "policy-digest-mismatch")
