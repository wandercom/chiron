"""Compare rule-local occurrences without treating missing coverage as evidence of repair."""

from collections import Counter, defaultdict
from typing import Any

from factory_core.arch_policy import matches
from factory_core.arch_scan import SUFFIXES, Identity

_STATUSES = (
    "new",
    "worsened",
    "inherited",
    "resolved",
    "coverage_lost",
    "rename_ambiguous",
    "policy_introduced",
    "policy_retired",
)
_UNIMPLEMENTED = (
    "dead_code",
    "redundancy",
    "design_drift",
    "bloat",
    "slop",
    "replicated_authority",
    "fake_state_test_signals",
)
type _Counts = dict[Identity, int]
type _Rows = dict[Identity, dict[str, Any]]


def _counts(snapshot: dict[str, Any]) -> _Counts:
    return {Identity(**f["identity"]): len(f["occurrences"]) for f in snapshot["findings"]}


def _row(
    key: Identity,
    before: int,
    after: int,
    status: str,
    *,
    reason: str | None = None,
    renamed_from: str | None = None,
    renamed_to: str | None = None,
) -> dict[str, Any]:
    return dict(
        identity=key._asdict(),
        status=status,
        base_occurrences=before,
        head_occurrences=after,
        renamed_from=renamed_from,
        renamed_to=renamed_to,
        reason=reason,
    )


def _by_blob(paths: dict[str, str], other: dict[str, str]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for path in paths.keys() - other.keys():
        groups[paths[path]].append(path)
    return groups


def _by_edge(counts: _Counts, other: dict[str, str]) -> dict[tuple[str, str, str], set[Identity]]:
    groups: dict[tuple[str, str, str], set[Identity]] = defaultdict(set)
    for key in counts:
        if key.source_path not in other:
            groups[key.rule_id, key.target, key.edge_kind].add(key)
    return groups


def _ambiguous(
    rows: _Rows, old: set[Identity], new: set[Identity], base: _Counts, head: _Counts
) -> None:
    increased = sum(head[k] for k in new) > sum(base[k] for k in old)
    for key in old:
        rows[key] = _row(key, base[key], 0, "rename_ambiguous")
    for key in new:
        rows[key] = _row(
            key,
            0,
            head[key],
            "worsened" if increased else "rename_ambiguous",
            reason="rename_ambiguous" if increased else None,
        )


def _moves(
    rows: _Rows, base: _Counts, head: _Counts, before: dict[str, str], after: dict[str, str]
) -> dict[Identity, str]:
    """Only blobs with unmatched sources or destinations can participate in edited moves."""
    lost = _by_blob(before, after)
    gained = _by_blob(after, before)
    added = _by_edge(head, before)
    destinations = {}
    for edge, old in _by_edge(base, after).items():
        new = added[edge]
        by_source: dict[str, set[Identity]] = defaultdict(set)
        by_target: dict[str, set[Identity]] = defaultdict(set)
        for key in old:
            by_source[before[key.source_path]].add(key)
        for key in new:
            by_target[after[key.source_path]].add(key)
        # A disappearing copy outside the rule can account for an exact destination,
        # leaving an in-scope source available for an edited move.
        unmatched = {oid for oid in by_source if len(lost[oid]) > len(gained[oid])}
        surplus = {
            oid for oid, targets in by_target.items() if len(targets) > len(by_source.get(oid, ()))
        }
        if unmatched and surplus:
            # Keep indistinguishable copies together, leaving balanced exact moves independent.
            connected = unmatched | surplus
            joined = {k for oid in connected for k in by_source.pop(oid, set())}
            targets = {k for oid in connected for k in by_target[oid]}
            _ambiguous(rows, joined, targets, base, head)
        for oid, sources in by_source.items():
            candidates = gained[oid]
            if len(candidates) == len(lost[oid]) == 1:
                source = next(iter(sources))
                dest = source._replace(source_path=candidates[0])
                if dest in head:
                    status = "worsened" if head[dest] > base[source] else "inherited"
                    rows[dest] = _row(
                        dest, base[source], head[dest], status, renamed_from=source.source_path
                    )
                destinations[source] = candidates[0]
            elif by_target[oid]:
                # Copies can make an observed continuation ambiguous. Lost
                # copies alone do not show that the same edge continued.
                _ambiguous(rows, sources, by_target[oid], base, head)
    return destinations


def _code(
    base: _Counts,
    head: _Counts,
    before: dict[str, str],
    after: dict[str, str],
    rules: list[dict[str, Any]],
    base_partial: set[str],
    head_partial: set[str],
    non_regular: set[str],
) -> _Rows:
    rows: _Rows = {}
    destinations = _moves(rows, base, head, before, after)
    changed = sorted(p for p in head_partial if before.get(p) != after[p])
    # Only scanned file types have regularity evidence. A symlink can share a blob.
    moved_partial = {
        dest: key.source_path
        for key, dest in destinations.items()
        if key.source_path in base_partial and dest.endswith(SUFFIXES) and dest not in non_regular
    }
    removed = sorted(base_partial - after.keys() - set(moved_partial.values()))
    selectors = {r["id"]: r["from"] for r in rules}
    head_gaps = {r["id"]: next((p for p in changed if matches(p, r["from"])), None) for r in rules}
    move_gaps = {r["id"]: next((p for p in removed if matches(p, r["from"])), None) for r in rules}
    for key, n in head.items():
        if key not in rows:
            count = base.get(key, 0)
            status = "new" if not count else "worsened" if n > count else "inherited"
            rows[key] = _row(key, count, n, status)
        row = rows[key]
        if row["status"] not in ("new", "worsened"):
            continue
        source = row["renamed_from"] or key.source_path
        moved_from = moved_partial.get(key.source_path)
        if source in base_partial:
            row.update(status="coverage_lost", reason=source)
        # A different extension can expose previously unseen imports at the exact destination.
        elif key.source_path not in before and (
            move_gaps[key.rule_id]
            or (moved_from and matches(moved_from, selectors[key.rule_id]))
        ):
            row.update(status="rename_ambiguous", reason="rename_ambiguous")
    for key, n in base.items():
        if key in rows:
            continue
        dest = destinations.get(key)
        if dest and key._replace(source_path=dest) in head:
            continue
        gap = key.source_path if key.source_path in head_partial else head_gaps[key.rule_id]
        rows[key] = _row(
            key, n, 0, "coverage_lost" if gap else "resolved", reason=gap, renamed_to=dest
        )
    return rows


def _coverage(partial: bool) -> list[dict[str, Any]]:
    result = []
    for signal in ("forbidden_dependency", *_UNIMPLEMENTED):
        implemented = signal == "forbidden_dependency"
        static = "partial" if partial else "available"
        result.append(
            dict(
                signal=signal,
                status="implemented" if implemented else "not_implemented",
                evidence=dict(
                    static_inspection=static if implemented else "unavailable",
                    expected_behavior="unavailable",
                    verified_live_readback="unavailable",
                ),
                note="Static TypeScript dependencies only"
                if implemented
                else "Outside scanner scope",
            )
        )
    return result


def compare(
    snapshots: dict[str, Any],
    inventories: dict[str, dict[str, str]],
    rules: list[dict[str, Any]],
    policy_only: bool,
) -> dict[str, Any]:
    base = _counts(snapshots["base"])
    head = _counts(snapshots["head"])
    base_partial, head_partial = (
        {item["path"] for item in snapshots[label]["scope"]["partial"]}
        for label in ("base", "head")
    )
    if policy_only:
        rows = {}
        for key in base.keys() | head.keys():
            status = "inherited"
            if key not in base:
                status = "policy_introduced"
            elif key not in head:
                status = "policy_retired"
            rows[key] = _row(key, base.get(key, 0), head.get(key, 0), status)
    else:
        non_regular = {
            item["path"]
            for item in snapshots["head"]["scope"]["partial"]
            if item.get("reason") == "not-regular"
        }
        rows = _code(
            base,
            head,
            inventories["base"],
            inventories["head"],
            rules,
            base_partial,
            head_partial,
            non_regular,
        )
    totals = Counter(r["status"] for r in rows.values())
    return dict(
        differential=[rows[k] for k in sorted(rows)],
        summary={status: totals[status] for status in _STATUSES},
        coverage_map=_coverage(bool(base_partial or head_partial)),
        limitations=[
            "Path aliases and repository configuration are not evaluated.",
            "Dynamic specifiers cannot establish static targets.",
            "Static inspection cannot verify runtime behavior.",
            "Uncertain JSX or generic syntax in .tsx files is reported as partial.",
            "A slash after a closing brace is reported as partial.",
            "Partial files cannot establish absence of violations.",
        ],
    )
