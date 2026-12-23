"""Use the accepted scanners on immutable inputs, including the measured scratch tree."""

import argparse
from pathlib import Path
from typing import Any

from factory_core.manifest import digest_obj
from factory_core.refactor_policy import Refusal, projection
from factory_runtime.advisory_scan import advisory_report
from factory_runtime.arch_scan import comparison
from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.refactor_graph import Graph, owner_drift
from factory_runtime.refactor_reachability import reachability


def architecture(
    requested: str, base: ObjectSnapshot, head: ObjectSnapshot, policy: dict[str, Any],
) -> dict[str, Any]:
    arch = projection(policy)
    graphs = dict(base=Graph.read(base, arch), head=Graph.read(head, arch))
    report = comparison(
        requested,
        head.label,
        {k: g.scan for k, g in graphs.items()},
        {k: g.objects.objects for k, g in graphs.items()},
        arch["rules"],
    )
    return dict(
        architecture=receipt(report),
        owner_drift=owner_drift(policy, report, graphs),
        reachability=reachability(policy, graphs),
    )


def advisory(
    repo: Path,
    requested: str,
    paths: list[str],
    base: ObjectSnapshot,
    head: ObjectSnapshot,
    replacements: dict[tuple[str, int], bytes] | None = None,
) -> dict[str, Any]:
    selectors = tuple(paths)
    by_side = [snapshot.entries(selectors) for snapshot in (base, head)]
    selected = by_side[0].keys() | by_side[1].keys()
    if any(
        not any(name == path or name.startswith(path + "/") for name in selected)
        for path in paths
    ):
        raise Refusal("incomplete-scope")
    prose_paths = {
        name for name in selected
        if Path(name).name.lower() == "readme" or Path(name).suffix.lower() in (".md", ".rst")
    }
    if not selected - prose_paths:
        raise Refusal("incomplete-scope")
    # These entries stay in both exact inventories. Only the advisory source
    # lens exempts the explicitly recognized regular documentation leaves.
    prose: list[dict[str, dict[str, Any]]] = []
    for snapshot, entries in zip((base, head), by_side, strict=True):
        rows: dict[str, dict[str, Any]] = {}
        for name in sorted(prose_paths):
            if name not in entries:
                if name in paths and not any(p.startswith(name + "/") for p in selected):
                    # A non-directory ancestor blocks the literal leaf; it is not
                    # proof that the selected documentation is simply absent.
                    parts = name.split("/")
                    if any(
                        "/".join(parts[:i]) in snapshot.objects for i in range(1, len(parts))
                    ):
                        raise Refusal("incomplete-scope")
                    rows[name] = dict(path=name, status="proven-absent")
                continue
            oid, size = entries[name]
            if size is None or snapshot.modes[name] not in ("100644", "100755"):
                raise Refusal("incomplete-scope")
            rows[name] = dict(path=name, status="not-source", blob=oid)
        prose.append(rows)
    args = argparse.Namespace(
        repo=repo, base=requested, head=head.label, path=paths, expect_patch=None
    )
    try:
        report = advisory_report(
            args, objects=(base, head), replacements=replacements, complete_head_inventory=True,
            non_sources=(prose[0], prose[1]),
        )
    except ValueError as exc:
        raise Refusal("incomplete-scope") from exc
    if any(report["truncated"].values()) or any(
        snap["scope"]["status"] != "bounded-static-only" or snap["scope"]["excluded_files"]
        for snap in report["snapshots"].values()
    ):
        raise Refusal("incomplete-scope")
    return report


def receipt(report: dict[str, Any]) -> dict[str, Any]:
    """Bind all scanner findings without echoing source text or additional suggestions."""
    return dict(
        schema=report["schema"],
        scanner=report["scanner"],
        digest=digest_obj(report),
        snapshots={
            label: {k: v for k, v in row.items() if k != "findings"}
            for label, row in report["snapshots"].items()
        },
        **(
            dict(summary=report["summary"])
            if "summary" in report
            else dict(patch_count=len(report["patch_candidates"]))
        ),
    )


def require_coverage(evidence: dict[str, Any]) -> None:
    drift = evidence["owner_drift"]
    if drift["status"] == "unknown":
        if "owner-unknown" in drift["reasons"]:
            raise Refusal("owner-unknown")
        raise Refusal("incomplete-scope")
    if drift["findings"]:
        raise Refusal("owner-drift")
