"""Regression for U-chiron-2629-1.

The build-plan/1 schema requires depends_on and pattern_id on every step.
Editing a returned schema must never change another read or make a missing
field valid. The plan is independent of both the loader and the plan renderer.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from factory_runtime.schema import (
    SCHEMA_NAMES,
    DocumentValidationError,
    load_schema,
    validate_document,
)

STEP_FIELDS = ("depends_on", "pattern_id")
OMISSIONS = (
    pytest.param(("depends_on",), id="depends_on"),
    pytest.param(("pattern_id",), id="pattern_id"),
    pytest.param(STEP_FIELDS, id="both"),
)


@pytest.fixture
def felt_plan(tmp_path: Path) -> Path:
    """Two independent felt patterns with empty, explicitly present dependencies."""
    digest = "sha256:" + "a" * 64

    def reference(item: str) -> dict[str, str]:
        return {
            "artifact_id": "felt-spec",
            "artifact_digest": digest,
            "item_id": item,
            "intent_digest": digest,
        }

    plan = {
        "schema_version": "factory-build-plan/1",
        "plan_id": "felt-shapes",
        "version": "1",
        "run_id": "felt-1",
        "target_digest": digest,
        "construction_mode": "regenerate",
        "max_build_attempts": 1,
        "build_input_digest": digest,
        "pattern_catalog_digest": digest,
        "phase_artifact_digests": {
            "product-specification": digest,
            "architecture": digest,
            "operational-maturity": digest,
        },
        "steps": [
            {
                "step_id": f"cut-{shape}",
                "pattern_id": f"felt-{shape}",
                "pattern_digest": "sha256:" + digit * 64,
                "configuration": {"shape": shape},
                "intent_backreferences": [reference(shape)],
                "depends_on": [],
            }
            for shape, digit in (("circle", "b"), ("square", "c"))
        ],
        "oracle_links": [{"expectation": reference("shapes"), "oracle": reference("outlines")}],
    }
    path = tmp_path / "felt.json"
    path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    return path


def _open_plan(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _required(schema: Mapping[str, Any]) -> list[str]:
    return schema["properties"]["steps"]["items"]["required"]


@contextmanager
def _remove(required: list[str], fields: tuple[str, ...]) -> Iterator[None]:
    # Even a failing implementation may share this list with unrelated tests.
    original = required.copy()
    try:
        for field in fields:
            required.remove(field)
        yield
    finally:
        required[:] = original


def _assert_missing(report: str, step: int, fields: tuple[str, ...]) -> None:
    issues = [line for line in report.splitlines() if "required" in line]
    for index in (0, 1):
        for field in STEP_FIELDS:
            reported = any(f"steps/{index}:" in line and field in line for line in issues)
            assert reported == (index == step and field in fields), report


def _reject_omissions(plan: dict[str, Any], step: int, fields: tuple[str, ...]) -> str:
    for field in fields:
        del plan["steps"][step][field]
    with pytest.raises(DocumentValidationError) as error:
        validate_document("build-plan", plan)
    report = str(error.value)
    _assert_missing(report, step, fields)
    return report


@pytest.mark.parametrize("field", STEP_FIELDS)
def test_unchanged_and_detached_list_controls(felt_plan: Path, field: str) -> None:
    """A complete plan passes and each omission fails even without a schema edit."""
    assert validate_document("build-plan", _open_plan(felt_plan)) is None
    unedited = _reject_omissions(_open_plan(felt_plan), 0, (field,))
    detached = _required(load_schema("build-plan")).copy()
    detached.remove(field)
    assert _reject_omissions(_open_plan(felt_plan), 0, (field,)) == unedited


@pytest.mark.parametrize("fields", OMISSIONS)
def test_local_edit_cannot_relax_step_validation(felt_plan: Path, fields: tuple[str, ...]) -> None:
    """Validate immediately after the edit, before another read could hide a leak."""
    local = load_schema("build-plan")
    with _remove(_required(local), fields):
        first = _reject_omissions(_open_plan(felt_plan), 0, fields)
        assert validate_document("build-plan", _open_plan(felt_plan)) is None
        assert _reject_omissions(_open_plan(felt_plan), 0, fields) == first
        assert set(STEP_FIELDS) <= set(_required(load_schema("build-plan")))
        assert set(fields).isdisjoint(_required(local))


def test_nested_dictionary_edit_cannot_weaken_a_reference(felt_plan: Path) -> None:
    """A caller relaxing the referenced digest pattern cannot admit a bad step digest."""
    earlier = load_schema("build-plan")
    rule = load_schema("build-plan")["$defs"]["digest"]
    original = rule["pattern"]
    try:
        rule["pattern"] = ".*"
        plan = _open_plan(felt_plan)
        plan["steps"][1]["pattern_digest"] = "invalid"
        with pytest.raises(DocumentValidationError, match="steps/1/pattern_digest"):
            validate_document("build-plan", plan)
        assert earlier["$defs"]["digest"]["pattern"] == original
        assert load_schema("build-plan")["$defs"]["digest"]["pattern"] == original
        assert rule["pattern"] == ".*"
    finally:
        rule["pattern"] = original


def test_local_minimum_cannot_reject_a_complete_plan(felt_plan: Path) -> None:
    """A stricter step count belongs only to the caller that set it."""
    steps = load_schema("build-plan")["properties"]["steps"]
    original = steps["minItems"]
    try:
        steps["minItems"] = 3
        assert validate_document("build-plan", _open_plan(felt_plan)) is None
        assert load_schema("build-plan")["properties"]["steps"]["minItems"] == 1
        assert steps["minItems"] == 3
    finally:
        steps["minItems"] = original


@pytest.mark.parametrize("seed", range(10))
def test_felt_schema_orders(felt_plan: Path, seed: int) -> None:
    """Later reads and validation must survive any history of retained local edits."""
    rng = random.Random(seed)
    actions = rng.choices(
        ("read", "copy", "round-trip", *STEP_FIELDS, "both"),
        weights=(1, 1, 1, 2, 2, 1),
        k=50,
    )
    earlier = load_schema("build-plan")
    original = _required(earlier).copy()
    complete = _open_plan(felt_plan)
    with ExitStack() as edits:
        for turn, action in enumerate(actions, 1):
            local = load_schema("build-plan")
            if action == "copy":
                local = deepcopy(local)
                plan = deepcopy(complete)
            elif action == "round-trip":
                local = json.loads(json.dumps(dict(local)))
                plan = json.loads(json.dumps(dict(complete)))
            else:
                plan = _open_plan(felt_plan)
            fields = (action,) if action in STEP_FIELDS else STEP_FIELDS
            if action != "read":
                edits.enter_context(_remove(_required(local), fields))
            assert _required(load_schema("build-plan")) == original, (turn, action)
            assert _required(earlier) == original, (turn, action)
            _reject_omissions(plan, rng.randrange(2), fields)
            assert validate_document("build-plan", complete) is None


def test_schema_lookup_preserves_versions_and_refuses_unknown_names(felt_plan: Path) -> None:
    """A miss must never fall back to an already loaded schema."""
    assert "build-plan" in SCHEMA_NAMES
    assert load_schema("build-plan")["$id"] == "factory://schemas/build-plan/1"
    assert load_schema("evidence-bundle-v2")["$id"] == "factory://schemas/evidence-bundle/2"
    assert load_schema("evidence-bundle")["$id"] == "factory://schemas/evidence-bundle/3"
    with pytest.raises(DocumentValidationError, match="unknown-felt-plan"):
        load_schema("unknown-felt-plan")
    with pytest.raises(DocumentValidationError, match="unknown-felt-plan"):
        validate_document("unknown-felt-plan", _open_plan(felt_plan))


def _validate_cli(path: Path) -> subprocess.CompletedProcess[str]:
    original = path.read_bytes()
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-P",
            "-m",
            "factory_runtime.cli",
            "validate-document",
            "--schema",
            "build-plan",
            "--input",
            str(path),
        ],
        cwd=path.parent,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == original
    return result


def test_cli_reports_the_complete_plan_digest(felt_plan: Path) -> None:
    """The CLI must identify the actual input and digest its canonical JSON."""
    canonical = json.dumps(_open_plan(felt_plan), sort_keys=True, separators=(",", ":"))
    result = _validate_cli(felt_plan)
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response["schema"] == "build-plan"
    assert response["input"] == str(felt_plan)
    assert response["digest"] == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    assert response["valid"] is True


@pytest.mark.parametrize("fields", OMISSIONS)
def test_cli_reports_every_missing_field(felt_plan: Path, fields: tuple[str, ...]) -> None:
    """An unrelated error or a success exit cannot stand in for a structural refusal."""
    plan = _open_plan(felt_plan)
    for field in fields:
        del plan["steps"][0][field]
    felt_plan.write_text(json.dumps(plan), encoding="utf-8")
    result = _validate_cli(felt_plan)
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert result.stderr.startswith("factory: refused:")
    _assert_missing(result.stderr, 0, fields)
