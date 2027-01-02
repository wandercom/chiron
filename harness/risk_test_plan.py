"""Advisory planning over supplied pathway evidence, never an acceptance decision."""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from fractions import Fraction
from typing import Any

MAX_INPUT = 4 * 1024 * 1024


def _identifier(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}", value):
        raise ValueError("invalid identifier")
    return value


def _object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("invalid object")
    return value


def _ratio(value: Any) -> Fraction | None:
    if value is None:
        return None
    row = _object(value)
    if set(row) != {"numerator", "denominator", "basis_points"}:
        raise ValueError("invalid ratio")
    n, d, bp = (row[key] for key in ("numerator", "denominator", "basis_points"))
    if any(type(v) is not int for v in (n, d, bp)) or not 0 <= n <= d or d <= 0:
        raise ValueError("invalid ratio")
    amount = Fraction(n, d)
    if bp != round(amount * 10000):
        raise ValueError("invalid ratio")
    return amount


CaseKey = tuple[str, str]
CaseEvidence = tuple[bool | None, str, str, str | None, Fraction | None]


def _header(report: dict[str, Any]) -> tuple[bool, dict[str, Any], list[dict[str, Any]]]:
    if (
        report.get("basis") != "caller-supplied-advisory-pathway-inventory"
        or report.get("authority") != "none"
        or type(report.get("effects")) is not int
        or report["effects"] != 0
    ):
        raise ValueError("not an advisory pathway report")
    state = report.get("weight_status")
    if state not in ("known", "unknown"):
        raise ValueError("invalid weight status")
    known = state == "known"
    coverage = {
        name: report[name]
        for name in ("weighted_observed_coverage", "weighted_passed_coverage")
    }
    observed, passed = (_ratio(value) for value in coverage.values())
    if (observed is not None) != known or (passed is not None) != known:
        raise ValueError("inconsistent coverage")
    if observed is not None and passed is not None and passed > observed:
        raise ValueError("inconsistent coverage")
    _identifier(report["inventory_id"])
    _identifier(report["revision"])
    paths = report["pathways"]
    if not isinstance(paths, list) or not 1 <= len(paths) <= 64:
        raise ValueError("invalid pathways")
    rows = [_object(path) for path in paths]
    if report["window"] is None:
        if (
            known
            or report["worst_weighted_residual"] is not None
            or any(
                row[field] is not None
                for row in rows
                for field in (
                    "traffic_count", "traffic_share", "effective_weight", "normalized_weight",
                )
            )
        ):
            raise ValueError("unknown measurement window with numeric traffic evidence")
    else:
        window = _object(report["window"])
        if set(window) != {"start", "end"} or not all(
            isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", v)
            for v in window.values()
        ):
            raise ValueError("invalid window")
        if datetime.fromisoformat(window["start"]) >= datetime.fromisoformat(window["end"]):
            raise ValueError("invalid window order")
    return known, coverage, rows


def _bounded_optional(value: Any, maximum: int) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError("invalid weight metadata")
    return value


def _weights(paths: list[dict[str, Any]], known: bool) -> list[Fraction | None]:
    traffic = [_bounded_optional(row["traffic_count"], 10**12) for row in paths]
    floors = [_bounded_optional(row["floor_basis_points"], 10000) for row in paths]
    total = sum(value for value in traffic if value is not None)
    complete = (
        all(value is not None for value in traffic + floors) and total > 0
    )
    if complete != known:
        raise ValueError("inconsistent weight status")
    declared = [_ratio(row["normalized_weight"]) for row in paths]
    if not known:
        if any(value is not None for value in declared):
            raise ValueError("inconsistent unknown weight")
        return declared
    # Reconcile the exact supplied Pholus weighting contract, not a new policy.
    effective = [
        max(Fraction(count, total), Fraction(floor, 10000))
        for count, floor in zip(traffic, floors, strict=True)
        if count is not None and floor is not None
    ]
    weight_total = sum(effective, Fraction(0))
    if len(effective) != len(paths) or declared != [w / weight_total for w in effective]:
        raise ValueError("inconsistent normalized weights")
    return declared


def _pathway_cases(
    row: dict[str, Any], weight: Fraction | None,
) -> tuple[dict[CaseKey, CaseEvidence], list[dict[str, Any]], Fraction, Fraction]:
    expected: dict[CaseKey, CaseEvidence] = {}
    gaps: list[dict[str, Any]] = []
    path_id = _identifier(row["id"])
    critical = row["critical"]
    if critical is not None and type(critical) is not bool:
        raise ValueError("invalid pathway")
    cases = row["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= 32:
        raise ValueError("invalid cases")
    seen_cases = set()
    counts: dict[str, dict[str, int]] = {}
    for item in cases:
        case = _object(item)
        case_id = _identifier(case["id"])
        category = _identifier(case["category"])
        outcome = case["outcome"]
        evidence = case["evidence_ref"]
        if case_id in seen_cases or outcome not in ("pass", "fail", "unknown"):
            raise ValueError("invalid case")
        seen_cases.add(case_id)
        if evidence is not None:
            _identifier(evidence)
        elif outcome != "unknown":
            raise ValueError("missing evidence reference")
        counter = counts.setdefault(category, {"pass": 0, "fail": 0, "unknown": 0})
        counter[outcome] += 1
        if outcome != "pass":
            expected[(path_id, case_id)] = (
                critical, category, outcome, evidence,
                weight / len(cases) if weight is not None else None,
            )
    passed_count = sum(counter["pass"] for counter in counts.values())
    failed_count = sum(counter["fail"] for counter in counts.values())
    unknown_count = sum(counter["unknown"] for counter in counts.values())
    observed_count = passed_count + failed_count
    expected_counts = {
        "passed_case_count": passed_count,
        "failed_case_count": failed_count,
        "unknown_case_count": unknown_count,
        "observed_case_count": observed_count,
    }
    if any(
        type(row[name]) is not int or row[name] != count
        for name, count in expected_counts.items()
    ):
        raise ValueError("inconsistent pathway count")
    if (
        _ratio(row["observed_coverage"]) != Fraction(observed_count, len(cases))
        or _ratio(row["passed_coverage"]) != Fraction(passed_count, len(cases))
    ):
        raise ValueError("inconsistent pathway coverage")
    for category, counter in sorted(counts.items()):
        if counter["fail"] or counter["unknown"]:
            gaps.append({
                "pathway_id": path_id, "category": category, "critical": critical,
                "declared_case_count": sum(counter.values()),
                "failed_case_count": counter["fail"],
                "unknown_case_count": counter["unknown"],
            })
    return expected, gaps, Fraction(observed_count, len(cases)), Fraction(passed_count, len(cases))


_UNCLASSIFIED_FIELDS = {
    "criticality_status", "unclassified_pathways", "unclassified_pathway_count",
    "unclassified_cases", "unclassified_case_count", "unclassified_unmet",
    "unclassified_unmet_count",
}


def _unclassified_context(
    report: dict[str, Any], paths: list[dict[str, Any]],
) -> dict[str, Any]:
    """Reconcile the explicit nullable classification with the supplied cases."""
    unclassified = [path for path in paths if path["critical"] is None]
    if not unclassified:
        if _UNCLASSIFIED_FIELDS & report.keys():
            raise ValueError("unexpected unclassified criticality projection")
        return {}
    if not _UNCLASSIFIED_FIELDS <= report.keys():
        raise ValueError("missing unclassified criticality projection")
    path_ids = sorted(path["id"] for path in unclassified)
    cases = sorted(
        [
            {
                "pathway_id": path["id"], "id": case["id"],
                "category": case["category"], "critical": None,
                "outcome": case["outcome"], "evidence_ref": case["evidence_ref"],
            }
            for path in unclassified for case in path["cases"]
        ],
        key=lambda row: (row["pathway_id"], row["id"]),
    )
    unmet = [case for case in cases if case["outcome"] != "pass"]
    expected = {
        "criticality_status": "unclassified-present",
        "unclassified_pathways": path_ids,
        "unclassified_pathway_count": len(path_ids),
        "unclassified_cases": cases,
        "unclassified_case_count": len(cases),
        "unclassified_unmet": unmet,
        "unclassified_unmet_count": len(unmet),
    }
    for key, value in expected.items():
        actual = report[key]
        if (type(value) is int and type(actual) is not int) or actual != value:
            raise ValueError("inconsistent unclassified criticality projection")
    return expected


def _rank_unmet(unmet: Any, expected: dict[CaseKey, CaseEvidence]) -> list[dict[str, Any]]:
    if not isinstance(unmet, list) or len(unmet) != len(expected):
        raise ValueError("incomplete unmet inventory")
    ranked = []
    seen_unmet = set()
    for entry in unmet:
        row = _object(entry)
        key = (_identifier(row["pathway_id"]), _identifier(row["id"]))
        share = _ratio(row["weighted_case_share"])
        critical, category, outcome, evidence, expected_share = expected[key]
        if (
            key in seen_unmet or row["critical"] is not critical
            or row["category"] != category or row["outcome"] != outcome
            or row["evidence_ref"] != evidence or share != expected_share
        ):
            raise ValueError("inconsistent unmet case")
        seen_unmet.add(key)
        priority = 0 if critical and outcome == "unknown" else 1 if critical else 2
        ranked.append((priority, -(share or Fraction(0)), *key, {
            "pathway_id": key[0], "id": key[1], "critical": critical,
            "category": category, "outcome": outcome, "evidence_ref": evidence,
            "weighted_case_share": row["weighted_case_share"],
            "measured_duration_seconds": None,
        }))
    ranked.sort(key=lambda item: item[:4])
    return [entry[-1] for entry in ranked]


def _suite_context(value: Any) -> dict[str, Any]:
    """Validate opaque supplied context without adding any case credit."""
    context = _object(value)
    if (
        set(context) != {"basis", "subject_tree", "receipts", "verified", "case_credit"}
        or context["basis"] != "caller-supplied-suite-context"
        or context["verified"] is not False
        or type(context["case_credit"]) is not int
        or context["case_credit"] != 0
    ):
        raise ValueError("invalid suite context")

    def tree(value: Any) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
            raise ValueError("invalid supplied tree")
        return value

    subject = tree(context["subject_tree"])
    receipts = context["receipts"]
    if not isinstance(receipts, list) or not 1 <= len(receipts) <= 32:
        raise ValueError("invalid suite receipts")
    seen = set()
    for item in receipts:
        row = _object(item)
        if set(row) != {
            "id", "suite_id", "tree", "tree_match", "window", "result", "source", "evidence_ref",
        }:
            raise ValueError("invalid suite receipt")
        receipt_id = _identifier(row["id"])
        _identifier(row["suite_id"])
        _identifier(row["source"])
        if receipt_id in seen or row["tree_match"] is not (tree(row["tree"]) == subject):
            raise ValueError("inconsistent suite identity")
        seen.add(receipt_id)
        if row["result"] not in ("pass", "fail", "unknown"):
            raise ValueError("invalid suite result")
        if row["evidence_ref"] is not None:
            _identifier(row["evidence_ref"])
        elif row["result"] != "unknown":
            raise ValueError("missing suite evidence")
        window = _object(row["window"])
        if set(window) != {"start", "end"} or not all(
            isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", v)
            for v in window.values()
        ):
            raise ValueError("invalid suite window")
        if datetime.fromisoformat(window["start"]) > datetime.fromisoformat(window["end"]):
            raise ValueError("invalid suite window order")
    return context


def plan(raw: Any) -> dict[str, Any]:
    """Preserve named gaps and prioritize by supplied evidence, not estimated runtime."""
    report = _object(raw)
    known, coverage, paths = _header(report)
    weights = _weights(paths, known)
    expected: dict[CaseKey, CaseEvidence] = {}
    gaps: list[dict[str, Any]] = []
    seen_paths = set()
    observed_total = passed_total = Fraction(0)
    for row, weight in zip(paths, weights, strict=True):
        path_id = _identifier(row["id"])
        if path_id in seen_paths:
            raise ValueError("duplicate pathway")
        seen_paths.add(path_id)
        cases, case_gaps, observed, passed = _pathway_cases(row, weight)
        expected.update(cases)
        gaps.extend(case_gaps)
        if weight is not None:
            observed_total += weight * observed
            passed_total += weight * passed
    if known and (
        observed_total != _ratio(coverage["weighted_observed_coverage"])
        or passed_total != _ratio(coverage["weighted_passed_coverage"])
    ):
        raise ValueError("inconsistent aggregate coverage")
    unclassified_context = _unclassified_context(report, paths)
    ranked = _rank_unmet(
        report["prioritized_unmet"],
        {key: value for key, value in expected.items() if value[0] is not None},
    )
    _rank_unmet(
        report["critical_unmet"],
        {key: value for key, value in expected.items() if value[0] is True},
    )
    result = {
        "schema": "factory-risk-test-plan/1",
        "inventory_id": report["inventory_id"],
        "revision": report["revision"],
        "window": report["window"],
        "weight_status": report["weight_status"],
        "coverage": coverage,
        "prioritized_cases": ranked,
        "category_gaps": sorted(gaps, key=lambda row: (row["pathway_id"], row["category"])),
        "basis": "supplied-advisory-pathway-evidence-only",
        "authority": "none",
        "effects": 0,
    }
    if "suite_context" in report:
        result["suite_context"] = _suite_context(report["suite_context"])
    result.update(unclassified_context)
    return result


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("nonfinite JSON constant")


def main() -> int:
    try:
        content = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(content) > MAX_INPUT:
            raise ValueError("input too large")
        result = plan(json.loads(
            content.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject_constant,
        ))
    except (ValueError, TypeError, KeyError, RecursionError):
        print("invalid advisory pathway report", file=sys.stderr)
        return 65
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
