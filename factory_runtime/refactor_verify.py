"""A verified patch requires four observed successes and two fresh scanner receipts."""

import argparse
from collections import Counter
from dataclasses import asdict
from typing import Any

from factory_core.manifest import digest_bytes, digest_obj
from factory_core.refactor_policy import Refusal
from factory_runtime.ci_evidence import retain_ci_output, verify_retained_ci_output
from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.isolation import IsolationError, IsolationQualification
from factory_runtime.refactor_checks import authorize, run_checks
from factory_runtime.refactor_isolation import LIMITS, ScratchPython
from factory_runtime.refactor_objects import inventory_digest, read_head
from factory_runtime.refactor_plan import Candidate, compile_plan, toolchain
from factory_runtime.refactor_scan import advisory, architecture, receipt, require_coverage
from factory_runtime.refactor_scratch import apply_edit, materialize, measure, scratch
from factory_runtime.runner import RunnerError


def _rescan(
    candidate: Candidate, measured: ObjectSnapshot, original: dict[str, Any]
) -> dict[str, Any]:
    """A changed commit or blob alone changes every patch ID. Compare the actual anchors."""
    plan, patch = candidate.plan, candidate.patch
    base = candidate.base
    try:
        before = advisory(candidate.repo, plan["base"], plan["paths"], base, candidate.head)
        after = advisory(candidate.repo, plan["base"], plan["paths"], base, measured)
        arch = architecture(plan["base"], base, measured, candidate.policy, tuple(plan["paths"]))
        require_coverage(arch)
    except (ValueError, RuntimeError) as exc:
        raise Refusal("recheck-failed") from exc
    span = patch["span"]
    shift = len(candidate.replacement) - (span["end_byte"] - span["start_byte"])

    def anchor(row: dict[str, Any], *, translate: bool) -> tuple[str, int, str]:
        start = row["span"]["start_byte"]
        if translate and row["path"] == patch["path"] and start >= span["end_byte"]:
            start += shift
        return row["path"], start, row["span_sha256"]

    expected = Counter(
        anchor(row, translate=True)
        for row in before["patch_candidates"]
        if row["digest"] != patch["digest"]
    )
    observed = Counter(anchor(row, translate=False) for row in after["patch_candidates"])
    old_arch = original["architecture"]
    new_arch = arch["architecture"]
    if (
        receipt(before) != original["advisory"]
        or old_arch["scanner"] != new_arch["scanner"]
        or old_arch["summary"] != new_arch["summary"]
        or old_arch["snapshots"]["base"] != new_arch["snapshots"]["base"]
        or any(
            old_arch["snapshots"]["head"][field] != new_arch["snapshots"]["head"][field]
            for field in ("scope", "policy")
        )
        or original["reachability"]["status"] != arch["reachability"]["status"]
        or expected != observed
        or len(after["patch_candidates"]) != len(before["patch_candidates"]) - 1
        or any(
            after["snapshots"]["head"]["scope"][field]
            != before["snapshots"]["head"]["scope"][field]
            for field in ("files_scanned", "python_files")
        )
    ):
        raise Refusal("recheck-failed")
    return dict(advisory=receipt(after), **arch, selected_absent=True)


def _complete(stage: dict[str, Any], expected: str) -> None:
    if (
        stage.keys() != {"build", "behavior"}
        or not stage["build"].get("bytecode_sha256")
        or not stage["behavior"].get("observations")
        or any(
            row.get("status") != "passed" or row.get("source_sha256") != expected
            for row in stage.values()
        )
    ):
        raise Refusal("verification-unknown")


def verify(args: argparse.Namespace, candidate: Candidate, output: dict[str, Any]) -> None:
    recipe = authorize(args, candidate)
    plan = candidate.plan
    initial = read_head(candidate.repo, plan)
    checks: dict[str, Any] = {}
    evidence = dict(
        schema="factory-refactor-evidence/1",
        candidate=candidate.digest,
        recipe_sha256=recipe.digest,
        tests_sha256=digest_bytes(recipe.tests),
        test_owner=recipe.document["test_owner"],
        initial_head=initial,
        checks=checks,
    )
    output["evidence"] = evidence
    try:
        with scratch(candidate.repo) as root:
            python, _ = toolchain(candidate.repo)
            sandbox = ScratchPython(python, candidate.repo)
            try:
                qualification = sandbox.qualify(root / "qualification")
            except (OSError, ValueError, RuntimeError) as exc:
                raise Refusal("isolation-unavailable") from exc
            if not isinstance(qualification, IsolationQualification) or not qualification.satisfied:
                raise Refusal("isolation-unavailable")
            evidence["isolation"] = dict(**asdict(qualification), limits=asdict(LIMITS))
            materialize(root, candidate)
            with (root / "behavior.py").open("xb") as handle:
                handle.write(recipe.tests)
            checks["baseline"] = {}
            run_checks(sandbox, root, candidate, recipe, "baseline", checks["baseline"])
            _complete(checks["baseline"], candidate.patch["source_sha256"])
            original: dict[str, Any] = {}
            if compile_plan(args, original).digest != candidate.digest:
                raise Refusal("stale-plan")
            if authorize(args, candidate) != recipe:
                raise Refusal("execution-not-authorized")
            evidence["pre_edit_head"] = apply_edit(root, candidate)
            checks["patched"] = {}
            run_checks(sandbox, root, candidate, recipe, "patched", checks["patched"])
            _complete(checks["patched"], candidate.patch["result_sha256"])
            measured = measure(root, candidate.result)
            delta = plan["delta"]
            changed = [
                p for p, oid in measured.objects.items() if oid != candidate.head.objects.get(p)
            ]
            if (
                changed != [delta["path"]]
                or measured.tree != delta["after_tree"]
                or inventory_digest(measured) != delta["after_inventory"]
            ):
                raise Refusal("patch-out-of-scope")
            evidence["delta"] = delta
            evidence["recheck"] = _rescan(candidate, measured, original)
            evidence["final_head"] = read_head(candidate.repo, plan)
            # Re-read a write-once, content-addressed receipt. Return the entire document
            # under the same pin so it survives disposal without an external output path.
            retained = retain_ci_output(root, evidence)
            verify_retained_ci_output(
                root, candidate_digest=candidate.digest, expected_digest=retained
            )
            if retained != digest_obj(evidence):
                raise Refusal("verification-unknown")
    except (IsolationError, RunnerError) as exc:
        raise Refusal("isolation-unavailable") from exc
    if read_head(candidate.repo, plan) != evidence["final_head"]:
        raise Refusal("stale-head")
    output["evidence_pin"] = retained
