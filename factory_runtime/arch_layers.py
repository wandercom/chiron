"""Explicit report-only layer scan over the existing immutable Git boundary."""

import argparse
from pathlib import Path
from typing import Any

from factory_core.arch_layers import (
    compare_layers,
    compile_layer_policy,
    parse_layer_declaration,
    scan_layers,
)
from factory_core.arch_scan import CONFIG, SUFFIXES
from factory_core.manifest import digest_obj
from factory_runtime.arch_scan import _MAX_INVENTORY_BYTES
from factory_runtime.git_snapshot import blobs, commit_pair, inventory
from factory_runtime.host_git import HostGitError
from factory_runtime.state_admission import read_stable_regular_bytes


def _declaration(repo: Path, path: Path, pin: str, label: str) -> dict[str, Any]:
    try:
        source = path.resolve(strict=True)
        if source.is_relative_to(repo):
            raise ValueError(f"arch-layer-scan: {label} resolves inside repository")
        raw = read_stable_regular_bytes(source, label=label, max_bytes=65_536)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"arch-layer-scan: cannot read {label}") from exc
    return compile_layer_policy(parse_layer_declaration(raw, pin))


def report(args: argparse.Namespace) -> dict[str, Any]:
    """Observe an explicit layer declaration without touching a checkout."""
    repo = args.repo.resolve()
    if (args.base_declaration is None) != (args.base_declaration_sha256 is None):
        raise ValueError("arch-layer-scan: provide both base declaration options")
    policy_only = args.base_declaration is not None
    if policy_only and args.base != args.head:
        raise ValueError("arch-layer-scan: policy and code cannot both vary")
    if not policy_only and args.base == args.head:
        raise ValueError("arch-layer-scan: code comparison requires distinct commits")
    head = _declaration(repo, args.declaration, args.declaration_sha256, "--declaration")
    base = head
    if policy_only:
        base = _declaration(
            repo, args.base_declaration, args.base_declaration_sha256, "--base-declaration"
        )
    pairs = commit_pair(repo, args.base, args.head, command="arch-layer-scan")
    snapshots, inventories = {}, {}
    for label, (commit, tree), compiled in zip(("base", "head"), pairs, (base, head), strict=True):
        try:
            entries = inventory(repo, tree, max_bytes=_MAX_INVENTORY_BYTES)
            inventories[label] = {p: v[0] for p, v in entries.items()}
            scope = [v for p, v in entries.items() if p.endswith(SUFFIXES)]
            if len(scope) > CONFIG["max_files"]:
                raise ValueError(f"arch-layer-scan: {label} snapshot too large")
            wanted = {oid: n for oid, n in scope if n is not None and n <= CONFIG["max_file_bytes"]}
            snapshots[label] = scan_layers(commit, tree, entries, blobs(repo, wanted), compiled)
        except (HostGitError, OSError) as exc:
            raise ValueError(f"arch-layer-scan: cannot read {label} Git objects") from exc
    result = compare_layers(
        snapshots["base"], snapshots["head"], inventories, base,
        head_compiled=head if policy_only else None, policy_only=policy_only,
    )
    config = CONFIG.copy()
    return dict(
        schema="factory-arch-layer-scan/1",
        requested=dict(base=args.base, head=args.head),
        scanner=dict(
            name="arch-layer-scan", version="1", config=config,
            config_sha256=digest_obj(config).removeprefix("sha256:"),
        ),
        **result,
    )
