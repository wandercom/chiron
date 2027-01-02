"""Project the accepted detectors' observations without changing either native report.

The architecture comparison needs a complete dependency inventory. Advisory
can independently inspect a smaller set of paired files. Never turn a gap on
one side into a new file, a resolved edge or a patch on the other.
"""

import argparse
from pathlib import Path
from typing import Any

from factory_core.arch_policy import matches
from factory_core.arch_scan import SUFFIXES, Identity
from factory_core.manifest import digest_obj
from factory_core.refactor_policy import Refusal
from factory_runtime.advisory_scan import _LIMITS, _SUFFIXES, advisory_report
from factory_runtime.arch_scan import comparison
from factory_runtime.refactor_graph import Graph
from factory_runtime.review_policy import Authority
from factory_runtime.review_scope import _GAPS, ReviewScope


def _receipt(report: dict[str, Any]) -> dict[str, Any]:
    return dict(schema=report["schema"], scanner=report["scanner"], digest=digest_obj(report))


def _architecture_gaps(graph: Graph) -> dict[str, str]:
    gaps: dict[str, str] = {}
    for item in graph.scan["scope"]["partial"]:
        path = item["path"]
        if item["reason"] in ("unresolved-relative", "dynamic-specifier"):
            state = "unresolved-dependency"
        elif item["reason"] == "too-large":
            state = "not-run"
        else:
            state = "parse-uncertain"
        gaps[path] = min(gaps.get(path, state), state, key=_GAPS.index)
    # Uncertified syntax is a fallback when the scanner gave no specific reason.
    for path in graph.uncertified:
        gaps.setdefault(path, "parse-uncertain")
    return gaps


def _side(
    graph: Graph,
    authority: Authority,
    scope: ReviewScope,
    label: str,
    key: Identity,
    count: int,
) -> dict[str, Any]:
    def anchor(path: str, span: dict[str, int] | None = None) -> dict[str, Any]:
        if path not in graph.objects.objects:
            return dict(path=path, **scope.snapshots[label].describe(path))
        proof = graph.anchor(authority.policy, path, span)
        return {**proof, "owner": proof["owner"] or "unknown"}

    occurrences = [
        anchor(key.source_path, occurrence["span"])
        for finding in graph.scan["findings"]
        if Identity(**finding["identity"]) == key
        for occurrence in finding["occurrences"]
    ]
    if len(occurrences) != count:
        raise Refusal("witness-mismatch")
    occurrences.sort(key=lambda proof: proof["span"]["start_byte"])
    if key.target.startswith("path:"):
        target = anchor(key.target.removeprefix("path:"))
    else:
        # A package specifier is arbitrary source text, not an attested module.
        target = dict(
            status="unresolved-dependency", digest=digest_obj(key.target), owner="unknown"
        )
    return dict(
        commit=graph.objects.commit,
        tree=graph.objects.tree,
        source=anchor(key.source_path),
        target=target,
        occurrences=occurrences,
        count=count,
    )


def architecture(requested: str, scope: ReviewScope, authority: Authority) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = dict(findings=[], history=[], uncertain=[])
    if not all(s.complete for s in scope.snapshots.values()):
        return dict(
            **scope.coverage(SUFFIXES, {}, unavailable=True),
            native=None,
            **groups,
            omitted_findings=None,
        )
    graphs = {
        label: Graph.read(snapshot.project(set()), authority.arch)
        for label, snapshot in scope.snapshots.items()
    }
    report = comparison(
        requested,
        graphs["head"].objects.label,
        {k: g.scan for k, g in graphs.items()},
        {k: g.objects.objects for k, g in graphs.items()},
        authority.arch["rules"],
    )
    gaps = {k: _architecture_gaps(g) for k, g in graphs.items()}
    base_files, head_files = (graphs[k].objects.objects for k in ("base", "head"))
    changed_head_gaps = sorted(p for p in gaps["head"] if base_files.get(p) != head_files.get(p))
    coverage = scope.coverage(SUFFIXES, gaps)
    rules = {r["id"]: r for r in authority.arch["rules"]}
    omitted = 0
    for row in report["differential"]:
        key = Identity(**row["identity"])
        old = key._replace(source_path=row["renamed_from"] or key.source_path)
        new = key._replace(source_path=row["renamed_to"] or key.source_path)
        head_selected = scope.includes(new.source_path)
        if not (scope.includes(old.source_path) or head_selected):
            omitted += 1
            continue
        rule = rules[key.rule_id]
        status = row["status"]
        before = _side(graphs["base"], authority, scope, "base", old, row["base_occurrences"])
        after = _side(graphs["head"], authority, scope, "head", new, row["head_occurrences"])
        # A lower bound at the baseline cannot prove an increase. A partial head
        # cannot establish retirement. Do not promote an ambiguous move either.
        reason = None
        if status == "rename_ambiguous" or row["reason"] == "rename_ambiguous":
            reason = "rename-ambiguous"
        elif status == "coverage_lost":
            side = "base" if row["head_occurrences"] else "head"
            reason = gaps[side].get(row["reason"], "coverage-lost")
        elif status in ("new", "worsened") and old.source_path in gaps["base"]:
            reason = gaps["base"][old.source_path]
        elif status == "resolved":
            reason = gaps["head"].get(new.source_path) or gaps["base"].get(old.source_path) or next(
                (
                    gaps["head"][path]
                    for path in changed_head_gaps
                    if matches(path, rule["from"])
                ),
                None,
            )
        if reason:
            status = "unknown"
        group = "findings" if status in ("new", "worsened") else "history"
        # A selected base path can retain move history or uncertainty, but not a head finding.
        if group == "findings" and not head_selected:
            omitted += 1
            continue
        partial = (
            old.source_path in gaps["base"]
            or new.source_path in gaps["head"]
            or not key.target.startswith("path:")
        )
        observation = dict(
            status=status,
            reason=reason,
            coverage="unknown" if reason else "partial" if partial else "bounded",
            rule_id=key.rule_id,
            rule_digest=digest_obj(rule),
            edge_kind=key.edge_kind,
            head_selected=head_selected,
            base=before,
            head=after,
        )
        groups["uncertain" if status == "unknown" else group].append(
            dict(id=digest_obj(observation), **observation)
        )
    if groups["uncertain"] and coverage["status"] == "bounded":
        coverage["status"] = "partial"
        coverage["reasons"] = sorted({row["reason"] for row in groups["uncertain"]})
    return dict(**coverage, native=_receipt(report), **groups, omitted_findings=omitted)


def _leads(
    report: dict[str, Any],
    authority: Authority,
    all_leads: dict[str, list[dict[str, Any]]] | None,
) -> list[dict[str, Any]]:
    """Keep every occurrence, but never copy a test label, function name or diff."""
    result = []
    for group in ("clone_leads", "duplicate_test_leads", "test_evidence"):
        rows = report[group] if all_leads is None else all_leads[group]
        if (
            report["truncated"][group]
            or len(rows) > _LIMITS["results"]
            or any(row.get("omitted_matches") for row in rows)
        ):
            raise Refusal("truncated-findings")
        for row in rows:
            members = [
                dict(
                    path=m["path"],
                    blob=m["blob"],
                    span=dict(m["span"]),
                    span_sha256=m["span_sha256"],
                    baseline=m["baseline"],
                    owner=authority.owner(m["path"]),
                )
                for m in row.get("matches", [row])
            ]
            members.sort(key=lambda m: (m["path"], m["span"]["start_byte"]))
            lead = dict(
                kind=group,
                commit=report["snapshots"]["head"]["commit"],
                tree=report["snapshots"]["head"]["tree"],
                syntax=row["syntax"],
                signal=row.get("kind"),
                fingerprint=row.get("fingerprint"),
                coverage="partial"
                if any(m["baseline"] == "unknown" for m in members)
                else "bounded",
                occurrences=members,
            )
            result.append(dict(id=digest_obj(lead), **lead))
    return result


def advisory(
    repo: Path,
    requested: str,
    scope: ReviewScope,
    authority: Authority,
    *,
    include_matched: bool,
) -> dict[str, Any]:
    scope.check_advisory_limits()
    args = argparse.Namespace(
        repo=repo,
        base=requested,
        head=scope.snapshots["head"].commit,
        path=scope.roots,
        expect_patch=None,
    )
    base, head = (scope.snapshots[label].project(scope.missing) for label in ("base", "head"))
    all_leads: dict[str, list[dict[str, Any]]] | None = {} if include_matched else None
    report = advisory_report(args, objects=(base, head), all_leads=all_leads)
    gaps = {
        label: {
            row["path"]: "not-run" if row["reason"] == "too-large" else "parse-uncertain"
            for row in snap["scope"]["unknowns"]
        }
        for label, snap in report["snapshots"].items()
    }
    return dict(
        **scope.coverage(_SUFFIXES, gaps, paired=True),
        native=dict(
            **_receipt(report),
            truncated=report["truncated"],
            projection="paired-readable-paths"
            if scope.missing or not scope.complete_trees
            else "declared-paths",
        ),
        leads=_leads(report, authority, all_leads),
    )


def portfolio(
    arch: dict[str, Any], advice: dict[str, Any], writes: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Rank references to existing evidence, never coalesce or reclassify findings."""
    candidates = []
    for row in arch["history"]:
        if row["status"] != "inherited" or not row["head_selected"]:
            continue
        candidates.append(
            dict(
                evidence_id=row["id"],
                kind="inherited-dependency",
                status="candidate",
                owner=row["head"]["target"].get("owner", "unknown"),
                rule_id=row["rule_id"],
                coverage=row["coverage"],
                recurrence=row["head"]["count"],
                refutation_hint="Check the rule and resolved module at the pinned revision.",
            )
        )
    for row in (writes or {}).get("history", []):
        if row["status"] == "inherited":
            candidates.append(
                dict(
                    evidence_id=row["id"],
                    kind="inherited-" + row["kind"],
                    status="candidate",
                    owner=row["owner"],
                    rule_id=row["rule_id"],
                    coverage=row["coverage"],
                    recurrence=row["head"]["count"],
                    refutation_hint=(
                        "Check the import, receiver and request literals against the pinned rule."
                        if row.get("classification") == "declared-owner-api"
                        else "Check the named import, call and pinned caller rule."
                    ),
                )
            )
    for lead in advice["leads"]:
        owners = {member["owner"] for member in lead["occurrences"]}
        candidates.append(
            dict(
                evidence_id=lead["id"],
                kind=lead["kind"],
                status="candidate",
                owner=next(iter(owners)) if len(owners) == 1 else "unknown",
                rule_id=None,
                coverage=lead["coverage"],
                recurrence=len(lead["occurrences"]),
                refutation_hint=(
                    "Compare bindings, callers and intended behavior at each occurrence."
                    if lead["kind"] == "clone_leads"
                    else "Check fixtures, setup and the behavior each test actually exercises."
                ),
            )
        )
    return sorted(
        candidates,
        key=lambda c: (
            c["owner"] == "unknown",
            c["rule_id"] is None,
            c["coverage"] != "bounded",
            -c["recurrence"],
            c["evidence_id"],
        ),
    )
