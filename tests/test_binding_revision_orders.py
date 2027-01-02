"""Binding revision orders (R-chiron-342-1). Only unchanged intent can renew a citation.

The sequence oracle tracks versions and cord counts independently of the digests.
Build plans vary step and oracle citations separately to check each kind of coverage.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from contextlib import chdir
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from random import Random

import pytest
from jsonschema import Draft202012Validator

from factory_core.build_plan import (
    CONSTRUCTION_REGENERATE,
    BuildPlan,
    BuildPlanBundle,
    BuildPlanReport,
    BuildStep,
    OracleLink,
    PatternCatalog,
    PatternDefinition,
    verify_build_plan,
)
from factory_core.provenance import (
    CLAIM_TASK,
    PHASE_ARCHITECTURE,
    PHASE_OPERATIONAL_MATURITY,
    PHASE_PRODUCT_SPECIFICATION,
    IntentBackreference,
    IntentItem,
    PhaseArtifact,
    ProvenanceBundle,
    ProvenanceClaim,
    ProvenanceReport,
    verify_intent_provenance,
)
from factory_runtime.schema import load_schema, validate_document


def _digest(text: str) -> str:
    return "sha256:" + sha256(text.encode()).hexdigest()


def _artifact(
    phase: str, *items: IntentItem, version: int = 0, artifact_id: str | None = None
) -> PhaseArtifact:
    return PhaseArtifact(
        artifact_id=f"sheet-{phase}" if artifact_id is None else artifact_id,
        phase=phase,
        version=str(version),
        source_digest=_digest(f"{phase}-{version}"),
        human_ratifier="human-1",
        validator_ratifier="validator-1",
        items=items,
    )


def _fold(version: int, cords: int, *predecessors: IntentBackreference) -> PhaseArtifact:
    return _artifact(
        PHASE_PRODUCT_SPECIFICATION,
        IntentItem("fold", f"Bind with {cords} cords.", supersedes=predecessors),
        version=version,
    )


def _phases(product: PhaseArtifact) -> tuple[PhaseArtifact, ...]:
    return (
        product,
        _artifact(PHASE_ARCHITECTURE, IntentItem("jig", "Use one folding jig.")),
        _artifact(PHASE_OPERATIONAL_MATURITY, IntentItem("count", "Check the cord count.")),
    )


def _reference(artifact: PhaseArtifact) -> IntentBackreference:
    return artifact.backreference(artifact.items[0])


def _change_first_item(artifact: PhaseArtifact, statement: str) -> PhaseArtifact:
    # A single replacement can contain both a changed item and a genuine renewal.
    renewed = tuple(
        replace(item, supersedes=(artifact.backreference(item),)) for item in artifact.items
    )
    changed = replace(renewed[0], canonical_statement=statement)
    return replace(artifact, version="1", items=(changed, *renewed[1:]))


def _trust(artifacts: tuple[PhaseArtifact, ...]) -> dict[str, str]:
    return {artifact.artifact_id: artifact.content_digest for artifact in artifacts}


def _assert_issues(
    issues: tuple[str, ...],
    stale: dict[str, IntentBackreference],
    repeated: bool,
) -> None:
    # The two checks can reject different claims in the same report. Match one
    # complete message per claim, retaining duplicates even when the IDs collide.
    alternatives = [
        (
            f"intent-digest-mismatch:{task}:{ref.artifact_id}:{ref.item_id}",
            f"backreference-artifact-digest-mismatch:{task}:{ref.artifact_id}",
        )
        for task, ref in stale.items()
    ]
    phase_issues = [f"phase-duplicate:{PHASE_ARCHITECTURE}:2"] if repeated else []
    assert len(issues) == len(stale) + len(phase_issues), issues
    assert any(
        sorted(issues) == sorted([*phase_issues, *messages])
        for messages in itertools.product(*alternatives)
    ), (issues, alternatives, phase_issues)


def _assert_report(
    report: ProvenanceReport,
    artifacts: tuple[PhaseArtifact, ...],
    citations: dict[str, IntentBackreference],
    rejected: set[str],
    repeated: bool,
) -> None:
    expected = citations.keys() - rejected
    assert report.satisfied is (not rejected and not repeated), report
    assert len(report.resolved_claims) == len(expected)
    assert {claim.claim_id for claim in report.resolved_claims} == expected
    _assert_issues(report.issues, {task: citations[task] for task in sorted(rejected)}, repeated)

    output = report.to_dict()
    assert output["satisfied"] is report.satisfied
    assert sorted(output["issues"]) == sorted(report.issues)
    rows = {row["claim_id"]: row for row in output["resolved_claims"]}
    assert len(output["resolved_claims"]) == len(expected)
    assert rows.keys() == expected

    # The serialized citation must also carry the renewed artifact digest and original intent.
    sources = {artifact.artifact_id: artifact for artifact in artifacts}
    for claim in report.resolved_claims:
        row = rows[claim.claim_id]
        cited = citations[claim.claim_id]
        source = sources[cited.artifact_id]
        item = next(item for item in source.items if item.item_id == cited.item_id)
        assert claim.kind == row["kind"] == CLAIM_TASK
        assert claim.artifact_id == row["artifact_id"] == cited.artifact_id
        assert claim.artifact_digest == row["artifact_digest"] == source.content_digest
        assert claim.item_id == row["item_id"] == item.item_id
        assert claim.intent_digest == row["intent_digest"] == cited.intent_digest
        assert claim.intent_digest == item.intent_digest
        assert claim.canonical_statement == row["canonical_statement"] == item.canonical_statement


def _check_claims(
    artifacts: tuple[PhaseArtifact, ...],
    citations: dict[str, IntentBackreference],
    rejected: set[str],
    repeated: bool = False,
) -> None:
    trusted = _trust(artifacts)
    claims = tuple(ProvenanceClaim(task, CLAIM_TASK, ref) for task, ref in citations.items())
    bundle = ProvenanceBundle(artifacts, claims, trusted)
    for report in (
        verify_intent_provenance(artifacts, claims, trusted),
        bundle.verify(),
        ProvenanceBundle.from_dict(bundle.to_dict()).verify(),
    ):
        _assert_report(report, artifacts, citations, rejected, repeated)


def _check(
    product: PhaseArtifact,
    citations: dict[str, IntentBackreference],
    rejected: set[str],
    repeated: bool = False,
) -> None:
    artifacts = _phases(product)
    if repeated:
        artifacts += (replace(artifacts[1], artifact_id="second-jig-sheet"),)
    _check_claims(artifacts, citations, rejected, repeated)
    if len(citations) > 1:
        for task, ref in citations.items():
            _check_claims(artifacts, {task: ref}, rejected & {task}, repeated)


@pytest.mark.parametrize("repeated", [False, True])
def test_changed_statement_cannot_be_accepted_or_masked_by_a_repeated_phase(repeated: bool) -> None:
    original = _fold(0, 2)
    old = _reference(original)
    citations = {"task": old}
    _check(original, citations, set())
    _check(_fold(1, 3, old), citations, {"task"}, repeated)


def test_unchanged_renewal_requires_the_exact_predecessor() -> None:
    old = _reference(_fold(0, 2))
    _check(_fold(1, 2, old), {"task": old}, set())
    _check(_fold(1, 2), {"task": old}, {"task"})


class _TypedCitation(IntentBackreference):
    """A caller can retain a typed citation while reloading a different document."""


@dataclass(frozen=True)
class _ItemCitation(IntentBackreference):
    """An editor groups revisions by item, even when their signed digests differ."""

    artifact_digest: str = field(compare=False)
    intent_digest: str = field(compare=False)


@dataclass(frozen=True)
class _AnnotatedCitation(IntentBackreference):
    """Local notes may distinguish identical citations or make them unhashable."""

    note: str | dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class _AnnotatedArtifact(PhaseArtifact):
    # Keep the artifact hashable even when the citations it issues carry dictionaries.
    note: str | dict[str, str] = field(compare=False)

    def backreference(self, item: IntentItem) -> IntentBackreference:
        signed = super().backreference(item)
        return _AnnotatedCitation(**signed.to_dict(), note=self.note)


def _annotated(artifact: PhaseArtifact, note: str | dict[str, str]) -> _AnnotatedArtifact:
    return _AnnotatedArtifact(
        artifact_id=artifact.artifact_id,
        phase=artifact.phase,
        version=artifact.version,
        source_digest=artifact.source_digest,
        human_ratifier=artifact.human_ratifier,
        validator_ratifier=artifact.validator_ratifier,
        items=artifact.items,
        note=note,
    )


@pytest.mark.parametrize("cords", [2, 3])
def test_reloading_only_the_artifact_keeps_a_typed_task_bound_to_its_intent(cords: int) -> None:
    # A full bundle round trip would erase the difference in reference classes.
    held = _TypedCitation.from_dict(_reference(_fold(0, 2)).to_dict())
    revised = _fold(1, cords, held)
    reloaded = PhaseArtifact.from_dict(revised.body())
    _check(reloaded, {"task": held}, set() if cords == 2 else {"task"})


def test_task_and_predecessor_notes_can_differ_without_changing_the_signed_intent() -> None:
    """Reloading both sides would erase the distinct dictionaries before verification."""
    old = _reference(_fold(0, 2))
    declared = _AnnotatedCitation(**old.to_dict(), note={"copy": "sheet"})
    held = replace(declared, note={"copy": "task"})
    _check(_fold(1, 2, declared), {"task": held}, set())
    _check(_fold(1, 3, declared), {"task": held}, {"task"})


def test_refreshed_task_resolves_the_replacement_statement() -> None:
    old = _reference(_fold(0, 2))
    current = _fold(1, 3, old)
    _check(current, {"task": _reference(current)}, set())


def test_rejections_cannot_be_attributed_to_a_similarly_named_task() -> None:
    old = _reference(_fold(0, 2))
    current = _fold(1, 3, old)
    citations = {"task-1": old, "task-10": _reference(current), "task-100": old}
    _check(current, citations, {"task-1", "task-100"})


def _check_collision(
    before: tuple[PhaseArtifact, ...],
    after: tuple[PhaseArtifact, ...],
    first: IntentBackreference,
    second: IntentBackreference,
    *,
    refresh_artifact: bool = False,
) -> None:
    for artifact in (*before, *after):
        validate_document("phase-artifact", artifact.body())
    _check_claims(before, {"task": first, "task:sheet": second}, set())

    if refresh_artifact:
        # Isolate lost intent diagnostics even when the artifact digest is current.
        digests = _trust(after)
        first = replace(first, artifact_digest=digests[first.artifact_id])
        second = replace(second, artifact_digest=digests[second.artifact_id])
    citations = {"task": first, "task:sheet": second}
    # Check the real claim schema including its local references. A refusal for
    # an invalid identifier would say nothing about distinct stale citations.
    schema = load_schema("evidence-bundle-v2")
    validation = Draft202012Validator({"$defs": schema["$defs"], **schema["properties"]["claims"]})
    validation.validate(
        [ProvenanceClaim(task, CLAIM_TASK, ref).to_dict() for task, ref in citations.items()]
    )

    # Renaming a task or reversing claim order cannot lose a rejection.
    for group in (
        {"task": first},
        {"task:sheet": second},
        {"task": first, "task:other": second},
        citations,
        {"task:sheet": second, "task": first},
    ):
        _check_claims(after, group, set(group))
    extra = _artifact(
        PHASE_ARCHITECTURE, IntentItem("base", "Use a flat base."), artifact_id="base"
    )
    _check_claims((*after, extra), citations, set(citations), repeated=True)


@pytest.mark.parametrize("refresh_artifact", [False, True])
def test_colons_in_task_and_item_ids_cannot_merge_two_rejections(refresh_artifact: bool) -> None:
    # The task and item IDs can each contain a namespace. Joining the fields
    # with colons gives "task:sheet:sheet:fold" for both distinct claims.
    before = _artifact(
        PHASE_PRODUCT_SPECIFICATION,
        IntentItem("sheet:fold", "Make two folds."),
        IntentItem("fold", "Bind with 2 cords."),
        artifact_id="sheet",
    )
    folds, cords = (before.backreference(item) for item in before.items)
    after = replace(
        before,
        version="1",
        source_digest=_digest("updated sheet"),
        items=(
            IntentItem("sheet:fold", "Make three folds.", (folds,)),
            IntentItem("fold", "Bind with 3 cords.", (cords,)),
        ),
    )
    _check_collision(
        _phases(before), _phases(after), folds, cords, refresh_artifact=refresh_artifact
    )


@pytest.mark.parametrize("changed", [False, True])
def test_colons_in_task_and_artifact_ids_preserve_both_digest_mismatches(changed: bool) -> None:
    # Even the shorter artifact-digest diagnostic has the same suffix for both
    # claims ("task:sheet:part"). The item ID is identical across phases too.
    product = replace(_fold(0, 2), artifact_id="sheet:part")
    architecture = _artifact(
        PHASE_ARCHITECTURE, IntentItem("fold", "Use a two-slot jig."), artifact_id="part"
    )
    strategy = _phases(product)[2]
    if changed:
        after = (
            _change_first_item(product, "Bind with 3 cords."),
            _change_first_item(architecture, "Use a three-slot jig."),
            strategy,
        )
    else:
        # Undeclared renewals force the artifact check with unchanged intent.
        after = (replace(product, version="1"), replace(architecture, version="1"), strategy)
    _check_collision(
        (product, architecture, strategy), after, _reference(product), _reference(architecture)
    )


def test_return_to_two_cords_rejects_only_the_three_cord_citation() -> None:
    first = _reference(_fold(0, 2))
    middle = _reference(_fold(1, 3, first))
    current = _fold(2, 2, first, middle)
    citations = {"first": first, "middle": middle, "current": _reference(current)}
    _check(current, citations, {"middle"})


def _prefixes(
    seed: int,
) -> Iterator[tuple[PhaseArtifact, dict[str, IntentBackreference], set[str], bool]]:
    rng = Random(seed)
    product = _fold(0, 2)
    cords = [2]
    references = [_reference(product)]
    cited = {"task-1": 0, "task-10": 0, "task-2": 0}
    valid = {0}
    for _ in range(50):
        action = rng.choice(("change", "renew", "omit", "refresh", "replay"))
        latest = len(cords) - 1
        if action in ("refresh", "replay"):
            task = rng.choice(tuple(cited))
            cited[task] = latest if action == "refresh" else rng.randrange(latest + 1)
        else:
            count = cords[latest]
            if action == "change":
                count = rng.choice([n for n in (2, 3, 4) if n != count])
            declared = [] if action == "omit" else [latest]
            declared.extend(i for i in range(latest) if rng.choice((False, True)))
            rng.shuffle(declared)
            version = len(cords)
            valid = {version} | {i for i in declared if cords[i] == count}
            product = _fold(version, count, *(references[i] for i in declared))
            cords.append(count)
            references.append(_reference(product))

        order = rng.sample(list(cited), len(cited))
        citations = {task: references[cited[task]] for task in order}
        rejected = {task for task, version in cited.items() if version not in valid}
        yield product, citations, rejected, rng.choice((False, True))


@pytest.mark.parametrize("seed", range(10))
def test_revision_orders(seed: int) -> None:
    """Catch lost, duplicated or retargeted citations after any revision or task edit."""
    for prefix, inputs in enumerate(_prefixes(seed), start=1):
        try:
            _check(*inputs)
        except AssertionError as error:
            error.add_note(f"seed={seed}, prefix={prefix}")
            raise


def _links(product: PhaseArtifact, strategy: PhaseArtifact) -> tuple[OracleLink, ...]:
    return tuple(
        OracleLink(product.backreference(expectation), strategy.backreference(oracle))
        for expectation, oracle in zip(product.items, strategy.items, strict=True)
    )


def _plan(
    artifacts: tuple[PhaseArtifact, ...], *, oracle_links: tuple[OracleLink, ...] | None = None
) -> BuildPlanBundle:
    product, architecture, strategy = artifacts
    pattern = PatternDefinition(
        pattern_id="binding",
        version="1",
        artifact_digest=_digest("binding"),
        qualification_evidence_digest=_digest("trial"),
        mechanism={"kind": "source-generator", "required_configuration": ["operation"]},
    )
    catalog = PatternCatalog(catalog_id="folds", version="1", patterns=(pattern,))
    step = BuildStep(
        step_id="bind",
        pattern_id=pattern.pattern_id,
        pattern_digest=pattern.content_digest,
        configuration={"operation": "bind"},
        intent_backreferences=tuple(
            artifact.backreference(item)
            for artifact in (product, architecture)
            for item in artifact.items
        ),
    )
    plan = BuildPlan(
        plan_id="binding-plan",
        version="1",
        run_id="run-1",
        target_digest=_digest("target"),
        construction_mode=CONSTRUCTION_REGENERATE,
        max_build_attempts=2,
        build_input_digest=_digest("input"),
        pattern_catalog_digest=catalog.content_digest,
        phase_artifact_digests={artifact.phase: artifact.content_digest for artifact in artifacts},
        steps=(step,),
        oracle_links=_links(product, strategy) if oracle_links is None else oracle_links,
    )
    return BuildPlanBundle(
        catalog=catalog,
        trusted_catalog_digest=catalog.content_digest,
        plan=plan,
        provenance=ProvenanceBundle(artifacts, (), _trust(artifacts)),
        expected_run_id=plan.run_id,
        expected_target_digest=plan.target_digest,
        expected_build_input_digest=plan.build_input_digest,
    )


def _assert_plan_counts(report: BuildPlanReport, *, links: int, covered: int) -> None:
    assert report.verified_oracle_link_count == links, report
    assert report.covered_expectation_count == covered, report
    output = report.to_dict()
    assert output["verified_oracle_link_count"] == links
    assert output["covered_expectation_count"] == covered
    assert output["ready"] is report.ready
    assert sorted(output["issues"]) == sorted(report.issues)


def _check_coverage(
    bundle: BuildPlanBundle,
    *,
    links: int,
    covered: int,
    rejected: int = 0,
    missing_implementation: IntentBackreference | None = None,
    missing_oracle: IntentBackreference | None = None,
) -> None:
    report = verify_build_plan(bundle)
    _assert_plan_counts(report, links=links, covered=covered)
    ready = rejected == 0 and missing_implementation is None and missing_oracle is None
    assert report.ready is ready, report.issues
    if ready:
        assert report.issues == ()

    mismatches = (
        "build-plan-provenance:intent-digest-mismatch:",
        "build-plan-provenance:backreference-artifact-digest-mismatch:",
    )
    assert sum(issue.startswith(mismatches) for issue in report.issues) == rejected, report.issues
    # Correct totals alone could still hide credit assigned to the wrong neighbor.
    for kind, missing in (("implementation", missing_implementation), ("oracle", missing_oracle)):
        gap = f"build-plan-{kind}-coverage-missing:"
        expected_gaps = [] if missing is None else [f"{gap}{missing.artifact_id}:{missing.item_id}"]
        assert [issue for issue in report.issues if issue.startswith(gap)] == expected_gaps


@pytest.mark.parametrize("declared", [False, True])
def test_unchanged_oracle_link_needs_a_declared_renewal(declared: bool) -> None:
    old = _reference(_fold(0, 2))
    renewed = _fold(1, 2, old) if declared else _fold(1, 2)
    bundle = _plan(_phases(renewed))
    link = replace(bundle.plan.oracle_links[0], expectation=old)
    plan = replace(bundle.plan, oracle_links=(link,))
    _check_coverage(
        replace(bundle, plan=plan),
        links=int(declared),
        covered=int(declared),
        rejected=int(not declared),
        missing_oracle=None if declared else _reference(renewed),
    )


@pytest.mark.parametrize(("cords", "credit"), [(2, 1), (3, 0)])
def test_reloading_only_the_plan_preserves_credit_for_unchanged_intent(
    cords: int, credit: int
) -> None:
    # Here the artifact retains the typed predecessor and the link is deserialized.
    held = _TypedCitation.from_dict(_reference(_fold(0, 2)).to_dict())
    product = _fold(1, cords, held)
    phases = _phases(product)
    link = OracleLink(held, _reference(phases[2]))
    bundle = _plan(phases, oracle_links=(link,))
    reloaded = BuildPlan.from_dict(bundle.plan.body())
    _check_coverage(
        replace(bundle, plan=reloaded),
        links=credit,
        covered=credit,
        rejected=1 - credit,
        missing_oracle=None if credit else _reference(product),
    )


def test_predecessor_fields_must_match_in_one_declaration() -> None:
    """Dropping any signed field would let one of these near matches renew the citation."""
    old = _reference(_fold(0, 2))
    held = _TypedCitation.from_dict(old.to_dict())
    product = _fold(
        2,
        2,
        replace(old, artifact_id="other-sheet"),
        replace(old, artifact_digest=_fold(1, 2).content_digest),
        replace(old, item_id="other-fold"),
        replace(old, intent_digest=_reference(_fold(1, 3)).intent_digest),
    )
    _check(product, {"task": held, "current": _reference(product)}, {"task"})
    phases = _phases(product)
    bundle = _plan(phases, oracle_links=(OracleLink(held, _reference(phases[2])),))
    _check_coverage(bundle, links=0, covered=0, rejected=1, missing_oracle=_reference(product))


def test_grouping_revisions_by_item_cannot_declare_an_omitted_predecessor() -> None:
    """Equal local keys cannot make a renewal transitive across two revisions."""
    first = _ItemCitation(**_reference(_fold(0, 2)).to_dict())
    second = _ItemCitation(**_reference(_fold(1, 2, first)).to_dict())
    current = _fold(2, 2, second)
    _check(current, {"first": first, "second": second}, {"first"})

    phases = _phases(current)
    link = OracleLink(first, _reference(phases[2]))
    _check_coverage(
        _plan(phases, oracle_links=(link,)),
        links=0,
        covered=0,
        rejected=1,
        missing_oracle=_reference(current),
    )


@pytest.mark.parametrize("phase", [PHASE_PRODUCT_SPECIFICATION, PHASE_ARCHITECTURE])
def test_rejected_step_citation_leaves_an_implementation_gap_with_a_current_oracle(
    phase: str,
) -> None:
    # Keep these two kinds of coverage independent. Relaxing this check would let
    # a current oracle hide a step that still implements the old requirement.
    product, architecture, strategy = _phases(_fold(0, 2))
    previous = _plan((product, architecture, strategy))
    if phase == PHASE_PRODUCT_SPECIFICATION:
        product = _fold(1, 3, _reference(product))
        missing = _reference(product)
    else:
        architecture = _change_first_item(architecture, "Use two folding jigs.")
        missing = _reference(architecture)
    bundle = _plan((product, architecture, strategy))
    _check_coverage(bundle, links=1, covered=1)

    plan = replace(bundle.plan, steps=previous.plan.steps)
    validate_document("build-plan", plan.body())
    _check_coverage(
        replace(bundle, plan=plan), links=1, covered=1, rejected=1, missing_implementation=missing
    )


def test_one_stale_reference_in_a_step_and_a_link_leaves_both_gaps() -> None:
    """Updating the phase digest alone cannot refresh either use of the old citation."""
    original = _fold(0, 2)
    previous = _plan(_phases(original)).plan
    current = _fold(1, 3, _reference(original))
    bundle = _plan(_phases(current))
    carried = replace(previous, phase_artifact_digests=bundle.plan.phase_artifact_digests)
    validate_document("build-plan", carried.body())
    _check_coverage(
        replace(bundle, plan=BuildPlan.from_dict(carried.body())),
        links=0,
        covered=0,
        rejected=2,
        missing_implementation=_reference(current),
        missing_oracle=_reference(current),
    )


@pytest.mark.parametrize("sibling", [False, True])
@pytest.mark.parametrize(
    ("change_expectation", "change_oracle"), [(True, False), (False, True), (True, True)]
)
def test_rejected_oracle_link_loses_only_its_own_credit(
    change_expectation: bool, change_oracle: bool, sibling: bool
) -> None:
    product, architecture, strategy = _phases(_fold(0, 2))
    if sibling:
        product = replace(product, items=(*product.items, IntentItem("loop", "Close the loop.")))
        strategy = replace(
            strategy, items=(*strategy.items, IntentItem("check", "Check the loop."))
        )
    previous = _links(product, strategy)
    if change_expectation:
        product = _change_first_item(product, "Bind with 3 cords.")
    if change_oracle:
        strategy = _change_first_item(strategy, "Check for 3 cords.")

    bundle = _plan((product, architecture, strategy))
    _check_coverage(bundle, links=1 + int(sibling), covered=1 + int(sibling))

    # Each stale endpoint is a rejected claim. Either one invalidates the link.
    rejected = int(change_expectation) + int(change_oracle)
    stale = replace(bundle.plan, oracle_links=(previous[0], *bundle.plan.oracle_links[1:]))
    _check_coverage(
        replace(bundle, plan=stale),
        links=int(sibling),
        covered=int(sibling),
        rejected=rejected,
        missing_oracle=_reference(product),
    )
    if sibling:
        for order in (previous, previous[::-1]):
            both_old = replace(bundle.plan, oracle_links=order)
            _check_coverage(
                replace(bundle, plan=both_old),
                links=1,
                covered=1,
                rejected=rejected,
                missing_oracle=_reference(product),
            )


def test_refreshing_just_one_digest_cannot_repair_a_task_or_link(tmp_path: Path) -> None:
    """A splice of two real references is neither the current item nor its declared predecessor."""
    old = _reference(_fold(0, 2))
    product = _fold(1, 3, old)
    current = _reference(product)
    partial = {
        "old-intent": replace(current, intent_digest=old.intent_digest),
        "old-artifact": replace(old, intent_digest=current.intent_digest),
    }
    bundle = _plan(_phases(product))
    # Success and refusal both return evidence without writing any files.
    with chdir(tmp_path):
        _check(product, {**partial, "current": current}, set(partial))
        _check_coverage(bundle, links=1, covered=1)
        for ref in partial.values():
            link = replace(bundle.plan.oracle_links[0], expectation=ref)
            plan = replace(bundle.plan, oracle_links=(link,))
            _check_coverage(
                replace(bundle, plan=plan), links=0, covered=0, rejected=1, missing_oracle=current
            )
    assert not list(tmp_path.iterdir())


def test_rejected_link_cannot_erase_or_inflate_coverage_of_a_shared_expectation() -> None:
    # At the return to two cords, the first and current citations refer to the
    # same expectation. They still support two distinct oracle links.
    first = _reference(_fold(0, 2))
    middle = _reference(_fold(1, 3, first))
    product = _fold(2, 2, middle, first)
    current = _reference(product)
    _, architecture, strategy = _phases(product)
    strategy = replace(
        strategy,
        items=(
            *strategy.items,
            IntentItem("length", "Check the length of each cord."),
            IntentItem("tension", "Check the tension of each cord."),
        ),
    )
    count, length, tension = (strategy.backreference(item) for item in strategy.items)
    links = (OracleLink(first, count), OracleLink(current, length), OracleLink(current, tension))
    bundle = _plan((product, architecture, strategy), oracle_links=links)
    validate_document("build-plan", bundle.plan.body())
    _check_coverage(bundle, links=3, covered=1)

    # Only the middle link goes stale. The current link follows it, so stopping
    # at the first failure would lose valid coverage too.
    stale = (links[0], OracleLink(middle, length), links[2])
    plan = replace(bundle.plan, oracle_links=stale)
    _check_coverage(replace(bundle, plan=plan), links=2, covered=1, rejected=1)


@pytest.mark.parametrize("stale_step", [False, True])
def test_equal_item_citations_cannot_share_step_and_link_credit(stale_step: bool) -> None:
    """A current step cannot lend its resolution to a rejected link, or vice versa."""
    old = _ItemCitation(**_reference(_fold(0, 2)).to_dict())
    phases = _phases(_fold(1, 3, old))
    product, architecture, strategy = phases
    current = _ItemCitation(**_reference(product).to_dict())
    step_ref, link_ref = (old, current) if stale_step else (current, old)
    bundle = _plan(phases, oracle_links=(OracleLink(link_ref, _reference(strategy)),))
    step = replace(bundle.plan.steps[0], intent_backreferences=(step_ref, _reference(architecture)))
    plan = replace(bundle.plan, steps=(step,))

    _check_coverage(
        replace(bundle, plan=plan),
        links=int(stale_step),
        covered=int(stale_step),
        rejected=1,
        missing_implementation=current if stale_step else None,
        missing_oracle=None if stale_step else current,
    )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("citation_type", [_ItemCitation, _AnnotatedCitation])
def test_stale_oracle_cannot_borrow_a_neighboring_resolution_in_either_order(
    citation_type: type[IntentBackreference], reverse: bool
) -> None:
    """The two links cite different revisions of one oracle for distinct expectations."""
    product, architecture, strategy = _phases(_fold(0, 2))
    product = replace(product, items=(*product.items, IntentItem("loop", "Close the loop.")))
    fold, loop = (product.backreference(item) for item in product.items)
    old = citation_type(**_reference(strategy).to_dict())
    strategy = _change_first_item(strategy, "Count only the cords inside the loop.")
    current = citation_type(**_reference(strategy).to_dict())
    links = (OracleLink(fold, old), OracleLink(loop, current))
    bundle = _plan(
        (product, architecture, strategy), oracle_links=links[::-1] if reverse else links
    )

    _check_coverage(bundle, links=1, covered=1, rejected=1, missing_oracle=fold)


@pytest.mark.parametrize("dictionary", [False, True])
@pytest.mark.parametrize("cords", [2, 3])
def test_annotated_artifacts_preserve_renewed_and_refreshed_coverage(
    cords: int, dictionary: bool
) -> None:
    """Both stored and in-memory plans retain credit when artifacts annotate citations."""
    old = _reference(_fold(0, 2))
    annotated = tuple(
        _annotated(phase, {"sheet": phase.phase} if dictionary else phase.phase)
        for phase in _phases(_fold(1, cords, old))
    )
    expectation = old if cords == 2 else _reference(annotated[0])
    link = OracleLink(expectation, _reference(annotated[2]))
    bundle = _plan(annotated, oracle_links=(link,))

    _check_coverage(bundle, links=1, covered=1)
    stored = BuildPlan.from_dict(bundle.plan.body())
    _check_coverage(replace(bundle, plan=stored), links=1, covered=1)


@pytest.mark.parametrize("dictionary", [False, True])
def test_duplicate_renewals_count_once_regardless_of_local_notes(dictionary: bool) -> None:
    """Two declared predecessors renew to one expectation paired with one oracle."""
    first = _reference(_fold(0, 2))
    second = _reference(_fold(1, 2, first))
    product, architecture, strategy = _phases(_fold(2, 2, first, second))
    oracle = _reference(strategy)
    # Two renewals must have the same disposition as repeating the current link.
    current = OracleLink(_reference(product), oracle)
    plain = verify_build_plan(
        _plan((product, architecture, strategy), oracle_links=(current, current))
    )
    _assert_plan_counts(plain, links=1, covered=1)

    def copy_of(ref: IntentBackreference, label: str) -> OracleLink:
        note = {"copy": label} if dictionary else label
        return OracleLink(
            _AnnotatedCitation(**ref.to_dict(), note=note),
            _AnnotatedCitation(**oracle.to_dict(), note=note),
        )

    copies = (copy_of(first, "left"), copy_of(second, "right"))
    marked = _annotated(product, {"copy": "active"} if dictionary else "active")
    for source in (product, marked):
        bundle = _plan((source, architecture, strategy), oracle_links=copies)
        report = verify_build_plan(bundle)
        _assert_plan_counts(report, links=1, covered=1)
        assert report.ready is plain.ready
        assert sorted(report.issues) == sorted(plain.issues)


def test_resolved_citations_in_the_wrong_phase_cannot_earn_link_credit() -> None:
    """Even identical item IDs and statements cannot substitute for the right phase."""
    item = IntentItem("fold", "Bind with 2 cords.")
    phases = (
        _artifact(PHASE_PRODUCT_SPECIFICATION, item),
        _artifact(PHASE_ARCHITECTURE, item),
        _artifact(PHASE_OPERATIONAL_MATURITY, item),
    )
    product, architecture, strategy = map(_reference, phases)
    _check_coverage(_plan(phases), links=1, covered=1)

    # Product and architecture are upstream. Only the strategy supplies oracles.
    for link in (
        OracleLink(strategy, strategy),
        OracleLink(product, architecture),
        OracleLink(product, product),
    ):
        _check_coverage(
            _plan(phases, oracle_links=(link,)), links=0, covered=0, missing_oracle=product
        )
