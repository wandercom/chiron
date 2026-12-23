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
    paths: tuple[str, ...] = (),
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
        owner_drift=owner_drift(policy, report, graphs, paths),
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
    if any(not (head.entries((p,)) or base.entries((p,))) for p in paths):
        raise Refusal("incomplete-scope")
    prose: dict[str, list[dict[str, Any]]] = {"base": [], "head": []}
    sources = []
    for path in paths:
        # Only an explicitly named regular prose leaf is outside the source lens.
        # A selector that also names a directory still needs full source coverage.
        if not (
            Path(path).name.lower() == "readme" or Path(path).suffix.lower() in (".md", ".rst")
        ) or any(
            name != path
            for snapshot in (base, head)
            for name in snapshot.entries((path,))
        ):
            sources.append(path)
            continue
        for label, snapshot in (("base", base), ("head", head)):
            oid = snapshot.objects.get(path)
            if oid is None:
                prose[label].append(dict(path=path, status="proven-absent"))
            elif oid not in snapshot.contents or snapshot.modes[path] not in ("100644", "100755"):
                raise Refusal("incomplete-scope")
            else:
                prose[label].append(dict(path=path, status="not-source", blob=oid))
    if not sources:
        raise Refusal("incomplete-scope")
    args = argparse.Namespace(
        repo=repo, base=requested, head=head.label, path=sources, expect_patch=None
    )
    try:
        report = advisory_report(
            args, objects=(base, head), replacements=replacements, complete_head_inventory=True
        )
    except ValueError as exc:
        raise Refusal("incomplete-scope") from exc
    if any(report["truncated"].values()) or any(
        snap["scope"]["status"] != "bounded-static-only" or snap["scope"]["excluded_files"]
        for snap in report["snapshots"].values()
    ):
        raise Refusal("incomplete-scope")
    for label, files in prose.items():
        if files:
            report["snapshots"][label]["scope"]["non_source"] = files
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
