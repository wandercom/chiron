"""Independent public-report consistency oracle: fabricated evidence only."""

import copy
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name="known"):
    path = FIXTURES / f"risk_test_plan_consistency_{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def cli(report):
    return subprocess.run(
        [sys.executable, "-m", "harness.risk_test_plan"],
        cwd=ROOT,
        input=json.dumps(report),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
        timeout=10,
    )


def safe_result(report):
    result = cli(report)
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response["authority"] == "none"
    assert type(response["effects"]) is int and response["effects"] == 0
    return response


def refuse(report):
    result = cli(report)
    assert result.returncode == 65
    assert not result.stdout


def ratio(value):
    assert isinstance(value, Fraction)
    n, d = value.numerator, value.denominator
    return {
        "numerator": n,
        "denominator": d,
        "basis_points": (20000 * n + d) // (2 * d),
    }


def weight_map(report):
    paths = report["pathways"]
    total = sum(p["traffic_count"] for p in paths)
    raw = {
        p["id"]: max(
            Fraction(p["traffic_count"], total),
            Fraction(p["floor_basis_points"], 10000),
        )
        for p in paths
    }
    return {k: v / sum(raw.values()) for k, v in raw.items()}


def recompute_coverage(report, weights):
    observed = passed = Fraction()
    for p in report["pathways"]:
        n = len(p["cases"])
        w = weights[p["id"]]
        observed += w * Fraction(sum(c["outcome"] != "unknown" for c in p["cases"]), n)
        passed += w * Fraction(sum(c["outcome"] == "pass" for c in p["cases"]), n)
    return {
        "weighted_observed_coverage": ratio(observed),
        "weighted_passed_coverage": ratio(passed),
    }


def override_weights(report, weights):
    """Keep projections coherent with the deliberately false weight vector."""
    for p in report["pathways"]:
        p["normalized_weight"] = ratio(weights[p["id"]])
    for k in ("prioritized_unmet", "critical_unmet"):
        for r in report[k]:
            path = next(p for p in report["pathways"] if p["id"] == r["pathway_id"])
            r["weighted_case_share"] = ratio(weights[path["id"]] / len(path["cases"]))
    report.update(recompute_coverage(report, weights))
    # Keep the residual projection coherent too; retain source-declared cases.
    residual = []
    for p in report["pathways"]:
        n = len(p["cases"])
        share = weights[p["id"]] * Fraction(
            sum(c["outcome"] != "pass" for c in p["cases"]), n
        )
        if share:
            residual.append((share, p["id"]))
    if residual:
        value, path_id = min(residual, key=lambda row: (-row[0], row[1]))
        report["worst_weighted_residual"] = {
            "pathway_id": path_id,
            "weighted_unpassed_share": ratio(value),
        }
    else:
        report["worst_weighted_residual"] = None


def test_exact_aggregate_and_denominator_including_passes():
    report = fixture()
    weights = weight_map(report)
    assert (
        report["weighted_observed_coverage"]
        == recompute_coverage(report, weights)["weighted_observed_coverage"]
    )
    assert (
        report["weighted_passed_coverage"]
        == recompute_coverage(report, weights)["weighted_passed_coverage"]
    )
    for p in report["pathways"]:
        assert p["normalized_weight"] == ratio(weights[p["id"]])
    result = safe_result(report)
    assert result["coverage"] == recompute_coverage(report, weights)
    gap = next(
        x
        for x in result["category_gaps"]
        if x["pathway_id"] == "critical-a" and x["category"] == "boundary"
    )
    assert gap["declared_case_count"] == 3
    assert gap["failed_case_count"] == gap["unknown_case_count"] == 1
    assert not any(x["outcome"] == "pass" for x in result["prioritized_cases"])


def test_unmet_projection_permutation_does_not_change_priority():
    r = fixture()
    expected = safe_result(r)
    r["prioritized_unmet"].reverse()
    assert safe_result(r)["prioritized_cases"] == expected["prioritized_cases"]


@pytest.mark.parametrize(
    "field", ["weighted_passed_coverage", "weighted_observed_coverage"]
)
def test_coherent_looking_but_false_weighted_aggregate_refuses(field):
    report = fixture()
    # Both replacements remain within [0,1] and preserve passed <= observed.
    report[field] = ratio(
        Fraction(1, 10) if field.endswith("passed_coverage") else Fraction(1)
    )
    refuse(report)


@pytest.mark.parametrize("mode", ["not-normalized", "wrong-positive-normalization"])
def test_weight_vector_must_follow_declared_inputs(mode):
    r = fixture()
    weights = weight_map(r)
    if mode == "not-normalized":
        weights = {k: v / 2 for k, v in weights.items()}
    else:
        # Equal total but false shares; swap close uneven ordinary values, keep range valid.
        a, z = "ordinary-a", "ordinary-z"
        weights[a], weights[z] = weights[z], weights[a]
    override_weights(r, weights)
    refuse(r)


@pytest.mark.parametrize(
    "mode",
    ["missing", "duplicate", "invented", "wrong-case", "wrong-outcome", "wrong-share"],
)
def test_critical_projection_agrees_with_all_declared_cases(mode):
    r = fixture()
    rows = r["critical_unmet"]
    if mode == "missing":
        rows.pop()
    elif mode == "duplicate":
        rows.append(copy.deepcopy(rows[0]))
    elif mode == "invented":
        rows.append(dict(rows[0], id="fabricated"))
    elif mode == "wrong-case":
        rows[0]["pathway_id"] = "ordinary-a"
    elif mode == "wrong-outcome":
        rows[0]["outcome"] = "pass"
    else:
        rows[0]["weighted_case_share"] = ratio(Fraction(1))
    refuse(r)


@pytest.mark.parametrize(
    "mode", ["null-traffic", "null-floor", "zero-total", "unknown-on-complete"]
)
def test_weight_status_must_follow_actual_inventory(mode):
    r = fixture()
    if mode == "null-traffic":
        r["pathways"][0]["traffic_count"] = None
    elif mode == "null-floor":
        r["pathways"][0]["floor_basis_points"] = None
    elif mode == "zero-total":
        for p in r["pathways"]:
            p["traffic_count"] = 0
    else:
        r["weight_status"] = "unknown"
    refuse(r)


def test_unknown_weights_have_no_numeric_aggregate_or_case_shares():
    r = fixture("unknown")
    out = safe_result(r)
    assert out["weight_status"] == "unknown"
    assert out["coverage"]["weighted_observed_coverage"] is None
    assert out["coverage"]["weighted_passed_coverage"] is None
    assert all(x["weighted_case_share"] is None for x in out["prioritized_cases"])
    # A numeric zero must not substitute for missing measurement.
    r["weighted_passed_coverage"] = ratio(Fraction())
    refuse(r)


@pytest.mark.parametrize(
    "field",
    ["worst-residual", "traffic-share", "effective-weight", "unknown-extension"],
)
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_json_refuses_even_in_secondary_evidence(field, bad):
    r = fixture()
    if field == "worst-residual":
        r["worst_weighted_residual"]["weighted_unpassed_share"]["basis_points"] = bad
    elif field == "traffic-share":
        r["pathways"][0]["traffic_share"]["basis_points"] = bad
    elif field == "effective-weight":
        r["pathways"][0]["effective_weight"]["basis_points"] = bad
    else:
        r["unexpected"] = bad
    refuse(r)
