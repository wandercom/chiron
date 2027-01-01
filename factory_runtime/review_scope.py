"""Count paths once per lens. Tree membership, readable bytes and syntax are different facts."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from factory_core.manifest import digest_obj
from factory_core.refactor_policy import Refusal
from factory_runtime.advisory_scan import _LIMITS, _SUFFIXES
from factory_runtime.review_objects import Catalog

_DETAIL_LIMIT = 256
_GAPS = (
    "missing-object",
    "unsupported-language",
    "parse-uncertain",
    "unresolved-dependency",
    "not-run",
)
_SIDES = ("base", "head")


def _details(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Only inventories can be elided. Their full ordered values remain content-addressed."""
    return dict(
        count=len(rows),
        limit=_DETAIL_LIMIT,
        overflow=max(0, len(rows) - _DETAIL_LIMIT),
        digest=digest_obj(rows),
        # Returned source evidence must not expose the scope's cached descriptions.
        items=deepcopy(rows[:_DETAIL_LIMIT]),
    )


def _counts(values: list[str]) -> dict[str, int]:
    counter = Counter(values)
    return {key: counter[key] for key in ("observed", "proven-absent", "omitted", *_GAPS)}


@dataclass
class ReviewScope:
    roots: tuple[str, ...]
    snapshots: dict[str, Catalog]
    entries: dict[str, dict[str, dict[str, Any]]]
    changes: dict[str, str]
    missing: set[str]

    @classmethod
    def read(cls, roots: tuple[str, ...], base: Catalog, head: Catalog) -> "ReviewScope":
        snapshots = dict(base=base, head=head)
        scope = cls(roots, snapshots, {}, {}, set())
        for root in roots:
            for snapshot in snapshots.values():
                snapshot.describe(root)  # A file blocking an ancestor is a refusal, not absence.
        for path in sorted(base.objects.keys() | head.objects.keys()):
            before, after = base.describe(path), head.describe(path)
            pair = dict(base=before, head=after)
            if any(side["status"] == "directory" for side in pair.values()):
                raise Refusal("blocked-ancestor")
            selected = scope.includes(path)
            if selected:
                scope.entries[path] = pair
            if any(side["status"] == "missing-object" for side in pair.values()):
                scope.missing.add(path)
            # A missing parent hides even the existence of this leaf on that side.
            if any("tree" in side for side in pair.values()):
                continue
            if (before.get("blob"), before.get("mode")) == (after.get("blob"), after.get("mode")):
                continue
            if not selected:
                state = "omitted"
            elif path in scope.missing:
                state = "missing-object"
            elif not path.endswith(_SUFFIXES):
                state = "unsupported-language"
            elif after["status"] == "proven-absent":
                state = "proven-absent"
            else:
                state = "observed"
            scope.changes[path] = state
        return scope

    def includes(self, path: str) -> bool:
        return any(path == root or path.startswith(root + "/") for root in self.roots)

    @property
    def complete_trees(self) -> bool:
        return not any(s.missing_trees for s in self.snapshots.values())

    def check_advisory_limits(self) -> None:
        """Do not let a missing counterpart lower the charge for a readable path."""
        for label in _SIDES:
            sizes = [
                pair[label].get("bytes", 0)
                for path, pair in self.entries.items()
                if path.endswith(_SUFFIXES) and "blob" in pair[label]
            ]
            if (
                len(sizes) > _LIMITS["files"]
                or sum(n for n in sizes if n <= _LIMITS["file_bytes"]) > _LIMITS["total_bytes"]
            ):
                raise Refusal("advisory-limit")

    def inventory(self) -> dict[str, Any]:
        changes = []
        for path, state in self.changes.items():
            row = {
                label: dict(blob=s.objects[path], mode=s.modes[path]) if path in s.objects else None
                for label, s in self.snapshots.items()
            }
            kind = "modified"
            if row["base"] is None:
                kind = "added"
            elif row["head"] is None:
                kind = "deleted"
            elif row["base"]["blob"] == row["head"]["blob"]:
                kind = "mode-only"
            changes.append(dict(path=path, change=kind, status=state, **row))
        counts = _counts(list(self.changes.values()))
        missing = [
            dict(side=label, path=path, kind="blob", object=oid)
            for label, s in self.snapshots.items()
            for path, oid in sorted(s.objects.items())
            if oid not in s.contents
        ] + [
            dict(side=label, path=path or None, kind="tree", object=s.trees[path])
            for label, s in self.snapshots.items()
            for path in sorted(s.missing_trees)
        ]
        # A complete listing can still identify changed addresses without a byte comparison.
        complete = self.complete_trees and self.changes.keys().isdisjoint(self.missing)
        return dict(
            changed=dict(
                status="observed" if complete else "unknown",
                reason=None if complete else "missing-object",
                total=len(changes) if complete else None,
                tree_entry_total=len(changes) if self.complete_trees else None,
                in_scope=len(changes) - counts["omitted"] if self.complete_trees else None,
                counts=counts,
                paths=_details(changes),
            ),
            missing=_details(missing),
            requested=[
                dict(path=p, **{label: s.describe(p) for label, s in self.snapshots.items()})
                for p in self.roots
            ],
            sources=_details([dict(path=p, **pair) for p, pair in self.entries.items()]),
        )

    def coverage(
        self,
        suffixes: tuple[str, ...],
        gaps: dict[str, dict[str, str]],
        *,
        unavailable: bool = False,
        paired: bool = False,
        included: set[str] | None = None,
    ) -> dict[str, Any]:
        """Pair denominators include each selected leaf on either side, even deletions.

        For the changed-path partition a gap on either side dominates. A proved addition
        takes the head state. A deletion with a readable baseline is proven absent.
        """
        states: dict[str, dict[str, str]] = {}
        issues = []
        for path, pair in self.entries.items():
            states[path] = {}
            for label, row in pair.items():
                state = row["status"]
                if included is not None and path not in included:
                    state = "omitted"
                elif state == "present":
                    if not path.endswith(suffixes):
                        state = "unsupported-language"
                    elif unavailable or (paired and path in self.missing):
                        state = "not-run"
                    else:
                        state = gaps[label].get(path, "observed")
                states[path][label] = state
                if state in _GAPS:
                    issues.append(dict(path=path, side=label, status=state))
        changed = []
        for path, state in self.changes.items():
            if state == "omitted":
                changed.append(state)
            else:
                pair_states = states[path]
                changed.append(
                    next((gap for gap in _GAPS if gap in pair_states.values()), pair_states["head"])
                )
        sides = {label: _counts([pair[label] for pair in states.values()]) for label in _SIDES}
        reasons = {issue["status"] for issue in issues}
        if unavailable or not self.complete_trees:
            reasons.add("missing-object")
        observed = sum(side["observed"] for side in sides.values())
        status = "partial" if reasons else "bounded"
        if unavailable or not observed:
            status = "unknown" if reasons else "not-run"
        supported = {
            path
            for path in states
            if path.endswith(suffixes) and (included is None or path in included)
        }
        return dict(
            status=status,
            reasons=sorted(reasons),
            coverage=dict(
                selected_paths=len(states),
                supported_paths=len(supported),
                **sides,
                changed_paths=len(changed),
                supported_changed_paths=len(supported & self.changes.keys()),
                changed=_counts(changed),
                gaps=_details(issues),
            ),
        )

    def not_run(self) -> dict[str, Any]:
        return dict(
            status="not-run",
            coverage=dict(
                changed_paths=len(self.changes),
                changed=_counts(
                    [
                        "omitted" if state == "omitted" else "not-run"
                        for state in self.changes.values()
                    ]
                ),
            ),
        )
