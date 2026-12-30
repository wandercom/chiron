"""Project declared core coverage over the scanner's existing lexical observations."""

from copy import deepcopy
from typing import Any

from factory_core.arch_policy import forbids, matches


class CoreEvidence:
    """Coverage only; the referenced existing rule remains owner of findings."""

    def __init__(
        self,
        entries: dict[str, tuple[str, int | None]],
        policy: dict[str, Any],
        suffixes: tuple[str, ...],
    ) -> None:
        declaration = policy["functional_core"]
        self._rule = next(r for r in policy["rules"] if r["id"] == declaration["rule_id"])
        self._policy = dict(sha256=policy["sha256"], revision=policy["revision"])
        self._shell = declaration["shell"]
        self._files: dict[str, dict[str, Any]] = {}
        self._counts = dict(
            effect_dependency=0, declared_core=0, undeclared_target=0, unresolved=0,
            ambiguous_source=0,
        )
        for path, (oid, _size) in sorted(entries.items()):
            if not path.endswith(suffixes):
                continue
            classification = self._classify(path)
            if classification in ("undeclared", "ambiguous", "shell-effect"):
                status = "partial"
            elif classification == "core":
                status = "static-only"
            else:
                status = "not-core"
            self._files[path] = dict(
                path=path, blob=oid, classification=classification, status=status, edges=[],
            )
        self._outside = len(entries) - len(self._files)

    def _classify(self, path: str) -> str:
        core = matches(path, self._rule["from"])
        shell = matches(path, self._shell)
        effect = matches(path, self._rule.get("to", []))
        if core:
            return "ambiguous" if shell or effect else "core"
        if shell:
            return "shell-effect" if effect else "shell"
        return "effect" if effect else "undeclared"

    def observe(
        self, path: str, kind: str, specifier: str | None,
        span: dict[str, int], target: str | None,
    ) -> None:
        row = self._files[path]
        if row["classification"] == "ambiguous":
            status = "ambiguous_source"
        elif row["classification"] != "core":
            return
        elif specifier is None or target is None:
            status = "unresolved"
        elif forbids(self._rule, target):
            status = "effect_dependency"
        elif target.startswith("path:") and self._classify(target[5:]) == "core":
            status = "declared_core"
        else:
            status = "undeclared_target"
        row["edges"].append(dict(
            kind=kind, specifier=specifier, target=target, span=span.copy(), status=status,
        ))
        self._counts[status] += 1
        if status in ("ambiguous_source", "unresolved", "undeclared_target"):
            row["status"] = "partial"

    def report(self, partial: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply temporary coverage gaps only to this point-in-time snapshot."""
        snapshot = deepcopy(self._files)
        for gap in partial:
            if gap["path"] in snapshot:
                snapshot[gap["path"]]["status"] = "partial"
        files = list(snapshot.values())
        return dict(
            schema="factory-functional-core-evidence/1",
            rule_id=self._rule["id"], policy=deepcopy(self._policy),
            status="partial" if any(row["status"] == "partial" for row in files) else "static-only",
            outside_typescript_files=self._outside, files=files, edge_counts=self._counts.copy(),
        )
