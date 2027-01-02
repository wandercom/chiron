"""Fabricated public producer reports with unknown traffic measurement intervals."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
RATIO = {"numerator": 1, "denominator": 1, "basis_points": 10000}


def fixture(name):
    return (FIXTURES / f"risk_test_plan_window_{name}.json").read_bytes()


def load(name):
    return json.loads(fixture(name))


def cli(packet):
    return subprocess.run(
        [sys.executable, "-m", "harness.risk_test_plan"],
        cwd=ROOT, input=json.dumps(packet).encode("utf-8"),
        capture_output=True, check=False, timeout=10,
    )


def refused(packet):
    run = cli(packet)
    assert run.returncode == 65
    assert not run.stdout and run.stderr and b"Traceback" not in run.stderr


@pytest.mark.parametrize("name", ["known", "unknown", "unknown-suite"])
def test_legacy_known_window_byte_exact(name):
    run = cli(load(name))
    assert run.returncode == 0 and not run.stderr
    assert run.stdout == fixture(f"{name}-consumer")


@pytest.mark.parametrize("name,old", [("null", "unknown"), ("null-suite", "unknown-suite")])
def test_window_null_only_changes_window_not_evidence(name, old):
    packet = load(name)
    run = cli(packet)
    assert run.returncode == 0 and not run.stderr
    out = json.loads(run.stdout)
    assert out == {**load(f"{old}-consumer"), "window": None}
    assert out["window"] is None
    assert out["authority"] == "none" and out["effects"] == 0
    assert out["weight_status"] == "unknown"
    for key in ("weighted_observed_coverage", "weighted_passed_coverage"):
        assert out["coverage"][key] is None
    assert all(row["weighted_case_share"] is None for row in out["prioritized_cases"])
    assert all(row["critical"] is not None for row in out["prioritized_cases"])
    null_ids = set(packet["unclassified_pathways"])
    expected = []
    for path in packet["pathways"]:
        if path["id"] not in null_ids:
            continue
        for category in sorted({case["category"] for case in path["cases"]}):
            cases = [case for case in path["cases"] if case["category"] == category]
            failed = sum(case["outcome"] == "fail" for case in cases)
            unknown = sum(case["outcome"] == "unknown" for case in cases)
            if failed or unknown:
                expected.append({
                    "pathway_id": path["id"], "category": category, "critical": None,
                    "declared_case_count": len(cases), "failed_case_count": failed,
                    "unknown_case_count": unknown,
                })
    assert [row for row in out["category_gaps"] if row["pathway_id"] in null_ids] == expected
    if "suite_context" in out:
        assert out["suite_context"]["case_credit"] == 0
        assert out["suite_context"]["verified"] is False
        assert out["suite_context"]["receipts"][0]["window"] == (
            packet["suite_context"]["receipts"][0]["window"]
        )


def test_missing_window_refused():
    packet = load("null")
    del packet["window"]
    refused(packet)


@pytest.mark.parametrize("window", ["unknown", False, [], {}, {"start": None, "end": None}])
def test_malformed_window_refused(window):
    packet = load("null")
    packet["window"] = window
    refused(packet)


@pytest.mark.parametrize("count", [0, 1, 100])
@pytest.mark.parametrize("path_index", [0, 1, 2])
def test_any_known_count_with_null_window_refused(count, path_index):
    packet = load("null")
    packet["pathways"][path_index]["traffic_count"] = count
    refused(packet)


def test_all_known_counts_with_null_window_refused():
    packet = load("known")
    packet["window"] = None
    refused(packet)


@pytest.mark.parametrize("key", ["weighted_observed_coverage", "weighted_passed_coverage"])
def test_invented_weighted_coverage_refused(key):
    packet = load("null")
    packet[key] = RATIO
    refused(packet)


def test_invented_weighted_residual_refused():
    packet = load("null")
    packet["worst_weighted_residual"] = load("known")["worst_weighted_residual"]
    assert packet["worst_weighted_residual"] is not None
    refused(packet)


def test_invented_known_weight_status_refused():
    packet = load("null")
    packet["weight_status"] = "known"
    refused(packet)


@pytest.mark.parametrize("key", ["traffic_share", "effective_weight", "normalized_weight"])
def test_invented_derived_pathway_weight_refused(key):
    packet = load("null")
    packet["pathways"][0][key] = RATIO
    refused(packet)


def test_invented_case_share_refused():
    packet = load("null")
    packet["prioritized_unmet"][0]["weighted_case_share"] = RATIO
    refused(packet)


def test_invented_classification_refused():
    packet = load("null")
    packet["unclassified_cases"][0]["critical"] = False
    refused(packet)


def test_invented_suite_case_credit_refused():
    packet = load("null-suite")
    packet["suite_context"]["case_credit"] = 1
    refused(packet)
