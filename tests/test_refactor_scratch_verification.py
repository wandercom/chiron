"""Portable scratch refusals and qualified execution of one test-authored Python fixture."""

import hashlib
import json
import os
import platform

import pytest

from factory_core.refactor_policy import Refusal
from factory_runtime import cli, refactor_scratch, refactor_verify
from factory_runtime.refactor_checks import _observations
from factory_runtime.refactor_plan import compile_plan
from tests.arch_scan_support import commit_all, git_text, init_repo, tree_id, write_files

_SOURCE = "src/check.py"
_NEIGHBOR = "src/keep.txt"
_NEIGHBOR_DATA = b"ordinary untouched bytes\n"
_HEAD_CODE = (
    b"def check(value):\n"
    b"    if value():\n"
    b"        return True\n"
    b"    else:\n"
    b"        return False\n"
)
_PATCHED_CODE = b"def check(value):\n    return not not (value())\n"
_ENV = "FACTORY_REFACTOR_EXECUTION_SHA256"
_REPO_ID = "scratch-fixture"
_OWNER = "fixture-refactor-owner"
_TEST_OWNER = "fixture-behavior-owner"


def byte_pin(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def object_pin(value):
    return byte_pin(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def invoke(args, capsys):
    code = cli.main(args)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


@pytest.fixture
def fixture(tmp_path, capsys, monkeypatch, request):
    stale_receipt = getattr(request, "param", False)
    monkeypatch.delenv(_ENV, raising=False)
    repo = tmp_path / "fixture-repo"
    home = tmp_path / "git-home"
    home.mkdir()
    init_repo(repo, home=home)
    write_files(repo, {
        _SOURCE: b"def check(value):\n    return False\n", _NEIGHBOR: _NEIGHBOR_DATA,
    })
    base = commit_all(repo, "known before", home=home)
    write_files(repo, {_SOURCE: _HEAD_CODE})
    head = commit_all(repo, "known condition", home=home)
    ref = git_text(repo, ["symbolic-ref", "HEAD"], home=home)
    tree = tree_id(repo, head, home=home)

    # Derive the reference after-tree from independently written known fixture
    # bytes through Git, not by accepting a candidate's predicted tree as authority.
    write_files(repo, {_SOURCE: _PATCHED_CODE})
    git_text(repo, ["add", "--", _SOURCE], home=home)
    after_tree = git_text(repo, ["write-tree"], home=home)
    git_text(repo, ["restore", "--staged", "--worktree", "--", _SOURCE], home=home)

    common = ["--repo", str(repo), "--base", base, "--head", head, "--path", _SOURCE]
    code, advisory, error = invoke(["advisory-scan", *common], capsys)
    assert code == 0 and not error
    candidate, = advisory["patch_candidates"]
    assert candidate["path"] == _SOURCE and candidate["kind"] == "simplify-boolean-return"

    policy = tmp_path / "policy.json"
    policy_raw = json.dumps({
        "schema": "factory-owner-refactor/1", "revision": "fixture", "repo": _REPO_ID,
        "effective_merge_base": base,
        "owners": [{"prefix": "src/", "owner": _OWNER}],
        "refactors": [{"kind": "simplify-boolean-return", "owner": _OWNER,
                       "max_changed_lines": 5, "paths": [_SOURCE]}],
        "architecture": {"schema": "factory-arch-policy/1", "revision": "fixture", "rules": []},
    }).encode()
    policy.write_bytes(policy_raw)
    request = [
        "refactor-candidate", *common, "--repo-id", _REPO_ID, "--ref", ref,
        "--expect-merge-base", base, "--expect-patch", candidate["digest"],
        "--owner-policy", str(policy), "--owner-policy-sha256", byte_pin(policy_raw),
    ]
    code, report, error = invoke(request, capsys)
    assert code == 0 and not error and report["status"] == "plan", (report, error)
    assert "verification" not in report and "patch" not in report
    plan = report["plan"]
    assert report["plan_digest"] == object_pin(plan)
    assert plan["evidence_digest"] == object_pin(report["evidence"])
    assert plan["delta"]["after_tree"] == after_tree and plan["delta"]["path"] == _SOURCE
    assert plan["patch"]["source_sha256"] == byte_pin(_HEAD_CODE)
    assert plan["patch"]["result_sha256"] == byte_pin(_PATCHED_CODE)

    # Only the two already-known fixture byte sequences can execute. The
    # verifier cannot obtain permission from a target-supplied program or recipe.
    behavior = tmp_path / "behavior_fixture.py"
    allowed = repr((byte_pin(_HEAD_CODE), byte_pin(_PATCHED_CODE)))
    behavior.write_text(f"""
import hashlib
import json
import sys
from pathlib import Path

path, challenge = sys.argv[1:]
data = Path(path).read_bytes()
pin = "sha256:" + hashlib.sha256(data).hexdigest()
assert pin in {allowed}
namespace = {{}}
exec(compile(data, path, "exec"), namespace)
def case(value):
    calls = conversions = 0
    class Counted:
        def __bool__(self):
            nonlocal conversions
            conversions += 1
            return value
    def get():
        nonlocal calls
        calls += 1
        return Counted()
    result = namespace["check"](get)
    assert result is value and calls == conversions == 1
    return dict(result=result, calls=calls, truth_conversions=conversions)

observed = dict(truthy=case(True), falsy=case(False))
failure = RuntimeError("synthetic")
calls = 0
def broken():
    global calls
    calls += 1
    raise failure
try:
    namespace["check"](broken)
except RuntimeError as caught:
    assert caught is failure and calls == 1
else:
    raise AssertionError("exception was not propagated")
if {stale_receipt!r} and pin == {byte_pin(_PATCHED_CODE)!r}:
    challenge = "previous-challenge"
print(json.dumps(dict(
    schema="factory-refactor-behavior/1", status="passed", challenge=challenge,
    source_sha256=pin, exception=dict(calls=calls, propagated=True), **observed,
)))
""".lstrip(), encoding="utf-8")
    recipe = tmp_path / "recipe.json"
    recipe_raw = json.dumps({
        "schema": "factory-refactor-recipe/1", "owner": _OWNER, "test_owner": _TEST_OWNER,
        "tests_sha256": byte_pin(behavior.read_bytes()),
        "build": ["python", "-I", "-B", "-S", "-X", "pycache_prefix={cache}",
                  "-m", "py_compile", "{source}"],
        "behavior": ["python", "-I", "-B", "-S", "{tests}", "{source}", "{challenge}"],
    }).encode()
    recipe.write_bytes(recipe_raw)
    directory_pins = [(s.st_dev, s.st_ino) for s in (
        repo.stat(), (repo / ".git").stat(), (repo / ".git/objects").stat(),
    )]
    binding = object_pin(dict(repo=_REPO_ID, ref=ref, root=str(repo), directories=directory_pins))
    assert plan["binding"] == binding
    assert plan["head"] == head and plan["tree"] == tree and plan["ref"] == ref
    grant = object_pin(dict(
        schema="factory-refactor-execution/1", repo=_REPO_ID, ref=ref, binding=binding,
        head=head, tree=tree, after_tree=after_tree, plan_digest=report["plan_digest"],
        recipe_sha256=byte_pin(recipe_raw),
    ))
    verify_args = [
        *request, "--verify-in-scratch", "--expect-plan", report["plan_digest"],
        "--recipe", str(recipe), "--recipe-sha256", byte_pin(recipe_raw),
        "--behavior-tests", str(behavior),
    ]
    return repo, home, head, tree, after_tree, request, verify_args, grant, behavior


def test_refactor_cannot_enter_scratch_with_bad_pins_or_no_grant(fixture, monkeypatch, capsys):
    repo, home, head, tree, _, _, args, grant, behavior = fixture

    def forbid(*args, **kwargs):
        pytest.fail("an invalid request reached scratch")

    monkeypatch.setattr(refactor_verify, "scratch", forbid)
    for bad in ("missing-grant", "other-grant", "stale-plan", "other-tests"):
        attempt = list(args)
        if bad == "other-grant":
            monkeypatch.setenv(_ENV, byte_pin(b"not the fixture grant"))
        elif bad in {"other-tests", "stale-plan"}:
            monkeypatch.setenv(_ENV, grant)
            if bad == "other-tests":
                behavior.write_bytes(behavior.read_bytes() + b"# no longer the pinned file\n")
            else:
                attempt[attempt.index("--expect-plan") + 1] = byte_pin(b"not the fixture plan")
        code, result, error = invoke(attempt, capsys)
        assert code == 2 and result["status"] == "refused" and "patch" not in result
        expected = "stale-plan" if bad == "stale-plan" else "execution-not-authorized"
        assert result["reason"] == expected and expected in error
    assert tree_id(repo, head, home=home) == tree
    assert (repo / _SOURCE).read_bytes() == _HEAD_CODE


@pytest.mark.parametrize("problem", ["none", "changed-neighbor", "stale-ref"])
def test_portable_scratch_measures_exact_bytes_and_checks_ref_before_edit(fixture, problem):
    repo, home, head, tree, after_tree, request, _, _, _ = fixture
    candidate = compile_plan(cli._parser().parse_args(request), {})
    with refactor_scratch.scratch(repo) as root:
        refactor_scratch.materialize(root, candidate)
        assert refactor_scratch.measure(root, candidate.head).tree == tree
        target = root / "source" / _SOURCE
        neighbor = root / "source" / _NEIGHBOR
        assert target.read_bytes() == _HEAD_CODE
        if problem == "stale-ref":
            moved = commit_all(repo, "same tree, advanced local fixture ref", home=home)
            assert moved != head and tree_id(repo, moved, home=home) == tree
            with pytest.raises(Refusal, match="^stale-head$"):
                refactor_scratch.apply_edit(root, candidate)
            assert target.read_bytes() == _HEAD_CODE
        else:
            assert refactor_scratch.apply_edit(root, candidate)["head"] == head
            assert target.read_bytes() == _PATCHED_CODE
            assert neighbor.read_bytes() == _NEIGHBOR_DATA
            if problem == "changed-neighbor":
                neighbor.write_bytes(_NEIGHBOR_DATA.replace(b"ordinary", b"modified"))
                with pytest.raises(Refusal, match="^source-mismatch$"):
                    refactor_scratch.measure(root, candidate.result)
            else:
                assert refactor_scratch.measure(root, candidate.result).tree == after_tree
    assert not root.exists()
    assert (repo / _SOURCE).read_bytes() == _HEAD_CODE
    assert (repo / _NEIGHBOR).read_bytes() == _NEIGHBOR_DATA


def test_behavior_receipt_is_bound_to_fresh_challenge_exact_source_and_boolean_observation():
    challenge, source = "test-owned-challenge", byte_pin(_HEAD_CODE)
    receipt = {
        "schema": "factory-refactor-behavior/1", "status": "passed",
        "challenge": challenge, "source_sha256": source,
        "truthy": {"result": True, "calls": 1, "truth_conversions": 1},
        "falsy": {"result": False, "calls": 1, "truth_conversions": 1},
        "exception": {"calls": 1, "propagated": True},
    }
    assert _observations(json.dumps(receipt), challenge, source) == receipt
    for wrong in (
        {**receipt, "challenge": "already used"},
        {**receipt, "source_sha256": byte_pin(_PATCHED_CODE)},
        {**receipt, "truthy": {**receipt["truthy"], "result": 1}},
        {**receipt, "exception": {"calls": 0, "propagated": True}},
    ):
        with pytest.raises(ValueError, match="missing or inconclusive behavior"):
            _observations(json.dumps(wrong), challenge, source)


def test_unsupported_isolation_has_no_fallback_or_verified_patch(fixture, monkeypatch, capsys):
    _, _, _, _, _, _, args, grant, _ = fixture
    monkeypatch.setenv(_ENV, grant)
    monkeypatch.setattr(platform, "system", lambda: "Unsupported-fixture")
    monkeypatch.setattr(
        refactor_verify, "materialize",
        lambda *args: pytest.fail("source staged without qualified isolation"),
    )
    code, result, error = invoke(args, capsys)
    assert code == 2 and result["status"] == "refused"
    assert result["reason"] == "isolation-unavailable" and "isolation-unavailable" in error
    assert "patch" not in result and "evidence_pin" not in result.get("verification", {})


@pytest.mark.isolation_integration
@pytest.mark.skipif(
    platform.system() != "Darwin" or not os.access("/usr/bin/sandbox-exec", os.X_OK),
    reason="requires the supported macOS Seatbelt executable",
)
@pytest.mark.parametrize(
    ("fixture", "stale_receipt"),
    [(False, False), (True, True)], indirect=["fixture"],
    ids=["verified", "stale-patched-challenge"],
)
def test_refactor_verifies_only_the_two_known_synthetic_sources_under_seatbelt(
    fixture, stale_receipt, monkeypatch, capsys,
):
    repo, home, head, tree, after_tree, _, args, grant, _ = fixture
    monkeypatch.setenv(_ENV, grant)
    code, result, error = invoke(args, capsys)
    assert tree_id(repo, head, home=home) == tree
    assert (repo / _SOURCE).read_bytes() == _HEAD_CODE
    assert not git_text(repo, ["status", "--porcelain"], home=home)
    if stale_receipt:
        assert code == 2 and result["status"] == "refused"
        assert result["reason"] == "verification-unknown" and "verification-unknown" in error
        assert "patch" not in result and "evidence_pin" not in result["verification"]
        checks = result["verification"]["evidence"]["checks"]
        assert checks["baseline"]["behavior"]["status"] == "passed"
        assert checks["patched"]["build"]["status"] == "passed"
        assert checks["patched"]["behavior"]["status"] == "unknown"
        return

    assert code == 0 and not error, (result.get("reason"), error)
    assert result["status"] == "verified-patch"
    assert "+    return not not (value())\n" in result["patch"]
    verification = result["verification"]
    proof = verification["evidence"]
    assert verification["evidence_pin"] == object_pin(proof)
    assert proof["candidate"] == result["plan_digest"]
    assert proof["isolation"]["backend"] == "macos-seatbelt"
    assert all(proof["isolation"][claim] is True for claim in (
        "read_denied", "write_denied", "network_denied",
    ))
    assert proof["initial_head"] == proof["pre_edit_head"] == proof["final_head"]
    assert proof["final_head"]["head"] == head
    assert proof["delta"]["after_tree"] == after_tree and proof["delta"]["path"] == _SOURCE
    assert proof["recheck"]["selected_absent"] is True
    challenges = set()
    for label, pinned in (("baseline", byte_pin(_HEAD_CODE)), ("patched", byte_pin(_PATCHED_CODE))):
        stage = proof["checks"][label]
        assert set(stage) == {"build", "behavior"}
        assert all(check["status"] == "passed" and check["source_sha256"] == pinned
                   for check in stage.values())
        assert stage["build"]["bytecode_sha256"].startswith("sha256:")
        observations = stage["behavior"]["observations"]
        assert observations["truthy"] == {"result": True, "calls": 1, "truth_conversions": 1}
        assert observations["falsy"] == {"result": False, "calls": 1, "truth_conversions": 1}
        assert observations["exception"] == {"propagated": True, "calls": 1}
        challenges.add(observations["challenge"])
    assert len(challenges) == 2
