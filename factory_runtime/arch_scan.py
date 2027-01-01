"""Publish one complete observation or refuse before writing stdout."""

import argparse
import hashlib
from pathlib import Path
from typing import Any

from factory_core.arch_diff import compare
from factory_core.arch_policy import parse_policy
from factory_core.arch_scan import CONFIG, SUFFIXES, scan
from factory_core.manifest import digest_obj
from factory_runtime.git_snapshot import blobs, commit_pair, inventory
from factory_runtime.host_git import HostGitError, HostGitOutputLimit

# Bound raw Git metadata before recursive listing materialization, including
# non-TypeScript leaves that may still be valid literal resolution targets.
_MAX_INVENTORY_BYTES = 16 * 1024 * 1024


def _policy(repo: Path, path: Path, pin: str, label: str) -> dict[str, Any]:
    try:
        source = path.resolve(strict=True)
        if source.is_relative_to(repo):
            raise ValueError(f"arch-scan: policy-inside-repository: {label} resolves inside repo")
        if not source.is_file():
            raise OSError
        data = source.read_bytes()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"arch-scan: policy-missing: cannot read {label}") from exc
    if hashlib.sha256(data).hexdigest() != pin:
        raise ValueError(f"arch-scan: policy-digest-mismatch: check {label} pin")
    try:
        return {**parse_policy(data), "sha256": pin}
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"arch-scan: policy-malformed: invalid {label} JSON or schema") from exc


def report(args: argparse.Namespace) -> dict[str, Any]:
    repo = args.repo.resolve()
    head = _policy(repo, args.policy, args.policy_sha256, "--policy")
    if (args.base_policy is None) != (args.base_policy_sha256 is None):
        raise ValueError("arch-scan: policy-malformed: provide both base policy options")
    base = head
    if args.base_policy is not None:
        if args.base != args.head:
            raise ValueError("arch-scan: policy-and-code-both-vary: need identical commits")
        base = _policy(repo, args.base_policy, args.base_policy_sha256, "--base-policy")
    snapshots = {}
    inventories = {}
    pairs = commit_pair(repo, args.base, args.head)
    for label, (commit, tree), policy in zip(("base", "head"), pairs, (base, head), strict=True):
        try:
            entries = inventory(repo, tree, max_bytes=_MAX_INVENTORY_BYTES)
            inventories[label] = {p: v[0] for p, v in entries.items()}
            scope = [v for p, v in entries.items() if p.endswith(SUFFIXES)]
            limit = CONFIG["max_files"]
            if len(scope) > limit:
                raise ValueError(f"arch-scan: snapshot-too-large: {label} {len(scope)} > {limit}")
            wanted = {oid: n for oid, n in scope if n is not None and n <= CONFIG["max_file_bytes"]}
            snapshots[label] = scan(commit, tree, entries, blobs(repo, wanted), policy)
        except (HostGitError, OSError) as exc:
            raise ValueError(f"arch-scan: repository-invalid: cannot read {label} objects") from exc
        except ValueError as exc:
            if not isinstance(exc.__cause__, HostGitOutputLimit):
                raise
            raise ValueError(f"arch-scan: snapshot-too-large: {label} tree metadata") from exc
    return comparison(
        args.base, args.head, snapshots, inventories, head["rules"], args.base_policy is not None
    )


def comparison(
    base: str, head: str, snapshots: dict[str, Any], inventories: dict[str, dict[str, str]],
    rules: list[dict[str, Any]], policy_only: bool = False,
) -> dict[str, Any]:
    """Keep the scanner configuration and differential identical for object-only rescans."""
    config = CONFIG.copy()
    return dict(
        schema="factory-arch-scan/1",
        requested=dict(base=base, head=head),
        mode="policy-only" if policy_only else "code-differential",
        snapshots=snapshots,
        **compare(snapshots, inventories, rules, policy_only),
        scanner=dict(
            name="arch-scan",
            version="1",
            config=config,
            config_sha256=digest_obj(config).removeprefix("sha256:"),
        ),
    )
