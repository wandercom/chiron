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


def plan(raw: Any) -> dict[str, Any]:
    """Preserve named gaps and prioritize by supplied evidence, not estimated runtime."""
    report = _object(raw)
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
    inventory = _identifier(report["inventory_id"])
    revision = _identifier(report["revision"])
    window = _object(report["window"])
    if set(window) != {"start", "end"} or not all(
        isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", v)
        for v in window.values()
    ):
        raise ValueError("invalid window")
    if datetime.fromisoformat(window["start"]) >= datetime.fromisoformat(window["end"]):
        raise ValueError("invalid window order")
    paths = report["pathways"]
    if not isinstance(paths, list) or not 1 <= len(paths) <= 64:
        raise ValueError("invalid pathways")
    expected = {}
    gaps = []
    seen_paths = set()
    for path in paths:
        row = _object(path)
        path_id = _identifier(row["id"])
        critical = row["critical"]
        if path_id in seen_paths or type(critical) is not bool:
            raise ValueError("invalid pathway")
        seen_paths.add(path_id)
        cases = row["cases"]
        if not isinstance(cases, list) or not 1 <= len(cases) <= 32:
            raise ValueError("invalid cases")
        weight = _ratio(row["normalized_weight"])
        if (weight is not None) != known:
            raise ValueError("inconsistent weight")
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
        if any(type(row[name]) is not int or row[name] != count
               for name, count in expected_counts.items()):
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
    unmet = report["prioritized_unmet"]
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
    return {
        "schema": "factory-risk-test-plan/1",
        "inventory_id": inventory,
        "revision": revision,
        "window": window,
        "weight_status": state,
        "coverage": coverage,
        "prioritized_cases": [entry[-1] for entry in ranked],
        "category_gaps": sorted(gaps, key=lambda row: (row["pathway_id"], row["category"])),
        "basis": "supplied-advisory-pathway-evidence-only",
        "authority": "none",
        "effects": 0,
    }


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def main() -> int:
    try:
        content = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(content) > MAX_INPUT:
            raise ValueError("input too large")
        result = plan(json.loads(content.decode("utf-8"), object_pairs_hook=_unique))
    except (ValueError, TypeError, KeyError, RecursionError):
        print("invalid advisory pathway report", file=sys.stderr)
        return 65
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
