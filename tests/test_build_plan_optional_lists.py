"""U-chiron-1938-1: declarations survive conversion without opening the step schema."""

from __future__ import annotations

from random import Random

import pytest

from factory_core.build_plan import (
    BuildPlan,
    BuildStep,
    OracleLink,
    PatternCatalog,
    PatternDefinition,
)
from factory_core.manifest import digest_obj
from factory_core.provenance import (
    PHASE_ARCHITECTURE,
    PHASE_OPERATIONAL_MATURITY,
    PHASE_PRODUCT_SPECIFICATION,
    IntentItem,
    PhaseArtifact,
)
from factory_runtime.schema import DocumentValidationError, validate_document

FIELDS = ("delivers_verbs", "promises_probes")


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize(
    "verbs, probes",
    [
        pytest.param((), (), id="legacy"),
        pytest.param(("mix!?",), (), id="verbs"),
        pytest.param((), ("cone[6]",), id="probes"),
        pytest.param(("mix!?", "dip+"), ("cone[6]", "finish.*"), id="both"),
    ],
)
def test_declarations_validate_and_stay_on_their_step(
    seed: int, verbs: tuple[str, ...], probes: tuple[str, ...]
) -> None:
    """Rejecting, dropping, inventing or moving a declaration breaks the round trip."""
    plan = _glaze_plan(seed, verbs, probes)
    expected = {key: sorted(values) for key, values in zip(FIELDS, (verbs, probes)) if values}
    body = plan.body()
    _check_steps(body, seed, expected)
    validate_document("build-plan", body)

    # Independent steps may be rendered in canonical order.
    body["steps"].reverse()
    validate_document("build-plan", body)
    restored = BuildPlan.from_dict(body).body()
    _check_steps(restored, seed, expected)
    validate_document("build-plan", restored)


def _check_steps(body: dict, seed: int, expected: dict) -> None:
    steps = body["steps"]
    assert sorted(step["step_id"] for step in steps) == ["matte", "satin"]
    for step in steps:
        declarations = {key: sorted(step[key]) for key in FIELDS if key in step}
        assert declarations == (expected if step["step_id"] == "matte" else {})
        assert step["configuration"] == _configuration(seed, step["step_id"])


@pytest.mark.parametrize("seed", range(10))
def test_unrelated_step_property_is_rejected(seed: int) -> None:
    body = _glaze_plan(seed).body()
    validate_document("build-plan", body)
    body["steps"][0]["glaze_notes"] = ["unexpected"]
    with pytest.raises(DocumentValidationError, match="glaze_notes"):
        validate_document("build-plan", body)


@pytest.mark.parametrize("field", FIELDS)
def test_empty_string_array_is_allowed(field: str) -> None:
    body = _glaze_plan(0).body()
    body["steps"][0][field] = []
    validate_document("build-plan", body)


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("invalid", ["mix!?", ["cone[6]", 6], None])
def test_declarations_reject_non_arrays_and_non_string_items(field: str, invalid: object) -> None:
    body = _glaze_plan(0).body()
    validate_document("build-plan", body)
    body["steps"][0][field] = invalid
    with pytest.raises(DocumentValidationError, match=field):
        validate_document("build-plan", body)


@pytest.mark.parametrize(
    "field",
    [
        "step_id", "pattern_id", "pattern_digest", "configuration",
        "intent_backreferences", "depends_on",
    ],
)
def test_missing_required_step_field_is_rejected(field: str) -> None:
    body = _glaze_plan(0).body()
    validate_document("build-plan", body)
    del body["steps"][0][field]
    with pytest.raises(DocumentValidationError, match=field):
        validate_document("build-plan", body)


def _order(seed: int) -> list[str]:
    return ["matte", "satin"] if seed % 2 == 0 else ["satin", "matte"]


def _configuration(seed: int, finish: str) -> dict:
    rng = Random(seed)
    return {"layers": [[finish, "oxide.*?"], [rng.randrange(100), "cone[6]"]]}


def _glaze_plan(
    seed: int, verbs: tuple[str, ...] = (), probes: tuple[str, ...] = ()
) -> BuildPlan:
    phases = (PHASE_PRODUCT_SPECIFICATION, PHASE_ARCHITECTURE, PHASE_OPERATIONAL_MATURITY)
    artifacts = tuple(
        PhaseArtifact(
            artifact_id=f"glaze-{phase}",
            phase=phase,
            version="1",
            source_digest=digest_obj({"phase": phase}),
            human_ratifier="human:potter",
            validator_ratifier="agent:validator",
            items=(IntentItem(item_id=f"{phase}:finish", canonical_statement="Check glaze."),),
        )
        for phase in phases
    )
    product, design, probe = (a.backreference(a.items[0]) for a in artifacts)
    catalog = PatternCatalog(
        catalog_id="glazes",
        version="1",
        patterns=tuple(
            PatternDefinition(
                pattern_id=f"glaze-{finish}",
                version="1",
                artifact_digest=digest_obj({"finish": finish}),
                qualification_evidence_digest=digest_obj({"sample": finish}),
                mechanism={"kind": "source-generator", "required_configuration": ["layers"]},
            )
            for finish in _order(seed)
        ),
    )
    return BuildPlan(
        plan_id=f"glaze-{seed}",
        version="1",
        run_id=f"batch-{seed}",
        target_digest=digest_obj({"target": "tile"}),
        construction_mode="regenerate",
        max_build_attempts=2,
        build_input_digest=digest_obj({"batch": seed}),
        pattern_catalog_digest=catalog.content_digest,
        phase_artifact_digests={a.phase: a.content_digest for a in artifacts},
        steps=tuple(
            BuildStep(
                step_id=finish,
                pattern_id=pattern.pattern_id,
                pattern_digest=pattern.content_digest,
                configuration=_configuration(seed, finish),
                intent_backreferences=(product, design),
                delivers_verbs=verbs if finish == "matte" else (),
                promises_probes=probes if finish == "matte" else (),
            )
            for finish, pattern in zip(_order(seed), catalog.patterns)
        ),
        oracle_links=(OracleLink(product, probe),),
    )
