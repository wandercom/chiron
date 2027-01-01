"""Anchor the scanner's rule differential to both owners and both exact object trees."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from factory_core.arch_lexer import literal_edges_complete
from factory_core.arch_policy import matches
from factory_core.arch_scan import CONFIG, SUFFIXES, Edge, Identity, scan
from factory_core.manifest import digest_bytes
from factory_core.refactor_policy import Refusal, owner_of
from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.refactor_objects import inventory_digest


@dataclass(frozen=True)
class Graph:
    objects: ObjectSnapshot
    edges: list[Edge]
    scan: dict[str, Any]
    uncertified: set[str]

    @classmethod
    def read(cls, obj: ObjectSnapshot, arch: dict[str, Any]) -> "Graph":
        """Keep parse diagnostics in scan coverage, outside the dependency budget.

        Refactor plans bind the graph through their reachability evidence. Older
        plans that counted a diagnostic as an edge can fail verification with
        ``stale-plan`` and must be regenerated.
        """
        edges: list[Edge] = []

        def collect(edge: Edge) -> None:
            if edge.kind == "unparseable":
                return
            if len(edges) >= 256:
                raise Refusal("incomplete-scope")
            edges.append(edge)

        wanted = dict.fromkeys(
            oid
            for p, oid in obj.objects.items()
            if p.endswith(SUFFIXES) and len(obj.contents[oid]) <= CONFIG["max_file_bytes"]
        )
        result = scan(
            obj.label,
            obj.tree,
            obj.entries(),
            ((oid, obj.contents[oid]) for oid in wanted),
            arch,
            observe=collect,
        )
        if sum(len(f["occurrences"]) for f in result["findings"]) > 256:
            raise Refusal("incomplete-scope")
        edges.sort(key=lambda e: (e.source, e.span["start_byte"], e.kind))
        # A loader alias can leave no observed edge and no ordinary scanner gap.
        # Use the same stronger absence check for owners and private reachability.
        literals: dict[str, dict[int, str]] = defaultdict(dict)
        for edge in edges:
            if edge.specifier is not None:
                literals[edge.source][edge.span["start_byte"]] = edge.specifier
        uncertified = set()
        for path, oid in obj.objects.items():
            if not path.endswith(SUFFIXES):
                continue
            data = obj.contents[oid]
            if len(data) > 131072 or not literal_edges_complete(
                data, tsx=path.endswith(".tsx"), specifiers=literals[path]
            ):
                uncertified.add(path)
        return cls(obj, edges, result, uncertified)

    def pin(self) -> dict[str, Any]:
        return dict(
            commit=self.objects.commit,
            tree=self.objects.tree,
            inventory_digest=inventory_digest(self.objects),
        )

    def anchor(
        self, policy: dict[str, Any], path: str, span: dict[str, int] | None = None
    ) -> dict[str, Any]:
        blob = self.objects.objects.get(path)
        owner = owner_of(policy, path)
        if blob is None:
            return dict(path=path, owner=owner, status="absent")
        data = self.objects.contents[blob]
        # The resolver names a module, never a symbol inside it.
        if span is None:
            span = dict(start_byte=0, end_byte=len(data))
        excerpt = data[span["start_byte"] : span["end_byte"]]
        return dict(path=path, owner=owner, blob=blob, span=span, span_sha256=digest_bytes(excerpt))


def _side(graph: Graph, policy: dict[str, Any], key: Identity, count: int) -> dict[str, Any]:
    occurrences = [
        graph.anchor(policy, key.source_path, occurrence["span"])
        for finding in graph.scan["findings"]
        if Identity(**finding["identity"]) == key
        for occurrence in finding["occurrences"]
    ]
    kind, _, target = key.target.partition(":")
    return dict(
        source=graph.anchor(policy, key.source_path),
        target=graph.anchor(policy, target) if kind == "path" else dict(status="unknown"),
        occurrences=occurrences,
        scanner_count=count,
    )


def owner_drift(
    policy: dict[str, Any], report: dict[str, Any], graphs: dict[str, Graph],
) -> dict[str, Any]:
    rules = policy["architecture"]["rules"]

    def applicable(path: str) -> bool:
        return any(matches(path, rule["from"]) for rule in rules)

    gaps: set[str] = set()
    # Advisory selectors do not narrow repository-wide rule source domains.
    for graph in graphs.values():
        if any(applicable(row["path"]) for row in graph.scan["scope"]["partial"]):
            gaps.add("partial-scan")
        if any(map(applicable, graph.uncertified)):
            gaps.add("uncertified-module-syntax")
        for path in graph.objects.objects:
            if (
                path.endswith((".js", ".jsx", ".mjs", ".cjs"))
                and applicable(path)
            ):
                gaps.add("unsupported-language")
            if (
                path.endswith(SUFFIXES)
                and any(matches(path, r["from"]) or matches(path, r.get("to", [])) for r in rules)
                and owner_of(policy, path) is None
            ):
                gaps.add("owner-unknown")
        for edge in graph.edges:
            if not applicable(edge.source):
                continue
            if not edge.target or not edge.target.startswith("path:"):
                gaps.add("unresolved-owner-edge")
            elif owner_of(policy, edge.target.removeprefix("path:")) is None:
                gaps.add("owner-unknown")

    findings = []
    for row in report["differential"]:
        if row["reason"] == "rename_ambiguous" or row["status"] in (
            "coverage_lost",
            "rename_ambiguous",
        ):
            gaps.add("uncertain-comparison")
        if row["status"] not in ("new", "worsened"):
            continue
        key = Identity(**row["identity"])
        prior = key._replace(source_path=row["renamed_from"] or key.source_path)
        base = _side(graphs["base"], policy, prior, row["base_occurrences"])
        head = _side(graphs["head"], policy, key, row["head_occurrences"])
        source_owner, target_owner = head["source"]["owner"], head["target"].get("owner")
        if not source_owner or not target_owner:
            gaps.add("owner-unknown")
        if any(len(side["occurrences"]) != side["scanner_count"] for side in (base, head)):
            gaps.add("uncertain-comparison")
        findings.append(
            dict(
                status=row["status"],
                rule_id=key.rule_id,
                edge_kind=key.edge_kind,
                source_owner=source_owner,
                target_owner=target_owner,
                base=base,
                head=head,
            )
        )
    return dict(
        status="unknown" if gaps else "owner-drift" if findings else "no-new-findings",
        reasons=sorted(gaps),
        policy=graphs["base"].scan["policy"],
        snapshots={name: g.pin() for name, g in graphs.items()},
        findings=findings,
    )
