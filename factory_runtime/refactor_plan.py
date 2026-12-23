"""Compile exactly one regenerated scanner edit into a content-addressed, read-only plan."""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_core.advisory import Source
from factory_core.manifest import digest_bytes, digest_obj
from factory_core.refactor_policy import KIND, Refusal, literal, parse_owner_policy, permitted_owner
from factory_runtime.advisory_scan import select_patch
from factory_runtime.git_snapshot import ObjectSnapshot, commit_pair
from factory_runtime.host_git import OBJECT_ID, HostGitError
from factory_runtime.refactor_objects import (
    binding,
    edited,
    external_bytes,
    inventory_digest,
    load_tree,
    pin,
    read_head,
)
from factory_runtime.refactor_scan import advisory, architecture, receipt, require_coverage
from factory_runtime.runner_isolation import _qualification_python_runtime
from factory_runtime.state_admission import read_stable_regular_bytes


@dataclass(frozen=True)
class Candidate:
    repo: Path
    policy: dict[str, Any]
    base: ObjectSnapshot
    head: ObjectSnapshot
    result: ObjectSnapshot
    patch: dict[str, Any]
    replacement: bytes
    plan: dict[str, Any]

    @property
    def digest(self) -> str:
        return digest_obj(self.plan)


def toolchain(repo: Path) -> tuple[Path, dict[str, Any]]:
    executable, _ = _qualification_python_runtime()
    if executable.is_relative_to(repo):
        raise Refusal("isolation-unavailable")
    raw = read_stable_regular_bytes(executable, label="Python", max_bytes=64 * 1024 * 1024)
    return executable, dict(
        implementation=sys.implementation.name,
        version=list(sys.version_info[:3]),
        executable_sha256=digest_bytes(raw),
    )


def result_bytes(source: Source, patch: dict[str, Any], replacement: bytes) -> bytes:
    """Check the complete source, exact removed lines and resulting bytes on every use."""
    start, end = patch["span"]["start_byte"], patch["span"]["end_byte"]
    if (
        patch["kind"] != KIND
        or not source.path.endswith(".py")
        or not 0 <= start < end <= len(source.data)
        or source.data[start:end].count(b"\n") != 4
        or replacement.count(b"\n") != 1
        or not replacement.endswith(b"\n")
        or digest_bytes(source.data) != patch["source_sha256"]
        or any(patch[k] != v for k, v in source.evidence(start, end).items())
        or digest_obj({k: v for k, v in patch.items() if k != "digest"}) != patch["digest"]
    ):
        raise Refusal("source-mismatch")
    result = source.data[:start] + replacement + source.data[end:]
    if result == source.data or digest_bytes(result) != patch["result_sha256"]:
        raise Refusal("source-mismatch")
    return result


def compile_plan(args: argparse.Namespace, evidence: dict[str, Any]) -> Candidate:
    if not all(
        OBJECT_ID.fullmatch(oid) for oid in (args.base, args.head, args.expect_merge_base)
    ) or not (1 <= len(args.path) <= 32 and all(map(literal, args.path))):
        raise Refusal("invalid-request")
    expected = pin(args.expect_patch, "stale-plan")
    policy_pin = pin(args.owner_policy_sha256, "policy-digest-mismatch")
    try:
        repo = args.repo.resolve(strict=True)
        bound = binding(repo, args.repo_id, args.ref)
        (merge, merge_tree), (commit, tree) = commit_pair(
            repo, args.base, args.head, command="refactor-candidate"
        )
    except (ValueError, OSError, RuntimeError) as exc:
        raise Refusal("repository-invalid") from exc
    if merge != args.expect_merge_base:
        raise Refusal("merge-base-mismatch")
    read_head(repo, dict(repo=args.repo_id, binding=bound, ref=args.ref, head=commit))
    raw = external_bytes(repo, args.owner_policy, policy_pin, "policy-digest-mismatch")
    try:
        policy = parse_owner_policy(raw, args.repo_id, merge)
    except Refusal:
        raise
    except (ValueError, RecursionError) as exc:
        raise Refusal("policy-invalid") from exc
    subject = dict(
        repo=args.repo_id,
        binding=bound,
        ref=args.ref,
        base=args.base,
        merge_base=merge,
        merge_base_tree=merge_tree,
        head=commit,
        tree=tree,
        paths=sorted(set(args.path)),
        owner_policy_sha256=policy_pin,
        owner_policy_revision=policy["revision"],
        owner_policy_digest=digest_obj(policy),
    )
    evidence["subject"] = subject
    try:
        base = load_tree(repo, merge, merge_tree)
        head = load_tree(repo, commit, tree)
    except Refusal:
        raise
    except (HostGitError, ValueError, OSError) as exc:
        raise Refusal("incomplete-scope") from exc
    evidence.update(architecture(args.base, base, head, policy, tuple(subject["paths"])))
    replacements: dict[tuple[str, int], bytes] = {}
    report = advisory(repo, args.base, subject["paths"], base, head, replacements)
    evidence["advisory"] = receipt(report)
    require_coverage(evidence)
    try:
        patch = select_patch(report["patch_candidates"], expected)
    except ValueError as exc:
        raise Refusal("stale-plan") from exc
    path = patch["path"]
    oid = head.objects[path]
    source = Source(path, oid, head.contents[oid])
    replacement = replacements[path, patch["span"]["start_byte"]]
    result = result_bytes(source, patch, replacement)
    changed = patch["span"]["end_line"] - patch["span"]["line"] + 1 + replacement.count(b"\n")
    owner = permitted_owner(policy, path, changed)
    after = edited(head, path, result)
    _, python = toolchain(repo)
    plan = dict(
        schema="factory-refactor-plan/1",
        **subject,
        owner=owner,
        toolchain=python,
        patch={
            **{k: v for k, v in patch.items() if k != "patch"},
            "diff_sha256": digest_bytes(patch["patch"].encode()),
            "replacement_sha256": digest_bytes(replacement),
        },
        delta=dict(
            path=path,
            changed_lines=changed,
            mode=head.modes[path],
            before_blob=oid,
            after_blob=after.objects[path],
            after_tree=after.tree,
            before_inventory=inventory_digest(head),
            after_inventory=inventory_digest(after),
        ),
        evidence_digest=digest_obj(evidence),
    )
    read_head(repo, plan)
    return Candidate(repo, policy, base, head, after, patch, replacement, plan)
