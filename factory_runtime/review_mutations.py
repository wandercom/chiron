"""Compare only fully observed rule scopes. Missing coverage cannot introduce or retire a call."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from factory_core.advisory import Source
from factory_core.arch_lexer import code_tokens
from factory_core.arch_policy import matches
from factory_core.arch_scan import SUFFIXES
from factory_core.manifest import digest_obj
from factory_core.mutation_calls import Call, Unsupported, direct_calls
from factory_core.nested_mutation_calls import Location, nested_calls
from factory_core.refactor_policy import Refusal, owner_of
from factory_runtime.advisory_scan import _LIMITS
from factory_runtime.mutation_policy import MutationPolicy
from factory_runtime.review_objects import Catalog
from factory_runtime.review_scope import ReviewScope

type Caller = tuple[str, str]  # Exact path and function name digest (empty for module scope).
type Key = tuple[str, str, str]  # Rule ID pins the import, followed by Caller.
type Row = dict[str, Any]
_MAX_CALLS = 256


def _witness(source: Source, call: Call, rule: Row, owner: str) -> Row:
    if len(call.arguments) != rule["arity"]:
        raise Unsupported("unknown-overload")
    proof = dict(
        declaration=source.evidence(*call.binding.declaration),
        binding=source.evidence(*call.binding.name),
        call=source.evidence(*call.span),
    )
    if rule["kind"] == "direct-foreign-mutation":
        foreign = owner != rule["owner"]
        return dict(violation=foreign, reason="foreign-owner" if foreign else "in-owner", **proof)

    arg = call.arguments[rule["argument"]]
    if arg.fields is None:
        raise Unsupported("nonobject-argument")
    proof["argument"] = source.evidence(*arg.span)
    prop = arg.fields.get(rule["property"])
    if prop is None:
        # The whole closed object proves absence. Its closing brace locates the gap.
        end = arg.span[1]
        proof["missing_at"] = source.evidence(end - 1, end)
        return dict(violation=True, reason="missing-property", **proof)
    if prop.value not in (b"true", b"false"):
        raise Unsupported("unknown-boolean")
    proof["property"] = source.evidence(*prop.key)
    proof["literal"] = source.evidence(*prop.literal)
    false = prop.value == b"false"
    return dict(violation=false, reason="literal-false" if false else "literal-true", **proof)


@dataclass
class _Scan:
    snapshot: Catalog
    nested: bool
    calls: dict[Key, list[Row]] = field(default_factory=dict)
    gaps: dict[str, str] = field(default_factory=dict)
    count: int = 0
    rule_gaps: dict[str, dict[str, str]] = field(default_factory=dict)
    contexts: dict[str, Counter[str]] = field(default_factory=dict)
    comparison_ids: dict[tuple[str, int, int], str | None] = field(default_factory=dict)

    def inspect(
        self,
        path: str,
        owner: str | None,
        rules: dict[tuple[str, str], Row],
        authority: MutationPolicy,
    ) -> None:
        entry = self.snapshot.describe(path)
        if entry["status"] == "proven-absent":
            return
        if entry["status"] == "missing-object":
            self.gaps[path] = "missing-object"
        elif not path.endswith(SUFFIXES) or path.endswith((".d.ts", ".d.mts", ".d.cts")):
            self.gaps[path] = "unsupported-language"
        elif entry["bytes"] > _LIMITS["file_bytes"]:
            self.gaps[path] = "not-run"
        elif not owner:
            self.gaps[path] = "unknown-owner"
        else:
            blob = entry["blob"]
            source = Source(path, blob, self.snapshot.contents[blob])
            try:
                if authority.parser:
                    self._http(source, authority)
                else:
                    self.calls.update(self._observe(source, owner, rules))
            except Unsupported as exc:
                self.gaps[path] = str(exc)

    def _http(self, source: Source, authority: MutationPolicy) -> None:
        from factory_core.owner_http import Module

        parser = authority.parser
        if not parser:
            raise Refusal("parser-unavailable")
        module = Module(source, parser.parse(Path(source.path).suffix, source.data))
        self.contexts[source.path] = module.counts
        origins: dict[str, list[Row]] = defaultdict(list)
        for rule in authority.policy["rules"]:
            origins[digest_obj(rule["origin"])].append(rule)
        for group in origins.values():
            applicable = {rule["id"] for rule in group if matches(source.path, rule["from"])}
            if not applicable:
                continue
            pending: dict[Key, list[Row]] = defaultdict(list)
            try:
                for site in module.requests(group, applicable):
                    self.count += 1
                    if self.count > _MAX_CALLS:
                        raise Refusal("mutation-limit")
                    rid = site.rule["id"]
                    try:
                        proof = site.witness(source)
                    except Unsupported as exc:
                        self.rule_gaps.setdefault(rid, {})[source.path] = str(exc)
                    else:
                        pending[rid, source.path, site.function].append(proof)
                        anchor = source.path, *site.call.span
                        self.comparison_ids[anchor] = site.comparison_identity(source)
            except Unsupported as exc:
                # An escape anywhere invalidates all routes on this receiver, including
                # earlier calls. An unknown body affects only its own atomic rule.
                for rule_id in sorted(applicable):
                    self.rule_gaps.setdefault(rule_id, {})[source.path] = str(exc)
            else:
                self.calls.update(pending)

    def _observe(
        self, source: Source, owner: str, rules: dict[tuple[str, str], Row]
    ) -> dict[Key, list[Row]]:
        """Return a complete file or abstain. The last call can invalidate earlier witnesses."""
        pending: dict[Key, list[Row]] = {}
        sites: Iterable[tuple[Call, Location | None]]
        if self.nested:
            sites = nested_calls(source.data)
        else:
            sites = ((call, None) for call in direct_calls(source.data))
        enclosing = cache(source.evidence)  # Calls often share a large function or block.
        for call, location in sites:
            rule = rules.get((call.binding.module, call.binding.export))
            if rule is None:
                raise Unsupported("unknown-origin")
            if not matches(source.path, rule["from"]):
                continue
            self.count += 1
            if self.count > _MAX_CALLS:
                raise Refusal("mutation-limit")
            proof = _witness(source, call, rule, owner)
            function = ""
            if location is not None:
                name = location.function_name
                body = location.function
                proof.update(
                    callee=source.evidence(*location.callee),
                    arguments=[source.evidence(*a.span) for a in call.arguments],
                    function=enclosing(*body) if body else None,
                    function_name=enclosing(*name) if name else None,
                    blocks=[enclosing(*span) for span in location.blocks],
                )
                if name:
                    function = proof["function_name"]["span_sha256"]
            pending.setdefault((rule["id"], source.path, function), []).append(proof)
        return pending

    def side(self, key: Key, *, http: bool) -> Row:
        path = key[1]
        reason = self.gaps.get(path) or self.rule_gaps.get(key[0], {}).get(path)
        if http and not reason:
            if self.snapshot.describe(path)["status"] == "proven-absent":
                reason = "missing-comparison-source"
            elif self.contexts[path][key[2]] != 1:
                reason = "scope-ambiguous"
        calls = self.calls.get(key, [])
        return dict(
            commit=self.snapshot.commit,
            tree=self.snapshot.tree,
            source=dict(path=path, **self.snapshot.describe(path)),
            reason=reason,
            count=None if reason else sum(c["violation"] for c in calls),
            occurrences=None if reason else calls,
        )

    def coverage_gaps(self) -> dict[str, str]:
        gaps = {p: reason for gap in self.rule_gaps.values() for p, reason in gap.items()}
        return {
            path: reason
            if reason in ("missing-object", "unsupported-language", "not-run")
            else "parse-uncertain"
            for path, reason in (gaps | self.gaps).items()
        }


def _status(before: Row, after: Row) -> str | None:
    if after["count"]:
        if not before["count"]:
            return "new"
        return "worsened" if after["count"] > before["count"] else "inherited"
    if before["count"]:
        return "resolved"
    return "non-violation" if after["occurrences"] else None


def _possible_moves(base: _Scan, head: _Scan) -> set[str]:
    """Check names across the request boundary without parsing any extra sources."""
    before, after = base.snapshot.objects, head.snapshot.objects
    removed = before.keys() - after.keys()
    added = after.keys() - before.keys()
    # A simultaneous addition and deletion could be an edited rename.
    moves = removed | added if removed and added else set()
    for scan, other in ((base, after), (head, before)):
        current = scan.snapshot.objects
        # A blob can also move onto an existing path, including an omitted one.
        displaced = {oid for p, oid in other.items() if current.get(p) != oid}
        moves.update(
            p for _, p, _ in scan.calls if current[p] != other.get(p) and current[p] in displaced
        )
    return moves


def _comparison_identity(scan: _Scan, occurrence: Row) -> str | None:
    """Ignore formatting only for move detection, preserving exact byte witnesses."""
    proof = occurrence["call"]
    span = proof["span"]
    start, end = span["start_byte"], span["end_byte"]
    anchor = proof["path"], start, end
    if anchor in scan.comparison_ids:
        return scan.comparison_ids[anchor]
    data = scan.snapshot.contents[proof["blob"]][start:end]
    try:
        tokens: list[bytes] = []
        for raw, _ in code_tokens(data, tsx=proof["path"].endswith(".tsx")):
            if raw in (b"`", b"jsx-element"):
                return proof["span_sha256"]  # This lexer omits inert template and JSX text.
            if not scan.nested:
                # Flat strings are unescaped. Only identifier keys can also be bare,
                # so keep delimiters on values to distinguish "1" from 1.
                if raw.startswith(b"'"):
                    raw = b'"' + raw[1:-1] + b'"'
                elif raw == b":" and tokens[-1].startswith(b'"'):
                    tokens[-1] = tokens[-1][1:-1]
                # A trailing comma adds no argument or object field in the flat grammar.
                elif raw in (b")", b"}") and tokens[-1:] == [b","]:
                    tokens.pop()
            tokens.append(raw)
    except (ValueError, RecursionError):
        return proof["span_sha256"]
    return digest_obj([token.hex() for token in tokens])


def _identity_delta(
    delta: Counter[str],
    base: _Scan,
    old: list[Row],
    head: _Scan,
    new: list[Row],
    *,
    compliant: set[str],
) -> tuple[bool, bool]:
    """Cancel byte-identical calls first; a remaining unverifiable identity is a gap."""
    old_ids = Counter(c["call"]["span_sha256"] for c in old)
    new_ids = Counter(c["call"]["span_sha256"] for c in new)
    uncertain = False
    for scan, calls, changed, sign in (
        (base, old, old_ids - new_ids, -1),
        (head, new, new_ids - old_ids, 1),
    ):
        for call in calls:
            key = call["call"]["span_sha256"]
            if not (n := changed.pop(key, 0)):
                continue
            identity = _comparison_identity(scan, call)
            if identity is None:
                uncertain = True
            else:
                delta[identity] += sign * n
                if not call["violation"]:
                    compliant.add(identity)
    return old_ids != new_ids, uncertain


def _shifts(
    pairs: dict[Caller, tuple[Row, Row]],
    base: _Scan,
    head: _Scan,
    *,
    http: bool,
    rule_kind: str,
) -> set[Caller]:
    """Withhold comparisons when opposing deltas could reflect a move between callers."""
    changes: dict[str, dict[Caller, int]] = {}
    changed_callers: set[Caller] = set()
    uncertain_callers: set[Caller] = set()
    compliant: set[str] = set()
    atomic_increases: set[Caller] = set()
    for caller, (before, after) in pairs.items():
        paired = before["count"] is not None and after["count"] is not None
        if not paired and not http:
            continue
        old, new = before["occurrences"] or [], after["occurrences"] or []
        delta: Counter[str] = Counter()
        if paired:
            delta["violations"] = after["count"] - before["count"]
            if head.nested:
                delta["total"] = len(new) - len(old)
                delta["non-violations"] = delta["total"] - delta["violations"]
            elif rule_kind == "required-atomic-argument" and delta["violations"] > 0:
                atomic_increases.add(caller)
        # Equal counts can hide exchanges, even between two compliant calls.
        # Unpaired HTTP callers still contribute their observed call identities.
        changed, uncertain = _identity_delta(delta, base, old, head, new, compliant=compliant)
        if changed:
            changed_callers.add(caller)
        if uncertain:
            uncertain_callers.add(caller)
        for key, change in delta.items():
            if change:
                changes.setdefault(key, {})[caller] = change
    shifted = changed_callers if uncertain_callers else set()
    for key, deltas in changes.items():
        if min(deltas.values()) < 0 < max(deltas.values()):
            # A compliant atomic call stays compliant across paths. Its move cannot
            # explain a separate increase, but still affects the other caller.
            shifted.update(deltas.keys() - atomic_increases if key in compliant else deltas)
    return shifted


def mutations(scope: ReviewScope, authority: MutationPolicy) -> Row:
    policy = authority.policy
    http = (
        policy["schema"] == "factory-mutation-policy/3"
        and policy.get("call_grammar") == "owner-http/1"
    )
    if http != (authority.parser is not None):
        raise Refusal("invalid-request")
    rules = {} if http else {(r["module"], r["export"]): r for r in policy["rules"]}
    nested = "call_grammar" in policy
    scans = {label: _Scan(s, nested) for label, s in scope.snapshots.items()}
    selected = {
        path for path in scope.entries if any(matches(path, r["from"]) for r in policy["rules"])
    }
    for path in sorted(selected):
        owner = owner_of(policy, path)
        for scan in scans.values():
            scan.inspect(path, owner, rules, authority)
    coverage = scope.coverage(
        SUFFIXES, {k: s.coverage_gaps() for k, s in scans.items()}, included=selected
    )
    base, head = scans["base"], scans["head"]
    moves = _possible_moves(base, head)
    authority_digest = digest_obj(authority.evidence)
    groups: dict[str, list[Row]] = dict(findings=[], history=[], non_violations=[], uncertain=[])
    keys = base.calls.keys() | head.calls.keys()
    for rule in policy["rules"]:
        rule_id = rule["id"]
        old_gaps = base.gaps | base.rule_gaps.get(rule_id, {})
        new_gaps = head.gaps | head.rule_gaps.get(rule_id, {})
        gaps = sorted(old_gaps.keys() | new_gaps.keys())
        callers = {(path, fn) for rid, path, fn in keys if rid == rule_id}
        gap = next((p for p in gaps if matches(p, rule["from"])), None)
        if gap and not any(path == gap for path, _ in callers):
            callers.add((gap, ""))
        pairs = {
            key: (base.side((rule_id, *key), http=http), head.side((rule_id, *key), http=http))
            for key in sorted(callers)
        }
        shifted = _shifts(pairs, base, head, http=http, rule_kind=rule["kind"])
        # A disappearing or newly introduced declaration can exchange calls with an
        # existing caller. Its null count must never shield the other end of a move.
        unpaired = http and any(
            side["reason"] in ("scope-ambiguous", "missing-comparison-source")
            for pair in pairs.values()
            for side in pair
        )
        for (path, function), (before, after) in pairs.items():
            reason = None
            if gap:
                reason = old_gaps.get(gap) or new_gaps[gap]
            elif not scope.complete_trees:
                reason = "missing-object"
            elif path in moves:
                reason = "rename-ambiguous"
            elif (path, function) in shifted:
                reason = "scope-ambiguous" if nested else "rename-ambiguous"
            elif http:
                reason = before["reason"] or after["reason"]
                if unpaired and before["count"] != after["count"]:
                    reason = reason or "scope-ambiguous"
            status = "unknown" if reason else _status(before, after)
            if status is None:
                continue
            row = dict(
                status=status,
                reason=reason,
                gap_path=gap,
                coverage="unknown" if reason else "bounded",
                kind=rule["kind"],
                rule_id=rule_id,
                rule_digest=digest_obj(rule),
                owner=rule["owner"],
                source_owner=owner_of(policy, path) or "unknown",
                authority_digest=authority_digest,
                policy_digest=authority.evidence["projection_digest"],
                base=before,
                head=after,
            )
            if nested:
                row["function_digest"] = function or None
            if http:
                row.update(
                    classification="declared-owner-api",
                    origin=rule["origin"]["kind"],
                    origin_digest=digest_obj(rule["origin"]),
                    method_digest=digest_obj(rule["method"]),
                    route_digest=digest_obj(rule["route"]),
                )
            group = {
                "unknown": "uncertain",
                "non-violation": "non_violations",
                "new": "findings",
                "worsened": "findings",
            }.get(status, "history")
            groups[group].append(dict(id=digest_obj(row), **row))

    if groups["uncertain"]:
        if coverage["status"] == "bounded":
            coverage["status"] = "partial"
        reasons = {r["reason"] for r in groups["uncertain"]}
        coverage["reasons"] = sorted(reasons.union(coverage["reasons"]))
    if coverage["status"] == "not-run":
        coverage.update(status="unknown", reasons=["no-applicable-source"])
    if http:
        coverage.update(
            evidence_kind="declared-owner-http",
            not_verified=[
                "cross-module-resolution",
                "runtime-resolution",
                "client-object-identity",
                "configured-host",
                "fetch",
                "transforms",
                "transmitted-body",
                "execution",
                "runtime-authority",
                "transitive-semantics",
                "atomicity",
                "transactions",
                "sql",
                "storage",
            ],
        )
    return dict(
        schema="factory-mutation-scan/1",
        policy=authority.evidence,
        runtime_behavior="not-run",
        **coverage,
        **groups,
    )
