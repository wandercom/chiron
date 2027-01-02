"""Synthetic public Pholus report contract: no execution or authority effects."""
import copy
import json
import subprocess
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parents[1]


def load(name):
    return json.loads((FIXTURES / f"risk_test_plan_{name}.json").read_text(
        encoding="utf-8"))


def cli(report):
    return subprocess.run(
        [sys.executable, "-m", "harness.risk_test_plan"],
        cwd=ROOT, input=json.dumps(report), text=True, encoding="utf-8",
        capture_output=True, check=False, timeout=10,
    )


def accepted(report):
    process = cli(report)
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)
    assert result["authority"] == "none"
    assert result["effects"] == 0
    assert result["coverage"]["weighted_observed_coverage"] == report["weighted_observed_coverage"]
    assert result["coverage"]["weighted_passed_coverage"] == report["weighted_passed_coverage"]
    return result


def keys(result):
    return [(row["pathway_id"], row["id"], row["outcome"])
            for row in result["prioritized_cases"]]


def value(row):
    share = row["weighted_case_share"]
    return Fraction(share["numerator"], share["denominator"])


def test_rare_critical_and_path_local_ids_before_exact_weight():
    report = load("known")
    result = accepted(report)
    assert keys(result) == [
        ("critical-b", "same", "unknown"),
        ("critical-a", "same", "unknown"),
        ("critical-a", "failure", "fail"),
        ("ordinary-z", "same", "fail"),
        ("ordinary-a", "same", "fail"),
        ("ordinary-m", "same", "unknown"),
        ("ordinary-n", "same", "unknown"),
        ("zero", "same", "unknown"),
    ]
    rows = result["prioritized_cases"]
    assert (rows[3]["weighted_case_share"]["basis_points"]
            == rows[4]["weighted_case_share"]["basis_points"])
    assert value(rows[3]) > value(rows[4])
    assert value(rows[-1]) == 0
    expected = Counter((p["id"], c["category"], c["outcome"])
                       for p in report["pathways"] for c in p["cases"]
                       if c["outcome"] != "pass")
    actual = Counter()
    for row in result["category_gaps"]:
        for outcome, field in (("fail", "failed_case_count"), ("unknown", "unknown_case_count")):
            actual[(row["pathway_id"], row["category"], outcome)] += row[field]
    assert +actual == expected


def test_unknown_weight_retains_named_cases_and_no_weighted_credit():
    result = accepted(load("unknown"))
    assert result["weight_status"] == "unknown"
    assert result["coverage"]["weighted_observed_coverage"] is None
    assert result["coverage"]["weighted_passed_coverage"] is None
    assert keys(result) == [
        ("critical-a", "same", "unknown"),
        ("critical-b", "same", "unknown"),
        ("critical-a", "failure", "fail"),
        ("ordinary-a", "same", "fail"),
        ("ordinary-m", "same", "unknown"),
        ("ordinary-n", "same", "unknown"),
        ("ordinary-z", "same", "fail"),
        ("zero", "same", "unknown"),
    ]
    assert all(row["weighted_case_share"] is None for row in result["prioritized_cases"])


@pytest.mark.parametrize("field", [
    "observed_case_count", "passed_case_count", "failed_case_count", "unknown_case_count",
])
@pytest.mark.parametrize("invalid", [999, True, None])
def test_contradictory_counts_refuse(field, invalid):
    report = load("known")
    report["pathways"][0][field] = invalid
    process = cli(report)
    assert process.returncode == 65
    assert not process.stdout


@pytest.mark.parametrize("field", ["observed_coverage", "passed_coverage"])
@pytest.mark.parametrize("mode", ["wrong-value", "wrong-rounding", "boolean", "missing"])
def test_contradictory_coverage_refuses(field, mode):
    report = load("known")
    path = report["pathways"][0]
    if mode == "missing":
        del path[field]
    else:
        ratio = copy.deepcopy(path[field])
        if mode == "wrong-value":
            ratio.update(numerator=1, denominator=1, basis_points=10000)
        elif mode == "wrong-rounding":
            ratio["basis_points"] += 1
        else:
            ratio["numerator"] = True
        path[field] = ratio
    process = cli(report)
    assert process.returncode == 65
    assert not process.stdout
