"""Report declared layer direction using the existing lexical scanner once.

This is an object-only, report-only projection. The external declaration pin is
not proof of policy authority. No repository, target code, graph, or provider is
accessed. The existing scanner owns finding identities and differential rules.
"""

import hashlib
import json
import posixpath
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from copy import deepcopy
from typing import Any

from factory_core.arch_diff import compare
from factory_core.arch_policy import forbids, matches, parse_policy
from factory_core.arch_scan import CONFIG, SUFFIXES, Edge, Identity, scan

_MAX_DECLARATION = 65_536
_MAX_TREE_METADATA = 16 * 1024 * 1024
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
_PIN = re.compile(r"[a-f0-9]{64}")
_STATUSES = (
    "outward_exact_rule_match",
    "outward_heuristic_candidate",
    "inward_or_same_observed",
    "heuristic_candidate",
    "unknown_source_role",
    "unknown_target_role",
    "unresolved",
)
_EXACT = "exact-relative-tree-path"
_HEURISTIC = "heuristic-relative"
_PARTIAL = {
    "outward_heuristic_candidate",
    "heuristic_candidate",
    "unknown_source_role",
    "unknown_target_role",
    "unresolved",
}


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(dict(items)) != len(items):
        raise ValueError("duplicate declaration key")
    return dict(items)


def _require(condition: bool, reason: str = "invalid layer declaration") -> None:
    if not condition:
        raise ValueError(reason)


def _closed(value: Any, keys: set[str]) -> bool:
    return isinstance(value, dict) and value.keys() == keys


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _path(value: Any, *, selector: bool = False) -> bool:
    limit = 512 if selector else 4096
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or unicodedata.normalize("NFC", value) != value
        or re.search(r"[\\\x00-\x1f\x7f-\x9f\ud800-\udfff]", value)
        or re.match(r"^[a-zA-Z]:", value)
        or (selector and re.search(r"[\*?\[\]]", value))
    ):
        return False
    body = value.removesuffix("/") if selector else value
    return bool(body) and all(p not in ("", ".", "..") for p in body.split("/"))


def _overlap(a: str, b: str) -> bool:
    return (
        a == b
        or (a.endswith("/") and (b.startswith(a) or b == a[:-1]))
        or (b.endswith("/") and (a.startswith(b) or a == b[:-1]))
    )


def parse_layer_declaration(raw: bytes, pin: str) -> dict[str, Any]:
    """Validate closed externally pinned declarations; no role inference."""
    _require(
        isinstance(raw, bytes)
        and len(raw) <= _MAX_DECLARATION
        and isinstance(pin, str)
        and _PIN.fullmatch(pin) is not None
        and _sha(raw) == pin,
        "layer declaration pin or size mismatch",
    )
    try:
        d = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise ValueError("invalid layer declaration JSON") from exc
    _require(_closed(d, {"schema", "revision", "layers"}))
    _require(d["schema"] == "factory-layer-direction/1" and _identifier(d["revision"]))
    layers = d["layers"]
    _require(isinstance(layers, list) and 2 <= len(layers) <= 16)
    seen: set[str] = set()
    selectors: list[str] = []
    for layer in layers:
        _require(_closed(layer, {"id", "paths"}))
        _require(_identifier(layer["id"]) and layer["id"] not in seen)
        seen.add(layer["id"])
        paths = layer["paths"]
        _require(isinstance(paths, list) and 1 <= len(paths) <= 256)
        for path in paths:
            _require(_path(path, selector=True))
            _require(len(selectors) < 1024 and not any(_overlap(path, p) for p in selectors),
                     "overlapping or excessive layer selectors")
            selectors.append(path)
    return {**d, "declaration_sha256": pin, "raw": raw}


def compile_layer_policy(declaration: dict[str, Any]) -> dict[str, Any]:
    """Generate only ordinary existing forbidden-dependency rules."""
    _require(_closed(declaration, {"schema", "revision", "layers", "declaration_sha256", "raw"}))
    parsed = parse_layer_declaration(declaration["raw"], declaration["declaration_sha256"])
    _require(parsed == declaration, "modified layer declaration")
    rule_map: dict[str, dict[str, str]] = {}
    rules = []
    for i, source in enumerate(parsed["layers"]):
        for target in parsed["layers"][:i]:
            rule_id = f"layer-direction:{source['id']}:{target['id']}"
            rule_map[rule_id] = {"source_layer": source["id"], "target_layer": target["id"]}
            rules.append({
                "id": rule_id, "kind": "forbidden-dependency",
                "from": source["paths"], "to": target["paths"],
            })
    policy_bytes = _canonical({
        "schema": "factory-arch-policy/1",
        "revision": parsed["revision"],
        "rules": sorted(rules, key=lambda r: r["id"]),
    })
    policy_pin = _sha(policy_bytes)
    return dict(
        declaration=parsed, policy={**parse_policy(policy_bytes), "sha256": policy_pin},
        policy_bytes=policy_bytes, policy_sha256=policy_pin,
        declaration_sha256=parsed["declaration_sha256"], rule_map=rule_map,
    )


def _compiled(compiled: dict[str, Any]) -> dict[str, Any]:
    _require(_closed(compiled, {
        "declaration", "policy", "policy_bytes", "policy_sha256",
        "declaration_sha256", "rule_map",
    }))
    fresh = compile_layer_policy(compiled["declaration"])
    _require(fresh == compiled, "modified compiled policy")
    return fresh


def _role(path: str, compiled: dict[str, Any]) -> str | None:
    if not path.endswith(SUFFIXES):
        return None
    for layer in compiled["declaration"]["layers"]:
        if matches(path, layer["paths"]):
            return layer["id"]
    return None


def _inventory_pin(inventory: dict[str, str]) -> str:
    _require(isinstance(inventory, dict), "invalid inventory")
    size = 0
    for path, oid in inventory.items():
        _require(_path(path) and isinstance(oid, str) and 0 < len(oid) <= 128
                 and not re.search(r"[^a-zA-Z0-9_.:-]", oid), "invalid inventory entry")
        size += len(path.encode("utf-8")) + len(oid) + 16
        _require(size <= _MAX_TREE_METADATA, "inventory too large")
    return _sha(_canonical(inventory))


def _wanted(entries: dict[str, tuple[str, int | None]]) -> dict[str, int]:
    _require(isinstance(entries, dict), "invalid entries")
    wanted: dict[str, int] = {}
    sizes: dict[str, int] = {}
    supported = 0
    for path, entry in entries.items():
        _require(_path(path) and isinstance(entry, tuple) and len(entry) == 2,
                 "invalid tree entry")
        oid, size = entry
        _require(isinstance(oid, str) and
                 (size is None or type(size) is int and size >= 0), "invalid tree entry")
        if size is not None:
            _require(oid not in sizes or sizes[oid] == size, "inconsistent object size")
            sizes[oid] = size
        if not path.endswith(SUFFIXES):
            continue
        supported += 1
        _require(supported <= CONFIG["max_files"], "too many supported files")
        if size is not None and size <= CONFIG["max_file_bytes"]:
            wanted[oid] = size
    return wanted


def _checked_contents(
    contents: Iterable[tuple[str, bytes]], wanted: dict[str, int]
) -> Iterator[tuple[str, bytes]]:
    seen: set[str] = set()
    try:
        iterator = iter(contents)
    except TypeError as exc:
        raise ValueError("invalid blob iterable") from exc
    for item in iterator:
        _require(isinstance(item, tuple) and len(item) == 2, "invalid blob row")
        oid, data = item
        _require(
            isinstance(oid, str) and oid in wanted and oid not in seen
            and isinstance(data, bytes) and len(data) == wanted[oid],
            "unexpected, duplicate or incomplete blob",
        )
        seen.add(oid)
        yield oid, data
    _require(seen == wanted.keys(), "missing supported blob")


def _classify_edge(
    source: str | None, target: str | None, resolution: str,
    compiled: dict[str, Any], ranks: dict[str, int],
) -> tuple[str, str | None]:
    rule_id = None
    if source is None:
        status = "unknown_source_role"
    elif resolution == "unresolved":
        status = "unresolved"
    elif target is None:
        status = "unknown_target_role"
    elif ranks[source] > ranks[target]:
        rule_id = f"layer-direction:{source}:{target}"
        _require(rule_id in compiled["rule_map"], "inconsistent layer rule")
        status = (
            "outward_exact_rule_match" if resolution == _EXACT else "outward_heuristic_candidate"
        )
    else:
        status = "inward_or_same_observed" if resolution == _EXACT else "heuristic_candidate"
    return status, rule_id



def _observation(
    edge: Edge, entries: dict[str, tuple[str, int | None]], compiled: dict[str, Any],
    roles: dict[str, str | None], ranks: dict[str, int],
) -> dict[str, Any]:
    source = roles[edge.source]
    target_path = edge.target[5:] if edge.target and edge.target.startswith("path:") else None
    target = roles.get(target_path) if target_path else None
    target_blob = entries[target_path][0] if target_path in entries else None
    if edge.specifier is None or edge.target is None:
        resolution = "unresolved"
    elif target_path is None:
        resolution = "package-symbolic"
    else:
        literal = posixpath.normpath(posixpath.join(posixpath.dirname(edge.source), edge.specifier))
        resolution = _EXACT if (
            edge.specifier.startswith(("./", "../")) and literal == target_path
            and target_path in entries and entries[target_path][1] is not None
        ) else _HEURISTIC
    status, rule_id = _classify_edge(source, target, resolution, compiled, ranks)
    return dict(
        kind=edge.kind, span=edge.span, target=edge.target, target_blob=target_blob,
        source_layer=source, target_layer=target, resolution=resolution,
        status=status, rule_id=rule_id,
    )


def scan_layers(
    commit: str, tree: str, entries: dict[str, tuple[str, int | None]],
    contents: Iterable[tuple[str, bytes]], compiled: dict[str, Any],
) -> dict[str, Any]:
    """One lexical scan, with a separate observational layer projection."""
    c = _compiled(compiled)
    wanted = _wanted(entries)
    inventory = {p: entry[0] for p, entry in entries.items()}
    inv_pin = _inventory_pin(inventory)
    roles = {p: _role(p, c) for p in entries}
    ranks = {v["id"]: i for i, v in enumerate(c["declaration"]["layers"])}
    rows: dict[str, dict[str, Any]] = {
        p: dict(path=p, blob=entries[p][0], layer=roles[p],
                status="partial" if roles[p] is None else "static-only", edges=[])
        for p in sorted(entries) if p.endswith(SUFFIXES)
    }
    gaps: list[dict[str, Any]] = [
        dict(path=p, blob=r["blob"], reason="layer-unknown_source_role", span=None)
        for p, r in rows.items() if r["layer"] is None
    ]
    counts: Counter[str] = Counter(dict.fromkeys(_STATUSES, 0))

    def observe(edge: Edge) -> None:
        # An invalid escape in a quoted import is a parse gap in scope.partial.
        # A dynamic specifier also lacks a literal but still counts as a dependency.
        if edge.kind == "unparseable":
            return
        record = _observation(edge, entries, c, roles, ranks)
        row = rows[edge.source]
        row["edges"].append(record)
        status = record["status"]
        counts[status] += 1
        if status in _PARTIAL:
            row["status"] = "partial"
            gaps.append(dict(path=edge.source, blob=row["blob"],
                             reason="layer-" + status, span=edge.span))

    snapshot = scan(commit, tree, entries, _checked_contents(contents, wanted),
                    c["policy"], observe=observe)
    gaps.extend(snapshot["scope"]["partial"])
    for gap in gaps:
        if gap["path"] in rows:
            rows[gap["path"]]["status"] = "partial"
    # All metadata is deterministic independent of the caller's blob batch order.
    partial = [json.loads(k) for k in sorted({_canonical(g) for g in gaps})]
    for row in rows.values():
        row["edges"].sort(key=lambda e: (e["span"]["start_byte"], e["span"]["end_byte"],
                                         e["kind"], e["target"] or ""))
    file_counts = dict(
        declared=sum(row["layer"] is not None for row in rows.values()),
        undeclared=sum(row["layer"] is None for row in rows.values()),
        partial=sum(row["status"] == "partial" for row in rows.values()),
        static_only=sum(row["status"] == "static-only" for row in rows.values()),
    )
    coverage = dict(
        schema="factory-layer-coverage/1", declaration_sha256=c["declaration_sha256"],
        policy_sha256=c["policy_sha256"], inventory_sha256=inv_pin,
        commit=commit, tree=tree, status="partial" if partial else "static-only",
        files=list(rows.values()), edge_counts=dict(counts), file_counts=file_counts,
        outside_typescript_files=len(entries)-len(rows), partial=partial,
    )
    return dict(scanner_snapshot=snapshot, layer_coverage=coverage)


def _validate_coverage(
    s: dict[str, Any], cov: dict[str, Any], inventory: dict[str, str],
    compiled: dict[str, Any],
) -> None:
    # Rebuild the aggregate from its observed file/edge records and original
    # scanner gap list; a missing aggregate must not convert uncertainty to clean.
    raw_gaps = s["scope"]["partial"]
    _require(isinstance(raw_gaps, list) and s["scope"]["status"] ==
             ("partial" if raw_gaps else "conclusive"), "inconsistent scanner scope")
    ranks = {v["id"]: i for i, v in enumerate(compiled["declaration"]["layers"])}
    counts: Counter[str] = Counter(dict.fromkeys(_STATUSES, 0))
    gaps = list(raw_gaps)
    rows = cov["files"]
    by_path = {row["path"]: row for row in rows}
    _require(len(by_path) == len(rows), "duplicate coverage file")
    for gap in raw_gaps:
        p = gap["path"]
        _require(p in by_path and gap["blob"] == inventory[p], "invalid scanner gap")
    for row in rows:
        p, source = row["path"], row["layer"]
        if source is None:
            gaps.append(dict(path=p, blob=row["blob"],
                             reason="layer-unknown_source_role", span=None))
        for edge in row["edges"]:
            resolution = edge["resolution"]
            target = edge["target"]
            _require(
                resolution == "unresolved" and target is None
                or resolution == "package-symbolic" and isinstance(target, str)
                and target.startswith("package:")
                or resolution in (_EXACT, _HEURISTIC) and isinstance(target, str)
                and target.startswith("path:"),
                "inconsistent edge resolution",
            )
            status, rule_id = _classify_edge(
                source, edge["target_layer"], resolution, compiled, ranks,
            )
            _require(edge["status"] == status and edge["rule_id"] == rule_id,
                     "inconsistent edge classification")
            counts[status] += 1
            if status in _PARTIAL:
                gaps.append(dict(path=p, blob=row["blob"], reason="layer-" + status,
                                 span=edge["span"]))
    expected = [json.loads(k) for k in sorted({_canonical(g) for g in gaps})]
    paths_with_gaps = {g["path"] for g in expected}
    _require(all(row["status"] == ("partial" if row["path"] in paths_with_gaps else "static-only")
                 for row in rows), "inconsistent file coverage")
    file_counts = dict(
        declared=sum(row["layer"] is not None for row in rows),
        undeclared=sum(row["layer"] is None for row in rows),
        partial=sum(row["status"] == "partial" for row in rows),
        static_only=sum(row["status"] == "static-only" for row in rows),
    )
    _require(cov["partial"] == expected and cov["edge_counts"] == dict(counts)
             and cov["file_counts"] == file_counts
             and cov["status"] == ("partial" if expected else "static-only")
             and cov["outside_typescript_files"] == len(inventory)-len(rows),
             "contradictory layer coverage aggregate")



def _expected_findings(
    files: list[dict[str, Any]], rules: list[dict[str, Any]],
) -> tuple[dict[Identity, Counter[bytes]], dict[Identity, set[bytes]]]:
    """Scanner rules match paths even when the target has no scannable layer role."""
    expected: dict[Identity, Counter[bytes]] = {}
    exact_spans: dict[Identity, set[bytes]] = {}
    for row in files:
        source = row["path"]
        applicable = [rule for rule in rules if matches(source, rule["from"])]
        for edge in row["edges"]:
            target = edge["target"]
            if target is None:
                continue
            for rule in applicable:
                if not forbids(rule, target):
                    continue
                identity = Identity(rule["id"], source, target, edge["kind"])
                span = _canonical(edge["span"])
                expected.setdefault(identity, Counter())[span] += 1
                if edge["resolution"] == _EXACT:
                    exact_spans.setdefault(identity, set()).add(span)
    return expected, exact_spans


def _occurrence_counts(
    s: dict[str, Any], identity: Identity, blob: str,
    occurrences: list[dict[str, Any]], exact_spans: set[bytes],
) -> Counter[bytes]:
    """Bind each occurrence to its revision, source blob and exact path evidence."""
    counts: Counter[bytes] = Counter()
    for occurrence in occurrences:
        span = _canonical(occurrence["span"])
        specifier = occurrence["specifier"]
        _require(occurrence["commit"] == s["commit"] and occurrence["tree"] == s["tree"]
                 and occurrence["blob"] == blob
                 and isinstance(specifier, str), "contradictory scanner occurrence")
        if span in exact_spans:
            _require(specifier.startswith(("./", "../")) and
                     "path:" + posixpath.normpath(posixpath.join(
                         posixpath.dirname(identity.source_path), specifier
                     )) == identity.target, "contradictory exact scanner specifier")
        counts[span] += 1
    return counts


def _validate_findings(
    s: dict[str, Any], cov: dict[str, Any], rules: list[dict[str, Any]],
) -> None:
    """Require each scanner occurrence to correspond to one observed forbidden edge."""
    expected, exact_spans = _expected_findings(cov["files"], rules)
    file_blobs = {row["path"]: row["blob"] for row in cov["files"]}
    observed: dict[Identity, Counter[bytes]] = {}
    for group in s["findings"]:
        identity = Identity(**group["identity"])
        occurrences = group["occurrences"]
        _require(identity in expected and identity not in observed
                 and isinstance(occurrences, list) and bool(occurrences),
                 "contradictory scanner finding group")
        observed[identity] = _occurrence_counts(
            s, identity, file_blobs[identity.source_path], occurrences,
            exact_spans.get(identity, set()),
        )
    _require(observed == expected, "contradictory scanner findings and observed edges")



def _validate_snapshot(
    wrapped: dict[str, Any], inventory: dict[str, str], compiled: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    _require(_closed(wrapped, {"scanner_snapshot", "layer_coverage"}), "invalid snapshot")
    s, cov = wrapped["scanner_snapshot"], wrapped["layer_coverage"]
    _require(isinstance(s, dict) and isinstance(cov, dict)
             and cov.get("schema") == "factory-layer-coverage/1"
             and cov.get("policy_sha256") == compiled["policy_sha256"]
             and cov.get("declaration_sha256") == compiled["declaration_sha256"]
             and cov.get("inventory_sha256") == _inventory_pin(inventory)
             and cov.get("commit") == s.get("commit") and cov.get("tree") == s.get("tree")
             and s.get("policy") == {"sha256": compiled["policy_sha256"],
                                     "revision": compiled["policy"]["revision"]},
             "snapshot pin mismatch")
    seen = set()
    for row in cov["files"]:
        p = row["path"]
        _require(p not in seen and p in inventory and inventory[p] == row["blob"]
                 and p.endswith(SUFFIXES) and row["layer"] == _role(p, compiled),
                 "layer evidence inventory mismatch")
        seen.add(p)
        for edge in row["edges"]:
            if edge["target"] and edge["target"].startswith("path:"):
                target = edge["target"][5:]
                _require(target in inventory and edge["target_blob"] == inventory[target]
                         and edge["target_layer"] == _role(target, compiled),
                         "target evidence mismatch")
            _require(edge["source_layer"] == row["layer"], "source evidence mismatch")
    _require(seen == {p for p in inventory if p.endswith(SUFFIXES)}, "incomplete layer evidence")
    _validate_coverage(s, cov, inventory, compiled)
    _validate_findings(s, cov, compiled["policy"]["rules"])
    return s, cov


def _augmented(s: dict[str, Any], cov: dict[str, Any]) -> dict[str, Any]:
    copy = deepcopy(s)
    copy["scope"]["partial"] = deepcopy(cov["partial"])
    copy["scope"]["status"] = "partial" if cov["partial"] else "conclusive"
    return copy


def _exact_occurrences(s: dict[str, Any], cov: dict[str, Any], identity: dict[str, Any]) -> bool:
    """Match projection evidence to identical existing scanner occurrences."""
    occurrence_lists = [f["occurrences"] for f in s["findings"] if f["identity"] == identity]
    file_rows = [f for f in cov["files"] if f["path"] == identity["source_path"]]
    if len(occurrence_lists) != 1 or len(file_rows) != 1:
        return False
    rows = [
        e for e in file_rows[0]["edges"] if e["rule_id"] == identity["rule_id"]
        and e["target"] == identity["target"] and e["kind"] == identity["edge_kind"]
    ]
    return (
        bool(rows)
        and identity["target"].startswith("path:")
        and all(
            isinstance(o.get("specifier"), str)
            and o["specifier"].startswith(("./", "../"))
            and posixpath.normpath(posixpath.join(
                posixpath.dirname(identity["source_path"]), o["specifier"]
            )) == identity["target"][5:]
            for o in occurrence_lists[0]
        )
        and all(e["status"] == "outward_exact_rule_match" and e["resolution"] == _EXACT
                for e in rows)
        and Counter(_canonical(e["span"]) for e in rows) ==
        Counter(_canonical(o["span"]) for o in occurrence_lists[0])
    )


def compare_layers(
    base: dict[str, Any], head: dict[str, Any], inventories: dict[str, dict[str, str]],
    compiled: dict[str, Any], *, head_compiled: dict[str, Any] | None = None,
    policy_only: bool = False,
) -> dict[str, Any]:
    """Use existing differential and qualify why each row is review-only."""
    try:
        return _compare_layers(base, head, inventories, compiled, head_compiled, policy_only)
    except (KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError("malformed layer comparison evidence") from exc


def _compare_layers(
    base: dict[str, Any], head: dict[str, Any], inventories: dict[str, dict[str, str]],
    compiled: dict[str, Any], head_compiled: dict[str, Any] | None, policy_only: bool,
) -> dict[str, Any]:
    c = _compiled(compiled)
    _require(_closed(inventories, {"base", "head"}), "invalid inventory pair")
    hc = _compiled(head_compiled) if head_compiled is not None else c
    _require(
        (head_compiled is not None and hc["declaration_sha256"] != c["declaration_sha256"])
        if policy_only else hc == c,
        "cannot change policy with code",
    )
    b, bc = _validate_snapshot(base, inventories["base"], c)
    h, cc = _validate_snapshot(head, inventories["head"], hc)
    if policy_only:
        _require(
            b["commit"] == h["commit"] and b["tree"] == h["tree"]
            and inventories["base"] == inventories["head"],
            "policy-only requires same objects",
        )
    else:
        _require(b["commit"] != h["commit"], "code comparison requires distinct commits")
    compared = compare(
        {"base": _augmented(b, bc), "head": _augmented(h, cc)},
        inventories, hc["policy"]["rules"], policy_only,
    )
    before, after = inventories["base"], inventories["head"]
    old_paths: dict[str, list[str]] = {}
    for path, oid in before.items():
        old_paths.setdefault(oid, []).append(path)
    new_paths: dict[str, list[str]] = {}
    for path, oid in after.items():
        new_paths.setdefault(oid, []).append(path)
    layer_review = []
    for row in compared["differential"]:
        identity, status = row["identity"], row["status"]
        path = identity["source_path"]
        oid = after.get(path, "")
        arrived = path in after and before.get(path) != oid
        if policy_only:
            classification = "policy_change_only"
        elif status == "rename_ambiguous" and arrived and row["head_occurrences"] > 0:
            # Only a head-side arriving blob with nonunique departed lineage
            # is a relocation candidate, including a replaced destination.
            # Old-side rows stay not_new even if the path now holds a new blob.
            predecessors = old_paths.get(oid, [])
            departed = [old for old in predecessors if after.get(old) != oid]
            nonunique = bool(departed) and (
                len(predecessors) != 1 or len(new_paths.get(oid, [])) != 1
            )
            classification = "candidate_only" if nonunique else "not_new"
        elif status in ("new", "worsened") and row.get("reason") == "rename_ambiguous":
            # More occurrences in an ambiguous move are retained by the raw
            # differential, but do not establish which source edge is new.
            classification = "candidate_only"
        elif status in ("new", "worsened"):
            predecessors = old_paths.get(oid, []) if arrived else []
            departed = [old for old in predecessors if after.get(old) != oid]
            unique_relocation = (
                len(predecessors) == len(departed) == len(new_paths.get(oid, [])) == 1
            )
            if unique_relocation and _role(departed[0], c) != _role(path, hc):
                # Moving the importer cannot establish an unsupported target's layer.
                target_path = identity["target"].removeprefix("path:")
                classification = (
                    "scope_transition" if _role(target_path, hc) is not None else "candidate_only"
                )
            elif departed and not unique_relocation:
                classification = "candidate_only"
            elif _exact_occurrences(h, cc, identity) and not any(
                gap["path"] == path for cov in (bc, cc) for gap in cov["partial"]
            ):
                classification = "new_exact_rule_match"
            else:
                classification = "candidate_only"
        else:
            classification = "not_new"
        layer_review.append(dict(identity=identity, status=status, classification=classification))
    compared["limitations"].extend([
        "Layer roles are caller-declared; a pin does not establish policy authority.",
        "Exact tree paths are lexical observations, not actual symbol or runtime effect proof.",
        "Heuristic resolution, external symbols and unmapped roles remain partial.",
        "New exact rule matches are for review, not proof of code authorship or a human label.",
    ])
    return dict(**compared, layer_review=layer_review,
                mode="policy-only" if policy_only else "code-differential", base=base, head=head)
