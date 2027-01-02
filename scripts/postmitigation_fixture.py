#!/usr/bin/env python3
"""Pure report-only classification of synthetic pinned post-mitigation evidence."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

MAX_PACKET = 4 * 1024 * 1024
MAX_RECEIPT = 1024 * 1024
HASH = re.compile(r"sha256:[a-f0-9]{64}\Z")
OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}\Z")
SCHEMAS = {
    "factory-advisory-scan/1",
    "factory-arch-scan/1",
    "factory-arch-layer-scan/1",
    "arch-feedback-fixture-v2",
}
COVERAGE = {"complete", "partial", "unknown", "static-only", "not-core"}
# Native refactor_checks.authorize admits only these two literal recipe
# vectors (refactor_isolation.FLAGS). This fixture never executes either.
CHECK_VECTORS = {
    "build": ["python", "-I", "-B", "-S", "-X", "pycache_prefix={cache}",
              "-m", "py_compile", "{source}"],
    "behavior": ["python", "-I", "-B", "-S", "{tests}", "{source}", "{challenge}"],
}


def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha(b):
    return "sha256:" + hashlib.sha256(b).hexdigest()


def digest(x):
    return sha(canonical(x))


def pairs(xs):
    d = dict(xs)
    if len(d) != len(xs):
        raise ValueError("duplicate")
    return d


def strict(raw):
    return json.loads(
        raw.decode("utf-8", "strict"),
        object_pairs_hook=pairs,
        parse_constant=lambda x: (_ for _ in ()).throw(ValueError("constant")),
    )


def exact(x, keys):
    if not isinstance(x, dict) or set(x) != set(keys.split()):
        raise ValueError("fields")
    return x


def need(x, keys):
    if not isinstance(x, dict) or not set(keys.split()) <= set(x):
        raise ValueError("missing fields")
    return x


def ident(x):
    if not isinstance(x, str) or not IDENT.fullmatch(x):
        raise ValueError("identity")
    return x


def pin(x):
    if not isinstance(x, str) or not HASH.fullmatch(x):
        raise ValueError("pin")
    return x


def oid(x):
    if not isinstance(x, str) or not OID.fullmatch(x):
        raise ValueError("git object")
    return x


def intv(x):
    if type(x) is not int or x < 0 or x > 2**53 - 1:
        raise ValueError("integer")
    return x


def review_id(x):
    if isinstance(x, str):
        return ident(x)
    if intv(x) == 0:
        raise ValueError("review identity")
    return x


def consistent_git_pairs(*pairs):
    known = {}
    for commit, tree in pairs:
        oid(commit)
        oid(tree)
        if len(commit) != len(tree):
            return False
        if known.setdefault(commit, tree) != tree:
            return False
    return True


def consistent_owner_drift(value):
    drift = need(value, "status")
    if drift["status"] == "complete":
        if intv(drift["new"]) != 0 or intv(drift["worsened"]) != 0:
            return False
    elif drift["status"] == "no-new-findings":
        need(drift, "reasons findings")
        for key in ("new", "worsened"):
            if key in drift and intv(drift[key]) != 0:
                return False
    else:
        return False
    return all(key not in drift or drift[key] == [] for key in ("reasons", "findings"))


def scanner_receipt(value, schema, *, required=False):
    receipt = need(value, "schema digest" if required else "")
    if "schema" in receipt and receipt["schema"] != schema:
        raise ValueError("scanner schema")
    if "digest" in receipt:
        pin(receipt["digest"])
    return receipt


def explicit_matches(row, expected):
    """Only supplied, known bindings participate; absence is never filled."""
    for key, value in expected.items():
        if key in row and canonical(row[key]) != canonical(value):
            raise ValueError("contradictory native evidence")


def overlapping_equal(left, right):
    """Compare common explicit fields of minimized native receipt objects."""
    if isinstance(left, dict) and isinstance(right, dict):
        for key in left.keys() & right.keys():
            overlapping_equal(left[key], right[key])
    elif canonical(left) != canonical(right):
        raise ValueError("contradictory native receipt fields")


def optional_object(row, key):
    return need(row[key], "") if key in row else {}


def native_policy(row):
    if "sha256" in row and (
        not isinstance(row["sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", row["sha256"])
    ):
        raise ValueError("native architecture policy digest")
    if "revision" in row:
        ident(row["revision"])
    return row


# Native advisory_scan._LIMITS; only explicit receipt fields are compared.
NATIVE_ADVISORY_LIMITS = dict(paths=32, files=200, file_bytes=128 * 1024,
                              total_bytes=4 * 1024 * 1024, tree_bytes=4 * 1024 * 1024,
                              results=50)


def native_absence_covers(row, selected_path):
    """A missing path component entails absence of its selected descendants."""
    path = row.get("path")
    if not isinstance(path, str):
        raise ValueError("native advisory scope path")
    component = row.get("component", path)
    if (not isinstance(component, str) or not component
            or not (path == component or path.startswith(component + "/"))):
        raise ValueError("native absence component")
    # probe_paths emits existing entry details only with status unknown.
    if (("status" in row and row["status"] != "absent")
            or "mode" in row or "object" in row):
        raise ValueError("native absence contradicts existing entry")
    return selected_path == component or selected_path.startswith(component + "/")


def native_advisory_scope(scope, selected_path, required_bytes=None, single_file=False):
    """The selected native rule needs complete bounded advisory source coverage."""
    explicit_matches(scope, {"status": "bounded-static-only", "excluded_files": 0,
                             "unmatched_paths": [], "unknowns": []})
    counts = {key: intv(scope[key]) for key in (
        "files_scanned", "python_files", "source_bytes", "comparison_bodies",
    ) if key in scope}
    files = counts.get("files_scanned")
    python = counts.get("python_files")
    size = counts.get("source_bytes")
    bodies = counts.get("comparison_bodies")
    if any(count is not None and count > NATIVE_ADVISORY_LIMITS["files"]
           for count in (files, python)):
        raise ValueError("native advisory file limit")
    if python is not None and files is not None and python > files:
        raise ValueError("contradictory advisory source count")
    if size is not None and (
        size > NATIVE_ADVISORY_LIMITS["total_bytes"]
        or (files is not None and size > files * NATIVE_ADVISORY_LIMITS["file_bytes"])
    ):
        raise ValueError("native advisory byte limit")
    if (files == 0 or size == 0 or (single_file and python == 0)) and bodies not in (None, 0):
        raise ValueError("comparison body without source")
    if required_bytes is not None:
        if files == 0 or python == 0 or (size is not None and size < required_bytes):
            raise ValueError("missing selected Python source coverage")
    # Native path probing must find the selected regular leaf or prove its
    # absence; a historical directory at that leaf is unknown, not complete.
    if single_file and (files not in (None, 0, 1) or python not in (None, 0, 1)
                        or (files is not None and python is not None and files != python)
                        or (python == 0 and size not in (None, 0))
                        or (size is not None and size > NATIVE_ADVISORY_LIMITS["file_bytes"])):
        raise ValueError("contradictory single-file advisory scope")
    for key in ("proven_absent", "non_source"):
        if key in scope:
            if not isinstance(scope[key], list):
                raise ValueError("native advisory scope list")
            for row in scope[key]:
                if not isinstance(row, dict) or not isinstance(row.get("path"), str):
                    raise ValueError("native advisory scope path")
                if key == "non_source":
                    if row["path"] == selected_path:
                        raise ValueError("selected Python source absent from head coverage")
                elif native_absence_covers(row, selected_path):
                    if required_bytes is not None:
                        raise ValueError("selected Python source absent from head coverage")
                    if single_file and any(value != 0 for value in counts.values()):
                        raise ValueError("source counts contradict selected leaf absence")


def native_arch_scope(scope):
    # Partial scan outside owner-policy rule sources can remain valid; never
    # infer applicable policy paths from a partial scanner receipt.
    if "files_scanned" in scope:
        intv(scope["files_scanned"])
    if "status" in scope and scope["status"] not in ("partial", "conclusive"):
        raise ValueError("native architecture scope status")
    if "partial" in scope:
        partial = scope["partial"]
        if not isinstance(partial, list):
            raise ValueError("native architecture partial scope")
        explicit_matches(scope, {"status": "partial" if partial else "conclusive"})


def native_replacement_possible(span_bytes, replacement_bytes):
    """Exact bounded arithmetic for the native four-line branch replacement."""
    # i is original indentation, j is nested indentation, e is expression
    # width, and n selects zero, one or two native "not " prefixes.
    # S = 36 + 4*i + 2*j + e; R = 10 + i + e + 4*n.
    # For fixed n and D=S-R, k=D-26+4*n=3*i+2*j.
    # The smallest positive i with k's parity maximizes available e and j;
    # if it fails either bound, every larger same-parity i fails too.
    shrink = span_bytes - replacement_bytes
    for n in (0, 1, 2):
        k = shrink - 26 + 4 * n
        i = 1 if k % 2 else 2
        expression_minimum = 5 if n == 0 else 1
        if k >= 3 * i + 2 and k + i <= span_bytes - 36 - expression_minimum:
            return True
    return False


def native_joint_scopes(plan, original, measured, original_minimum, after_minimum, removed):
    """Merge explicit constraints, never manufacture receipt fields or evidence."""
    base_tree = plan["merge_base_tree"]
    before_tree = plan["tree"]
    after_tree = plan["delta"]["after_tree"]
    selected = plan["patch"]["path"]
    single = plan["paths"] == [selected]
    keys = ("files_scanned", "python_files", "source_bytes", "comparison_bodies")
    invariant = ("files_scanned", "python_files", "comparison_bodies")
    views = {tree: {} for tree in (base_tree, before_tree, after_tree)}
    absent = set()
    shared = {}
    for receipt, head_tree in ((original, before_tree), (measured, after_tree)):
        snapshots = optional_object(receipt, "snapshots")
        for side, tree in (("base", base_tree), ("head", head_tree)):
            scope = optional_object(optional_object(snapshots, side), "scope")
            for key in keys:
                if key in scope:
                    count = intv(scope[key])
                    if views[tree].setdefault(key, count) != count:
                        raise ValueError("contradictory same-tree advisory count")
                    if tree in (before_tree, after_tree) and key in invariant:
                        if shared.setdefault(key, count) != count:
                            raise ValueError("contradictory invariant advisory count")
            if isinstance(scope.get("proven_absent"), list) and any(
                isinstance(row, dict) and native_absence_covers(row, selected)
                for row in scope["proven_absent"]
            ):
                absent.add(tree)
    for tree in (before_tree, after_tree):
        views[tree].update(shared)
    for tree, scope in views.items():
        required = original_minimum if tree == before_tree else (
            after_minimum if tree == after_tree else None
        )
        native_advisory_scope(scope, selected, required, single_file=single)
        if tree in absent and (required is not None or (
            single and any(value != 0 for value in scope.values())
        )):
            raise ValueError("source counts contradict selected leaf absence")

    def interval(tree, minimum):
        scope = views[tree]
        maximum = NATIVE_ADVISORY_LIMITS["total_bytes"]
        if single:
            maximum = min(maximum, NATIVE_ADVISORY_LIMITS["file_bytes"])
        if "files_scanned" in scope:
            maximum = min(maximum, scope["files_scanned"] * NATIVE_ADVISORY_LIMITS["file_bytes"])
        if "source_bytes" in scope:
            return max(minimum, scope["source_bytes"]), min(maximum, scope["source_bytes"])
        return minimum, maximum

    before_low, before_high = interval(before_tree, original_minimum)
    after_low, after_high = interval(after_tree, after_minimum)
    if before_low > before_high or after_low > after_high:
        raise ValueError("no viable native source byte interval")
    # D=before-after. Intersect the relaxed bounded native grammar ranges
    # with the total intervals; feasibility is necessary, never source proof.
    d_low, d_high = before_low - after_high, before_high - after_low
    for n in (0, 1, 2):
        expression_minimum = 5 if n == 0 else 1
        for i in (1, 2):
            offset = 26 - 4 * n
            lo = max(3 * i + 2, d_low - offset)
            hi = min(removed - 36 - expression_minimum - i, d_high - offset)
            lo += (i - lo) % 2
            if lo <= hi:
                return
    raise ValueError("no viable native replacement byte interval")


def native_receipts(plan, original, recheck=None):
    """Check explicit scanner/graph pins without synthesizing missing evidence."""
    delta = plan["delta"]
    base_tree = plan["merge_base_tree"]
    # Native branch suggestions are novel against the merge base. A selected
    # suggestion cannot originate in the identical tree, even if counts were omitted.
    if plan["tree"] == base_tree:
        raise ValueError("selected native branch not novel")
    original_advisory = optional_object(original, "advisory")
    measured_advisory = optional_object(recheck, "advisory") if recheck is not None else {}
    before_count = (
        intv(original_advisory["patch_count"]) if "patch_count" in original_advisory else None
    )
    after_count = (
        intv(measured_advisory["patch_count"]) if "patch_count" in measured_advisory else None
    )
    # Native advisory results are capped at 50 and the complete native
    # refactor receipt refuses truncation. The selected original consumes one.
    if (before_count is not None and not 1 <= before_count <= 50) or (
        after_count is not None and after_count > 49
    ) or (
        before_count is not None and after_count is not None and before_count != after_count + 1
    ):
        raise ValueError("contradictory native patch count")
    # Only supplied counts constrain the number of other candidates; the
    # selected branch itself is explicit even when both counts are omitted.
    remaining = after_count if after_count is not None else (
        before_count - 1 if before_count is not None else None
    )
    if delta["after_tree"] == base_tree:
        # An identical measured tree has no remaining novel branches.
        if remaining is not None and remaining != 0:
            raise ValueError("remaining native branches contradict identical base tree")
        remaining = 0
    # Each distinct top-level function needs at least "def a():\n" (9
    # bytes, one line) plus its indivisible 43-byte/four-line branch.
    # The selected function also needs its header in the prefix.
    span = plan["patch"]["span"]
    start = intv(span["start_byte"])
    original_minimum = intv(span["end_byte"])
    line = intv(span["line"])
    if (line < 2 or start < 9 + line - 2
            or original_minimum > NATIVE_ADVISORY_LIMITS["file_bytes"]):
        raise ValueError("impossible native selected function bounds")
    removed = original_minimum - start
    # Additional prefix lines still occupy bytes. Each preceding function
    # uses five of those lines, so it adds 52-5 bytes to their minimum.
    prefix_capacity = min((start - line - 7) // 47, (line - 2) // 5)
    other_bytes = 52 * max(0, remaining - prefix_capacity) if remaining is not None else 0
    # For the native grammar the smallest span is 43 bytes. At every
    # feasible odd/even span the minimum replacement is 16/17 bytes:
    # expression width may increase by one, or nested indentation by one
    # adds two removed bytes without increasing replacement width.
    if removed < 43:
        raise ValueError("impossible native branch source span")
    replacement_minimum = 16 if removed % 2 else 17
    # Prefix capacity is already accounted for; the remaining indivisible
    # spans need complete bytes outside both prefix and selected interval.
    original_minimum += other_bytes
    after_minimum = start + replacement_minimum + other_bytes
    native_joint_scopes(
        plan, original_advisory, measured_advisory, original_minimum, after_minimum, removed,
    )
    original_head = optional_object(optional_object(original_advisory, "snapshots"), "head")
    original_scope = optional_object(original_head, "scope")
    original_bytes = (
        intv(original_scope["source_bytes"]) if "source_bytes" in original_scope else None
    )
    same_tree_counts = {}
    if delta["after_tree"] == base_tree:
        # This single-path edit preserves file and eligible comparison-body
        # counts, so they also constrain
        # identical base-tree scans even if the measured head omitted a count.
        for key in ("files_scanned", "python_files", "comparison_bodies"):
            if key in original_scope:
                same_tree_counts[key] = intv(original_scope[key])
    inventories = {plan["tree"]: delta["before_inventory"],
                   delta["after_tree"]: delta["after_inventory"]}
    policies = []
    phases = [(original, False)] if recheck is None else [(original, False), (recheck, True)]
    for evidence, measured in phases:
        head_tree = delta["after_tree"] if measured else plan["tree"]
        for kind in ("advisory", "architecture", "owner_drift", "reachability"):
            if kind not in evidence:
                continue
            receipt = need(evidence[kind], "")
            scanner = kind in ("advisory", "architecture")
            if scanner:
                metadata = optional_object(receipt, "scanner")
                if kind == "advisory":
                    explicit_matches(optional_object(metadata, "limits"), NATIVE_ADVISORY_LIMITS)
                summary = optional_object(receipt, "summary")
                for count in summary.values():
                    intv(count)
                if kind == "architecture":
                    # Native code-differential owner-drift clearance is
                    # inconsistent with new/worsened or uncertain comparisons.
                    explicit_matches(summary, dict.fromkeys((
                        "new", "worsened", "coverage_lost", "rename_ambiguous",
                        "policy_introduced", "policy_retired",
                    ), 0))
            elif kind == "reachability":
                if "status" in receipt and receipt["status"] not in ("complete", "unknown"):
                    raise ValueError("native reachability status")
                explicit_matches(receipt, {"disposition": "report-only"})
            elif kind == "owner_drift" and "policy" in receipt:
                policies.append(native_policy(optional_object(receipt, "policy")))
            snapshots = optional_object(receipt, "snapshots")
            for side in ("base", "head"):
                snapshot = optional_object(snapshots, side)
                if side == "base":
                    expected = dict(commit=plan["merge_base"], tree=plan["merge_base_tree"])
                else:
                    commit = (
                        ("tree:" + head_tree if scanner else None) if measured else plan["head"]
                    )
                    expected = dict(commit=commit, tree=head_tree)
                    if not scanner:
                        expected["inventory_digest"] = delta[
                            "after_inventory" if measured else "before_inventory"]
                explicit_matches(snapshot, expected)
                if not scanner and "inventory_digest" in snapshot:
                    inventory = pin(snapshot["inventory_digest"])
                    # Use the already bound expected tree even when the
                    # optional snapshot.tree itself was omitted.
                    if inventories.setdefault(expected["tree"], inventory) != inventory:
                        raise ValueError("contradictory whole-tree inventory")
                if scanner:
                    scope = optional_object(snapshot, "scope")
                    if kind == "advisory":
                        required_bytes = None
                        if side == "head":
                            required_bytes = after_minimum if measured else original_minimum
                        elif delta["after_tree"] == base_tree:
                            # Same exact tree: selected measured source is also present at base.
                            required_bytes = after_minimum
                        selected_path = plan["patch"]["path"]
                        native_advisory_scope(
                            scope, selected_path, required_bytes,
                            single_file=plan["paths"] == [selected_path],
                        )
                        same_as_measured = (
                            (measured and side == "head")
                            or (side == "base" and delta["after_tree"] == base_tree)
                        )
                        if (same_as_measured and original_bytes is not None
                                and "source_bytes" in scope):
                            replacement_bytes = (
                                intv(scope["source_bytes"]) - original_bytes + removed
                            )
                            if not native_replacement_possible(removed, replacement_bytes):
                                raise ValueError("impossible native replacement byte total")
                            if intv(scope["source_bytes"]) < (
                                start + replacement_bytes + other_bytes
                            ):
                                raise ValueError("missing remaining native candidate source bytes")
                        if side == "base" or (measured and delta["after_tree"] == base_tree):
                            for key in ("files_scanned", "python_files", "source_bytes",
                                        "comparison_bodies"):
                                if key in scope:
                                    count = intv(scope[key])
                                    if same_tree_counts.setdefault(key, count) != count:
                                        raise ValueError("contradictory same-tree advisory count")
                    else:
                        native_arch_scope(scope)
                    if "policy" in snapshot:
                        policies.append(native_policy(optional_object(snapshot, "policy")))
    for index, policy in enumerate(policies):
        for other in policies[:index]:
            overlapping_equal(policy, other)
    if recheck is None:
        return
    for kind in ("advisory", "architecture"):
        before = optional_object(original, kind)
        after = optional_object(recheck, kind)
        if "digest" in before and "digest" in after and before["digest"] == after["digest"]:
            raise ValueError("unchanged full native report digest")
        before_snapshots = optional_object(before, "snapshots")
        after_snapshots = optional_object(after, "snapshots")
        before_head = optional_object(before_snapshots, "head")
        after_head = optional_object(after_snapshots, "head")
        if kind == "architecture":
            for key in ("scanner", "summary"):
                overlapping_equal(optional_object(before, key), optional_object(after, key))
            overlapping_equal(optional_object(before_snapshots, "base"),
                              optional_object(after_snapshots, "base"))
            for key in ("scope", "policy"):
                overlapping_equal(
                    optional_object(before_head, key), optional_object(after_head, key),
                )
        else:
            before_scope = optional_object(before_head, "scope")
            after_scope = optional_object(after_head, "scope")
            for key in ("files_scanned", "python_files", "comparison_bodies"):
                if key in before_scope and key in after_scope:
                    explicit_matches(after_scope, {key: before_scope[key]})
    before_reach = optional_object(original, "reachability")
    after_reach = optional_object(recheck, "reachability")
    if "status" in before_reach and "status" in after_reach:
        explicit_matches(after_reach, {"status": before_reach["status"]})


def consistent_recheck(recheck, before_advisory):
    if not isinstance(recheck, dict) or recheck.get("selected_absent") is not True:
        return False
    # Retain the explicit minimized fixture shape, but never treat explicit
    # contradictory native receipt fields as if they were absent.
    if "architecture" in recheck:
        scanner_receipt(recheck["architecture"], "factory-arch-scan/1")
    if "advisory" in recheck:
        after = scanner_receipt(recheck["advisory"], "factory-advisory-scan/1")
        if "patch_count" in after:
            remaining = intv(after["patch_count"])
            if "patch_count" in before_advisory and remaining != before_advisory["patch_count"] - 1:
                return False
    return "owner_drift" not in recheck or consistent_owner_drift(recheck["owner_drift"])


def literal(x):
    if (
        not isinstance(x, str)
        or not x
        or len(x) > 256
        or x.startswith("/")
        or "\\" in x
        or any(p in (".", "..", "") for p in x.rstrip("/").split("/"))
        or any(ord(c) < 32 for c in x)
    ):
        raise ValueError("literal path")
    return x


def envelope(x):
    if x is None:
        return None, None
    exact(x, "raw sha256")
    p = pin(x["sha256"])
    raw = x["raw"]
    if not isinstance(raw, str):
        raise ValueError("raw type")
    b = raw.encode("utf-8", "strict")
    if len(b) > MAX_RECEIPT:
        raise ValueError("raw bound")
    if sha(b) != p:
        return None, p
    return strict(b), p


def validate(packet, now):
    exact(
        packet,
        "schema fixture_only context finding detector_report plan_receipt "
        "verified_receipt review_receipt witnesses",
    )
    if packet["schema"] != "postmitigation-packet/1" or packet["fixture_only"] is not True:
        raise ValueError("schema")
    c = exact(
        packet["context"],
        "repo base merge_base head tree ref store_binding scope_paths policy_revision "
        "owner_policy_sha256 architecture_policy_sha256 rule_id detector_schema "
        "report_digest coverage_status source_observed_at valid_until current_pr_head "
        "current_pr_tree",
    )
    for k in ("repo", "ref", "policy_revision", "rule_id"):
        ident(c[k])
    for k in ("base", "merge_base", "head", "tree"):
        oid(c[k])
    if len({len(c[k]) for k in ("base", "merge_base", "head", "tree")}) != 1:
        raise ValueError("object size")
    for k in (
        "store_binding",
        "owner_policy_sha256",
        "architecture_policy_sha256",
        "report_digest",
    ):
        pin(c[k])
    if (
        not isinstance(c["scope_paths"], list)
        or not 1 <= len(c["scope_paths"]) <= 32
        or sorted(set(c["scope_paths"])) != sorted(c["scope_paths"])
    ):
        raise ValueError("scope")
    for p in c["scope_paths"]:
        literal(p)
    if (
        not c["ref"].startswith(("refs/heads/", "refs/remotes/", "refs/pull/"))
        or c["detector_schema"] not in SCHEMAS
        or c["coverage_status"] not in COVERAGE
    ):
        raise ValueError("context enum")
    intv(c["source_observed_at"])
    intv(c["valid_until"])
    intv(now)
    for k in ("current_pr_head", "current_pr_tree"):
        if c[k] is not None and len(oid(c[k])) != len(c["head"]):
            raise ValueError("pr oid")
    if (c["current_pr_head"] is None) != (c["current_pr_tree"] is None):
        raise ValueError("pr pair")
    f = exact(
        packet["finding"],
        "rule_id detector_schema report_digest commit tree blob path span "
        "classification disposition candidate_digest",
    )
    ident(f["rule_id"])
    literal(f["path"])
    pin(f["report_digest"])
    for k in ("commit", "tree", "blob"):
        oid(f[k])
    span = exact(f["span"], "start_byte end_byte")
    intv(span["start_byte"])
    intv(span["end_byte"])
    if (
        span["end_byte"] <= span["start_byte"]
        or f["classification"]
        not in ("new", "worsened", "inherited", "coverage-lost", "ambiguous", "observed", "unknown")
        or f["disposition"] not in ("observed", "unknown", "ambiguous")
        or f["detector_schema"] not in SCHEMAS
    ):
        raise ValueError("finding enum")
    if f["candidate_digest"] is not None:
        pin(f["candidate_digest"])
    w = exact(
        packet["witnesses"],
        "detector_sha256 plan_sha256 plan_evidence verified_sha256 "
        "verification_evidence review_sha256 review_authority",
    )
    for k in ("detector_sha256", "plan_sha256", "verified_sha256", "review_sha256"):
        if w[k] is not None:
            pin(w[k])
    for k, keys in [
        (
            "plan_evidence",
            "plan_digest owner scope_paths owner_policy_sha256 "
            "architecture_policy_sha256 authorized_fixture",
        ),
        (
            "verification_evidence",
            "evidence_pin recipe_sha256 tests_sha256 test_owner plan_digest "
            "after_tree independent_fixture",
        ),
        (
            "review_authority",
            "repository pr_number head_sha tree_sha review_actor review_id "
            "source_sha256 eligible_fixture",
        ),
    ]:
        if w[k] is not None:
            exact(w[k], keys)
    return c, f, w


def output(
    c, f, stage, reason, fresh="current", plan_ref=None, verification_ref=None, review_ref=None
):
    r = dict(
        schema="postmitigation-report/1",
        fixture_only=True,
        context_ref=digest(c),
        finding_ref=digest(f),
        stage=stage,
        reason_codes=[reason],
        coverage=c["coverage_status"],
        source_freshness=fresh,
        plan_ref=plan_ref,
        verification_ref=verification_ref,
        review_ref=review_ref,
        accepted_scope="source-only" if stage == "accepted-source" else "none",
        production_acceptance="not-evaluated",
        authority="none",
        effects=0,
        worker_activity="unconfirmed",
    )
    r["report_digest"] = digest(r)
    return r


def selected(c, f, rep, rep_pin, w):
    if (
        rep is None
        or rep_pin != c["report_digest"]
        or rep_pin != f["report_digest"]
        or rep_pin != w["detector_sha256"]
    ):
        return False
    try:
        exact(
            rep,
            "schema repo base head tree policy_sha256 coverage_status findings "
            "hard_finding advisory_recommendation",
        )
        if (
            type(rep["hard_finding"]) is not bool
            or rep["advisory_recommendation"] is not None
            and not isinstance(rep["advisory_recommendation"], str)
        ):
            return False
        if (
            rep["schema"] != c["detector_schema"]
            or rep["repo"] != c["repo"]
            or rep["base"] != c["base"]
            or rep["head"] != c["head"]
            or rep["tree"] != c["tree"]
            or rep["policy_sha256"] != c["architecture_policy_sha256"]
            or rep["coverage_status"] != c["coverage_status"]
        ):
            return False
        if (
            f["rule_id"] != c["rule_id"]
            or f["detector_schema"] != c["detector_schema"]
            or f["commit"] != c["head"]
            or f["tree"] != c["tree"]
        ):
            return False
        if not any(
            f["path"] == p
            or p.endswith("/")
            and f["path"].startswith(p)
            or f["path"].startswith(p + "/")
            for p in c["scope_paths"]
        ):
            return False
        if not isinstance(rep["findings"], list) or len(rep["findings"]) > 4096:
            return False
        return (
            sum(
                canonical(row) == canonical({k: v for k, v in f.items() if k != "report_digest"})
                for row in rep["findings"]
            )
            == 1
        )
    except (ValueError, TypeError, KeyError):
        return False


def plan_check(c, f, p, w):
    try:
        exact(p, "schema status plan plan_digest evidence")
        if p["schema"] != "factory-refactor-candidate/1" or p["status"] != "plan":
            return False
        plan = exact(
            p["plan"],
            "schema repo binding ref base merge_base merge_base_tree head tree paths "
            "owner_policy_sha256 owner_policy_revision owner_policy_digest owner "
            "toolchain patch delta evidence_digest",
        )
        if (
            plan["schema"] != "factory-refactor-plan/1"
            or p["plan_digest"] != digest(plan)
            or plan["evidence_digest"] != digest(p["evidence"])
        ):
            return False
        mapping = {
            "repo": "repo",
            "binding": "store_binding",
            "ref": "ref",
            "base": "base",
            "merge_base": "merge_base",
            "head": "head",
            "tree": "tree",
            "paths": "scope_paths",
            "owner_policy_sha256": "owner_policy_sha256",
            "owner_policy_revision": "policy_revision",
        }
        if any(plan[k] != c[v] for k, v in mapping.items()):
            return False
        if not consistent_git_pairs(
            (plan["merge_base"], plan["merge_base_tree"]), (plan["head"], plan["tree"])
        ):
            return False
        pin(plan["owner_policy_digest"])
        ident(plan["owner"])
        if plan["owner"].casefold() == "unknown":
            return False
        subject = {
            k: plan[k]
            for k in (
                "repo",
                "binding",
                "ref",
                "base",
                "merge_base",
                "merge_base_tree",
                "head",
                "tree",
                "paths",
                "owner_policy_sha256",
                "owner_policy_revision",
                "owner_policy_digest",
            )
        }
        e = need(p["evidence"], "subject owner_drift reachability architecture advisory")
        if e["subject"] != subject:
            return False
        if not consistent_owner_drift(e["owner_drift"]):
            return False
        scanner_receipt(e["architecture"], "factory-arch-scan/1", required=True)
        advisory = scanner_receipt(e["advisory"], "factory-advisory-scan/1", required=True)
        if "patch_count" in advisory and intv(advisory["patch_count"]) == 0:
            return False
        patch = need(
            plan["patch"],
            "kind digest path span source_sha256 result_sha256 span_sha256 "
            "diff_sha256 replacement_sha256",
        )
        if (
            patch["kind"] != "simplify-boolean-return"
            or patch["digest"] != f["candidate_digest"]
            or patch["path"] != f["path"]
            or not patch["path"].endswith(".py")
            or patch.get("blob", patch.get("object_id")) != f["blob"]
        ):
            return False
        explicit_matches(patch, {key: plan[key] for key in ("base", "merge_base", "head", "tree")})
        explicit_matches(patch, {"blob": f["blob"], "object_id": f["blob"]})
        for k in (
            "source_sha256",
            "result_sha256",
            "span_sha256",
            "diff_sha256",
            "replacement_sha256",
        ):
            pin(patch[k])
        if patch["source_sha256"] == patch["result_sha256"]:
            return False
        span = need(patch["span"], "start_byte end_byte line end_line")
        # The sole supported native rule consumes four branch lines and emits
        # one replacement line (advisory_python._suggest, refactor_plan).
        if (
            any(intv(span[k]) != f["span"][k] for k in ("start_byte", "end_byte"))
            or intv(span["line"]) == 0
            or intv(span["end_line"]) != intv(span["line"]) + 3
        ):
            return False
        d = exact(
            plan["delta"],
            "path changed_lines mode before_blob after_blob after_tree "
            "before_inventory after_inventory",
        )
        if (
            d["path"] != f["path"]
            or d["before_blob"] != f["blob"]
            or d["before_blob"] == d["after_blob"]
            or d["after_tree"] == plan["tree"]
            or intv(d["changed_lines"]) != 5
            or d["before_inventory"] == d["after_inventory"]
        ):
            return False
        for k in ("before_blob", "after_blob", "after_tree"):
            oid(d[k])
        for k in ("before_inventory", "after_inventory"):
            pin(d[k])
        native_receipts(plan, e)
        pw = w["plan_evidence"]
        return pw["authorized_fixture"] is True and pw == dict(
            plan_digest=p["plan_digest"],
            owner=plan["owner"],
            scope_paths=c["scope_paths"],
            owner_policy_sha256=c["owner_policy_sha256"],
            architecture_policy_sha256=c["architecture_policy_sha256"],
            authorized_fixture=True,
        )
    except (ValueError, TypeError, KeyError):
        return False


def observation(row, expected):
    o = exact(row["observations"], "schema status challenge source_sha256 truthy falsy exception")
    if (
        o["schema"] != "factory-refactor-behavior/1"
        or o["status"] != "passed"
        or o["source_sha256"] != expected
        or not isinstance(o["challenge"], str)
        or not re.fullmatch("[a-f0-9]{64}", o["challenge"])
    ):
        return None
    for k, b in [("truthy", True), ("falsy", False)]:
        q = exact(o[k], "calls truth_conversions result")
        if (
            type(q["calls"]) is not int
            or type(q["truth_conversions"]) is not int
            or q["calls"] != 1
            or q["truth_conversions"] != 1
            or q["result"] is not b
        ):
            return None
    q = exact(o["exception"], "calls propagated")
    if type(q["calls"]) is not int or q["calls"] != 1 or q["propagated"] is not True:
        return None
    return o["challenge"]


def verification_check(p, v, w):
    try:
        exact(v, "schema status plan plan_digest evidence verification patch")
        if (
            v["schema"] != "factory-refactor-candidate/1"
            or v["status"] != "verified-patch"
            or v["plan_digest"] != digest(v["plan"])
            or v["plan"]["evidence_digest"] != digest(v["evidence"])
            or any(canonical(v[k]) != canonical(p[k]) for k in ("plan", "plan_digest", "evidence"))
        ):
            return False
        plan = p["plan"]
        patch = plan["patch"]
        d = plan["delta"]
        if not isinstance(v["patch"], str) or sha(v["patch"].encode()) != patch["diff_sha256"]:
            return False
        ver = exact(v["verification"], "evidence evidence_pin")
        e = exact(
            ver["evidence"],
            "schema candidate recipe_sha256 tests_sha256 test_owner initial_head "
            "pre_edit_head final_head checks isolation delta recheck",
        )
        if (
            e["schema"] != "factory-refactor-evidence/1"
            or e["candidate"] != p["plan_digest"]
            or ver["evidence_pin"] != digest(e)
            or canonical(e["delta"]) != canonical(d)
            or not ident(e["test_owner"])
            or e["test_owner"].casefold() in (plan["owner"].casefold(), "unknown")
        ):
            return False
        pin(e["recipe_sha256"])
        pin(e["tests_sha256"])
        head = {k: plan[k] for k in ("repo", "ref", "binding", "head")}
        if any(
            e[k] != head for k in ("initial_head", "pre_edit_head", "final_head")
        ) or not consistent_recheck(e["recheck"], p["evidence"]["advisory"]):
            return False
        native_receipts(plan, p["evidence"], e["recheck"])
        iso = need(e["isolation"], "backend read_denied write_denied network_denied limits")
        if (
            iso["backend"] != "macos-seatbelt"
            or any(iso[k] is not True for k in ("read_denied", "write_denied", "network_denied"))
            or not isinstance(iso["limits"], dict)
        ):
            return False
        challenges = []
        checks = exact(e["checks"], "baseline patched")
        for stage, expected in [
            ("baseline", patch["source_sha256"]),
            ("patched", patch["result_sha256"]),
        ]:
            rows = exact(checks[stage], "build behavior")
            for name, extra in [("build", "bytecode_sha256"), ("behavior", "observations")]:
                row = exact(
                    rows[name],
                    "status source_sha256 vector_digest termination returncode "
                    "stdout_sha256 stderr_sha256 " + extra,
                )
                if (
                    row["status"] != "passed"
                    or row["source_sha256"] != expected
                    or row["termination"] != "completed"
                    or type(row["returncode"]) is not int
                    or row["returncode"] != 0
                ):
                    return False
                for k in ("vector_digest", "stdout_sha256", "stderr_sha256"):
                    pin(row[k])
                if (
                    row["vector_digest"] != digest(CHECK_VECTORS[name])
                    or row["stderr_sha256"] != sha(b"")
                    or (row["stdout_sha256"] == sha(b"")) != (name == "build")
                ):
                    return False
                if name == "build":
                    pin(row["bytecode_sha256"])
                else:
                    ch = observation(row, expected)
                    if ch is None:
                        return False
                    challenges.append(ch)
        if (len(set(challenges)) != 2
                or checks["baseline"]["behavior"]["stdout_sha256"]
                == checks["patched"]["behavior"]["stdout_sha256"]):
            return False
        return w["verification_evidence"]["independent_fixture"] is True and w[
            "verification_evidence"
        ] == dict(
            evidence_pin=ver["evidence_pin"],
            recipe_sha256=e["recipe_sha256"],
            tests_sha256=e["tests_sha256"],
            test_owner=e["test_owner"],
            plan_digest=p["plan_digest"],
            after_tree=d["after_tree"],
            independent_fixture=True,
        )
    except (ValueError, TypeError, KeyError):
        return False


def review_check(c, p, review, rawpin, w, now):
    try:
        r = exact(
            review,
            "schema repository pr_number head_sha tree_sha base_sha reviewed_head_sha "
            "review_state review_actor review_id submitted_at source_readback_at "
            "checks_summary merge_state merged_commit merged_tree",
        )
        if r["schema"] != "postmitigation-review-witness/1":
            return "review-unverified"
        for k in ("head_sha", "tree_sha", "base_sha", "reviewed_head_sha"):
            oid(r[k])
        if intv(r["pr_number"]) == 0:
            return "review-unverified"
        ident(r["review_actor"])
        review_id(r["review_id"])
        authority = w["review_authority"]
        if intv(authority["pr_number"]) == 0:
            return "review-unverified"
        review_id(authority["review_id"])
        if type(authority["review_id"]) is not type(r["review_id"]):
            return "review-unverified"
        intv(r["submitted_at"])
        intv(r["source_readback_at"])
        if (
            r["review_state"] not in ("APPROVED", "CHANGES_REQUESTED", "REVIEW_REQUIRED", "UNKNOWN")
            or r["checks_summary"] not in ("passed", "failed", "unknown")
            or r["merge_state"] not in ("MERGED", "OPEN", "UNKNOWN")
        ):
            return "review-unverified"
        if (
            r["repository"] != c["repo"]
            or r["head_sha"] != c["current_pr_head"]
            or r["head_sha"] == p["plan"]["head"]
            or r["tree_sha"] != c["current_pr_tree"]
            or r["tree_sha"] != p["plan"]["delta"]["after_tree"]
            or r["base_sha"] != p["plan"]["head"]
            or r["reviewed_head_sha"] != r["head_sha"]
            or not r["submitted_at"] <= r["source_readback_at"] <= now
            or r["source_readback_at"] >= c["valid_until"]
        ):
            return "review-stale"
        if authority["eligible_fixture"] is not True or authority != dict(
            repository=r["repository"],
            pr_number=r["pr_number"],
            head_sha=r["head_sha"],
            tree_sha=r["tree_sha"],
            review_actor=r["review_actor"],
            review_id=r["review_id"],
            source_sha256=rawpin,
            eligible_fixture=True,
        ):
            return "review-unverified"
        plan = p["plan"]
        pairs = [
            (plan["head"], plan["tree"]),
            (plan["merge_base"], plan["merge_base_tree"]),
            (r["head_sha"], r["tree_sha"]),
        ]
        if r["merge_state"] == "MERGED":
            pairs.append((r["merged_commit"], r["merged_tree"]))
        if not consistent_git_pairs(*pairs):
            return "review-stale"
        if (
            r["review_state"] != "APPROVED"
            or r["checks_summary"] != "passed"
            or r["merge_state"] != "MERGED"
        ):
            return "review-outstanding"
        if (
            r["merged_tree"] != r["tree_sha"]
            or not oid(r["merged_commit"])
            or r["merged_commit"] == p["plan"]["head"]
        ):
            return "review-stale"
        return "source-accepted"
    except (ValueError, TypeError, KeyError):
        return "review-unverified"


def project(packet, now):
    c, f, w = validate(packet, now)
    dr, dp = envelope(packet["detector_report"])
    p, pp = envelope(packet["plan_receipt"])
    v, vp = envelope(packet["verified_receipt"])
    r, rp = envelope(packet["review_receipt"])
    refs = dict(plan_ref=pp, verification_ref=vp, review_ref=rp)

    def out(stage, reason, fresh="current"):
        return output(c, f, stage, reason, fresh, **refs)

    if c["source_observed_at"] > now or c["source_observed_at"] >= c["valid_until"]:
        return out("unknown", "source-unverified", "unknown")
    if now >= c["valid_until"]:
        return out("held", "source-stale", "stale")
    if not selected(c, f, dr, dp, w):
        return out("held", "finding-unbound")
    if (
        c["coverage_status"] in ("partial", "unknown")
        or f["classification"] in ("coverage-lost", "ambiguous", "unknown")
        or f["disposition"] != "observed"
    ):
        return out("unknown", "coverage-incomplete")
    if (
        c["detector_schema"] != "factory-advisory-scan/1"
        or c["rule_id"] != "simplify-boolean-return"
        or f["candidate_digest"] is None
        or c["coverage_status"] != "complete"
    ):
        return out("report-only", "rule-report-only")
    if packet["plan_receipt"] is None:
        return out("finding-observed", "plan-missing")
    if p is None or pp != w["plan_sha256"] or w["plan_evidence"] is None:
        return out("held", "plan-unverified")
    if not plan_check(c, f, p, w):
        return out("held", "plan-mismatch")
    if packet["verified_receipt"] is None:
        return out("proposed", "verification-missing")
    if v is None or vp != w["verified_sha256"] or w["verification_evidence"] is None:
        return out("held", "verification-unverified")
    if not verification_check(p, v, w):
        return out("held", "verification-mismatch")
    if c["current_pr_head"] is None:
        if packet["review_receipt"] is not None:
            return out("held", "review-stale")
        return out("tested", "review-missing")
    if c["current_pr_tree"] != p["plan"]["delta"]["after_tree"]:
        return out("held", "review-stale")
    if packet["review_receipt"] is None:
        return out("review-outstanding", "review-missing")
    if r is None or rp != w["review_sha256"] or w["review_authority"] is None:
        return out("held", "review-unverified")
    rs = review_check(c, p, r, rp, w, now)
    if rs == "source-accepted":
        return out("accepted-source", rs)
    return out("review-outstanding" if rs == "review-outstanding" else "held", rs)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--now", required=True, type=int)
    a = parser.parse_args()
    path = Path(a.fixture)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        s0 = os.fstat(fd)
        if not stat.S_ISREG(s0.st_mode) or s0.st_nlink != 1 or s0.st_size > MAX_PACKET:
            raise ValueError("input bound")
        raw = b""
        while len(raw) <= MAX_PACKET:
            chunk = os.read(fd, min(65536, MAX_PACKET + 1 - len(raw)))
            if not chunk:
                break
            raw += chunk
        s1 = os.fstat(fd)
        if (
            len(raw) > MAX_PACKET
            or len(raw) != s0.st_size
            or (s0.st_ino, s0.st_size, s0.st_mtime_ns) != (s1.st_ino, s1.st_size, s1.st_mtime_ns)
        ):
            raise ValueError("stale input")
    finally:
        os.close(fd)
    return project(strict(raw), a.now)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), sort_keys=True, separators=(",", ":")))
    except (ValueError, TypeError, KeyError, OSError, RecursionError, OverflowError, UnicodeError):
        sys.exit(2)
