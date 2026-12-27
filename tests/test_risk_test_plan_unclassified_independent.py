"""Synthetic nullable criticality contract with literal producer classifications."""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
FIELDS = (
    "criticality_status", "unclassified_pathways", "unclassified_pathway_count",
    "unclassified_cases", "unclassified_case_count", "unclassified_unmet",
    "unclassified_unmet_count",
)


def fixture(name):
    return (FIXTURES / f"risk_test_plan_unclassified_{name}.json").read_bytes()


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


def test_legacy_bytes_unchanged():
    run = cli(load("legacy"))
    assert run.returncode == 0 and not run.stderr
    assert run.stdout == fixture("legacy-consumer")


@pytest.mark.parametrize("name", ["mixed", "all-null", "unknown-weight"])
def test_unclassified_projections_retain_literal_cases_and_coverage(name):
    report = load(name)
    run = cli(report)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["authority"] == "none" and result["effects"] == 0
    assert {key: result[key] for key in FIELDS} == {key: report[key] for key in FIELDS}
    assert result["weight_status"] == report["weight_status"]
    for key in ("weighted_observed_coverage", "weighted_passed_coverage"):
        assert result["coverage"][key] == report[key]
    wanted = {(row["pathway_id"], row["id"]): row for row in report["prioritized_unmet"]}
    actual = {
        (row["pathway_id"], row["id"]): {
            key: row[key] for key in wanted[(row["pathway_id"], row["id"])]
        } for row in result["prioritized_cases"]
    }
    assert actual == wanted
    assert all(row["critical"] is not None for row in result["prioritized_cases"])
    null_ids = set(report["unclassified_pathways"])
    expected_gaps = []
    for path in report["pathways"]:
        if path["id"] not in null_ids:
            continue
        for category in sorted({case["category"] for case in path["cases"]}):
            cases = [case for case in path["cases"] if case["category"] == category]
            failed = sum(case["outcome"] == "fail" for case in cases)
            unknown = sum(case["outcome"] == "unknown" for case in cases)
            if failed or unknown:
                expected_gaps.append({
                    "pathway_id": path["id"], "category": category, "critical": None,
                    "declared_case_count": len(cases), "failed_case_count": failed,
                    "unknown_case_count": unknown,
                })
    actual_gaps = [row for row in result["category_gaps"] if row["pathway_id"] in null_ids]
    assert actual_gaps == expected_gaps
    if name == "mixed":
        old = load("legacy-consumer")
        null_ids = report["unclassified_pathways"]
        assert result["prioritized_cases"] == [
            row for row in old["prioritized_cases"] if row["pathway_id"] not in null_ids
        ]
        assert result["coverage"] == old["coverage"]
        assert [row for row in result["category_gaps"] if row["pathway_id"] not in null_ids] == [
            row for row in old["category_gaps"] if row["pathway_id"] not in null_ids
        ]
    if name == "unknown-weight":
        assert all(row["weighted_case_share"] is None for row in result["prioritized_cases"])


@pytest.mark.parametrize("key", FIELDS)
def test_partial_unclassified_projection_refused(key):
    packet = load("mixed")
    del packet[key]
    refused(packet)


@pytest.mark.parametrize("key", [
    "unclassified_pathway_count", "unclassified_case_count", "unclassified_unmet_count",
])
def test_contradictory_unclassified_count_refused(key):
    packet = load("mixed")
    packet[key] += 1
    refused(packet)


@pytest.mark.parametrize("key", [
    "unclassified_pathways", "unclassified_cases", "unclassified_unmet",
])
def test_duplicate_unclassified_projection_refused(key):
    packet = load("mixed")
    packet[key].append(copy.deepcopy(packet[key][0]))
    refused(packet)


def test_false_unclassified_projection_on_legacy_refused():
    packet = load("legacy")
    mixed = load("mixed")
    packet.update({key: mixed[key] for key in FIELDS})
    refused(packet)


@pytest.mark.parametrize("field,key,value", [
    ("unclassified_cases", "critical", False),
    ("unclassified_cases", "evidence_ref", "wrong"),
    ("unclassified_unmet", "outcome", "pass"),
])
def test_inconsistent_unclassified_case_refused(field, key, value):
    packet = load("mixed")
    packet[field][0][key] = value
    refused(packet)


def test_unclassified_path_must_exist_with_null_classification():
    packet = load("mixed")
    packet["unclassified_pathways"][0] = "known-ordinary"
    refused(packet)


def test_unclassified_cannot_enter_known_priority():
    packet = load("mixed")
    packet["prioritized_unmet"].append({
        **packet["unclassified_unmet"][0], "weighted_case_share": None,
    })
    refused(packet)
