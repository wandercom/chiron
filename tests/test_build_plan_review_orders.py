"""U-chiron-3564-1 regression for offline review of generation evidence.

verify_build_plan owns content identity. Only declaration order may change in
the three reproductions. Each source and its cited lines have independent byte
identities, even when the rendered plan and catalog stay the same.

The round-three regression also covers values near the JSON processing limit.
Review must accept generation-ready evidence and refuse excessive nesting with
the public review error.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from random import Random
from typing import Any

import pytest

from factory_core.build_plan import (
    BuildPlan,
    BuildPlanBundle,
    BuildPlanReport,
    BuildStep,
    OracleLink,
    PatternCatalog,
    PatternDefinition,
    verify_build_plan,
)
from factory_core.manifest import digest_bytes, digest_obj
from factory_core.provenance import (
    PHASE_ARCHITECTURE,
    PHASE_OPERATIONAL_MATURITY,
    PHASE_PRODUCT_SPECIFICATION,
    IntentItem,
    PhaseArtifact,
    ProvenanceBundle,
)
from factory_runtime.adversarial_review import (
    REQUIRED_COMPLETENESS_CHECKS,
    REQUIRED_REVIEW_DIMENSIONS,
    AdversarialReviewError,
    VerifiedAdversarialReview,
    build_review_authority_context,
    build_validator_review_subject,
    canonical_document_bytes,
    verify_validator_adversarial_review,
)
from factory_runtime.schema import validate_document
from factory_runtime.snapshot import tree_digest
from tests.conftest import EMPTY_GIT_TREE_SHA1

Document = dict[str, Any]
PLAN = "build-plan"
CATALOG = "pattern-catalog"
ORDERS = ((PLAN, "steps"), (CATALOG, "patterns"), (PLAN, "oracle_links"))
NESTED_FIELDS = ((PLAN, "steps", "configuration"), (CATALOG, "patterns", "mechanism"))
PARTS = ("antenna,+!", "wing:[?]")
LEAF = "inner:[!],+?"
RUN = "parts-1"
REVIEWER = "validator"
TARGET = digest_obj("parts")
STATE = digest_obj("empty baseline")
COMMIT = "a" * 40


def _phase(phase: str, parts: tuple[str, ...], verb: str) -> PhaseArtifact:
    return PhaseArtifact(
        artifact_id=phase,
        phase=phase,
        version="1",
        source_digest=digest_obj([phase, parts]),
        human_ratifier="approver",
        validator_ratifier=REVIEWER,
        items=tuple(IntentItem(part, f"{verb} {part} literally.") for part in parts),
    )


def _build_input(phases: tuple[PhaseArtifact, ...]) -> Document:
    return {
        "schema_version": "factory-build-input/1",
        "run_id": RUN,
        "target_digest": TARGET,
        "phase_artifacts": [artifact.body() for artifact in phases],
    }


def _batch(parts: tuple[str, ...]) -> BuildPlanBundle:
    # Sorting steps by pattern or links by oracle must not accidentally give
    # the same order as sorting by step or expectation.
    labels = tuple(f"{len(parts) - i}:{part}" for i, part in enumerate(parts))
    product = _phase(PHASE_PRODUCT_SPECIFICATION, parts, "Return")
    architecture = _phase(PHASE_ARCHITECTURE, ("parts.py",), "Use")
    operations = _phase(PHASE_OPERATIONAL_MATURITY, labels, "Check")
    phases = (product, architecture, operations)
    patterns = tuple(
        PatternDefinition(
            pattern_id=f"part-{label}",
            version="1",
            artifact_digest=digest_obj(["artifact", part]),
            qualification_evidence_digest=digest_obj(["qualified", part]),
            mechanism={"kind": "literal", "optional": [["z:[]", "a,+!"], [part]]},
        )
        for part, label in zip(parts, labels, strict=True)
    )
    catalog = PatternCatalog("parts", "1", patterns)
    boundary = architecture.backreference(architecture.items[0])
    expectations = tuple(product.backreference(item) for item in product.items)
    phase_digests = {artifact.phase: artifact.content_digest for artifact in phases}
    input_digest = digest_obj(_build_input(phases))
    plan = BuildPlan(
        plan_id="assemble",
        version="1",
        run_id=RUN,
        target_digest=TARGET,
        construction_mode="regenerate",
        max_build_attempts=1,
        build_input_digest=input_digest,
        pattern_catalog_digest=catalog.content_digest,
        phase_artifact_digests=phase_digests,
        steps=tuple(
            BuildStep(
                step_id=part,
                pattern_id=pattern.pattern_id,
                pattern_digest=pattern.content_digest,
                configuration={"optional": [["z:?", "a,[!]"], [part]]},
                intent_backreferences=(expectation, boundary),
            )
            for part, pattern, expectation in zip(parts, patterns, expectations, strict=True)
        ),
        oracle_links=tuple(
            OracleLink(expectation, operations.backreference(item))
            for expectation, item in zip(expectations, operations.items, strict=True)
        ),
    )
    return BuildPlanBundle(
        catalog=catalog,
        trusted_catalog_digest=catalog.content_digest,
        plan=plan,
        provenance=ProvenanceBundle(
            artifacts=phases, claims=(), trusted_artifact_digests=phase_digests
        ),
        expected_run_id=RUN,
        expected_target_digest=TARGET,
        expected_build_input_digest=input_digest,
    )


def _verified(bundle: BuildPlanBundle) -> BuildPlanReport:
    report = verify_build_plan(bundle)
    assert report.ready is True, report.issues
    assert report.plan_digest == digest_obj(bundle.plan.body())
    assert report.catalog_digest == digest_obj(bundle.catalog.body())
    assert sorted(report.verified_step_ids) == sorted(step.step_id for step in bundle.plan.steps)
    assert report.verified_oracle_link_count == len(bundle.plan.oracle_links)
    return report


def _documents(bundle: BuildPlanBundle) -> dict[str, Document]:
    return {PLAN: bundle.plan.body(), CATALOG: bundle.catalog.body()}


def _reload(batch: BuildPlanBundle, documents: dict[str, Document]) -> BuildPlanBundle:
    for name, document in documents.items():
        validate_document(name, document)
    return replace(
        batch,
        plan=BuildPlan.from_dict(documents[PLAN]),
        catalog=PatternCatalog.from_dict(documents[CATALOG]),
    )


def _assert_same_content(batch: BuildPlanBundle, variant: BuildPlanBundle) -> None:
    assert _documents(variant) == _documents(batch)
    actual = _verified(variant)
    expected = _verified(batch)
    assert actual.plan_digest == expected.plan_digest
    assert actual.catalog_digest == expected.catalog_digest


def _source(document: Document) -> bytes:
    # Keep separate lines for citations without quadratic padding at depth 495.
    return (json.dumps(document, indent=0) + "\n").encode()


def _citation(source: str, path: str, data: bytes) -> Document:
    # Exclude the outer braces so a whole-file digest cannot stand in for the excerpt.
    lines = data.splitlines(keepends=True)
    start, end = (2, len(lines) - 1) if source in (PLAN, CATALOG) else (1, len(lines))
    return {
        "source": source,
        "path": path,
        "start_line": start,
        "end_line": end,
        "excerpt_digest": digest_bytes(b"".join(lines[start - 1 : end])),
    }


@dataclass
class Review:
    root: Path
    subject: Document
    report: Document
    observations: Document

    def bind(self, documents: dict[str, Document]) -> None:
        """Refresh only source addresses and evidence, leaving verified content fixed."""
        for name, document in documents.items():
            self.bind_source(name, _source(document))

    def bind_source(self, name: str, data: bytes) -> None:
        path = self.root / f"{name}.json"
        path.write_bytes(data)
        self.subject["artifacts"][name + "-source"] = digest_bytes(data)
        self.citation(name).update(_citation(name, path.name, data))

    def citation(self, name: str) -> Document:
        return next(c for c in self.report["completeness"]["evidence"] if c["source"] == name)

    def verify(self) -> VerifiedAdversarialReview:
        # Even a deliberately wrong artifact address must have a matching report.
        return verify_validator_adversarial_review(
            {**self.report, "subject_digest": digest_obj(self.subject)},
            subject=self.subject,
            reviewer_identity=REVIEWER,
            acceptance_observations=self.observations,
            implementation_root=self.root / "implementation",
            tests_root=self.root / "tests",
            build_input_path=self.root / "build-input.json",
            pattern_catalog_path=self.root / "pattern-catalog.json",
            build_plan_path=self.root / "build-plan.json",
            acceptance_catalog_path=self.root / "acceptance-obligation-catalog.json",
            acceptance_observations_path=self.root / "acceptance-obligation-observations.json",
        )

    def assert_clean(self) -> None:
        subject_digest = digest_obj(self.subject)
        report_digest = digest_obj({**self.report, "subject_digest": subject_digest})
        observations = canonical_document_bytes(self.observations)
        verified = self.verify()
        assert verified.verdict == "CLEAN_QUALIFIED"
        assert verified.passed is True
        assert verified.subject_digest == subject_digest == digest_obj(verified.subject)
        assert verified.report_digest == report_digest == digest_obj(verified.report)
        assert verified.acceptance_observations_bytes == observations
        for name in (PLAN, CATALOG):
            data = (self.root / f"{name}.json").read_bytes()
            assert verified.subject["artifacts"][name + "-source"] == digest_bytes(data)
            citation = _citation(name, f"{name}.json", data)
            assert citation in verified.report["completeness"]["evidence"]


@pytest.fixture
def batch() -> BuildPlanBundle:
    return _batch(PARTS)


def test_sorted_control(tmp_path: Path, batch: BuildPlanBundle) -> None:
    """The schema-valid batch with literal IDs must qualify with both oracles intact."""
    documents = _documents(batch)
    links = documents[PLAN]["oracle_links"]
    assert tuple(step["step_id"] for step in documents[PLAN]["steps"]) == PARTS
    assert tuple(link["expectation"]["item_id"] for link in links) == PARTS
    assert [entry["pattern_id"] for entry in documents[CATALOG]["patterns"]] == sorted(
        pattern.pattern_id for pattern in batch.catalog.patterns
    )
    _assert_same_content(batch, _reload(batch, documents))
    _review(tmp_path, batch).assert_clean()


@pytest.mark.parametrize(("name", "field"), ORDERS)
def test_reversing_one_declaration_order_preserves_review(
    tmp_path: Path, batch: BuildPlanBundle, name: str, field: str
) -> None:
    """Rejecting any one permutation despite fresh source and excerpt bindings is the bug."""
    review = _review(tmp_path, batch)
    review.assert_clean()
    artifacts = review.subject["artifacts"]
    source = name + "-source"
    previous = artifacts[source]
    old_excerpt = review.citation(name)["excerpt_digest"]
    documents = _documents(batch)
    documents[name][field].reverse()
    _assert_same_content(batch, _reload(batch, documents))
    review.bind({name: documents[name]})
    current = artifacts[source]
    assert current != previous
    assert review.citation(name)["excerpt_digest"] != old_excerpt
    review.assert_clean()

    # Canonical equivalence must never make the old proof valid for the new order.
    artifacts[source] = previous
    with pytest.raises(AdversarialReviewError, match="bytes"):
        review.verify()
    artifacts[source] = current
    review.citation(name)["excerpt_digest"] = old_excerpt
    with pytest.raises(AdversarialReviewError, match="excerpt"):
        review.verify()


@pytest.mark.parametrize("name", [PLAN, CATALOG])
def test_uncited_whitespace_still_changes_source_identity(
    tmp_path: Path, batch: BuildPlanBundle, name: str
) -> None:
    """A matching excerpt and JSON value cannot excuse stale bytes outside the citation."""
    review = _review(tmp_path, batch)
    review.assert_clean()
    path = tmp_path / f"{name}.json"
    changed = b" " + path.read_bytes()
    path.write_bytes(changed)
    assert _citation(name, path.name, changed) == review.citation(name)
    with pytest.raises(AdversarialReviewError, match="bytes"):
        review.verify()
    review.subject["artifacts"][name + "-source"] = digest_bytes(changed)
    review.assert_clean()


@pytest.mark.parametrize("name", [PLAN, CATALOG])
@pytest.mark.parametrize("error", ["whole-file", "shifted-range"])
def test_citation_must_match_the_exact_lines(
    tmp_path: Path, batch: BuildPlanBundle, name: str, error: str
) -> None:
    """A correct file address cannot validate the wrong excerpt or line range."""
    review = _review(tmp_path, batch)
    review.assert_clean()
    citation = review.citation(name)
    if error == "whole-file":
        citation["excerpt_digest"] = review.subject["artifacts"][name + "-source"]
    else:
        citation["start_line"] += 1
    with pytest.raises(AdversarialReviewError, match="excerpt"):
        review.verify()


@pytest.mark.parametrize("name", [PLAN, CATALOG])
@pytest.mark.parametrize("identity", ["unrelated", "source-bytes"])
def test_wrong_content_digest(
    tmp_path: Path, batch: BuildPlanBundle, name: str, identity: str
) -> None:
    """Neither another document's digest nor the exact source digest identifies the body."""
    review = _review(tmp_path, batch)
    review.assert_clean()
    artifacts = review.subject["artifacts"]
    wrong = artifacts[name + "-source"] if identity == "source-bytes" else digest_obj("other")
    assert wrong != artifacts[name]
    artifacts[name] = wrong
    with pytest.raises(AdversarialReviewError, match="content"):
        review.verify()


@pytest.mark.parametrize(("name", "field"), ORDERS)
def test_source_order_digest_is_not_an_alternate_content_identity(
    tmp_path: Path, batch: BuildPlanBundle, name: str, field: str
) -> None:
    """Accepting either raw or canonical JSON would give one valid artifact two identities."""
    review = _review(tmp_path, batch)
    documents = _documents(batch)
    documents[name][field].reverse()
    _assert_same_content(batch, _reload(batch, documents))
    review.bind({name: documents[name]})
    raw_digest = digest_obj(documents[name])
    assert raw_digest != review.subject["artifacts"][name]
    review.subject["artifacts"][name] = raw_digest
    with pytest.raises(AdversarialReviewError, match="content"):
        review.verify()


def _assert_content_change(
    root: Path, batch: BuildPlanBundle, documents: dict[str, Document], name: str
) -> None:
    """Only the newly verified content identity can qualify the edited source."""
    review = _review(root, batch)
    review.assert_clean()
    review.bind({name: documents[name]})
    with pytest.raises(AdversarialReviewError, match="content"):
        review.verify()

    # A changed mechanism also changes the pattern and catalog addresses in the plan.
    if name == CATALOG:
        catalog = PatternCatalog.from_dict(documents[CATALOG])
        digests = {p.pattern_id: p.content_digest for p in catalog.patterns}
        documents[PLAN]["pattern_catalog_digest"] = catalog.content_digest
        for step in documents[PLAN]["steps"]:
            step["pattern_digest"] = digests[step["pattern_id"]]
        batch = replace(batch, trusted_catalog_digest=catalog.content_digest)
    changed = _verified(_reload(batch, documents))
    identities = {PLAN: changed.plan_digest, CATALOG: changed.catalog_digest}
    assert identities[name] != review.subject["artifacts"][name]
    review.subject["artifacts"].update(identities)
    review.bind(documents)
    review.assert_clean()


@pytest.mark.parametrize(("name", "field", "settings"), NESTED_FIELDS)
@pytest.mark.parametrize("edit", ["literal", "inner-order"])
def test_nested_lists_remain_content(
    tmp_path: Path, batch: BuildPlanBundle, name: str, field: str, settings: str, edit: str
) -> None:
    """Dropping optional values or sorting nested lists would hide these edits."""
    documents = _documents(batch)
    values = documents[name][field][0][settings]["optional"][0]
    if edit == "literal":
        values[1] += "?"
    else:
        values.reverse()
    _assert_content_change(tmp_path, batch, documents, name)


def _nested_batch(name: str, depth: int) -> BuildPlanBundle:
    """Change one value and carry the pattern and catalog identities into the plan."""
    value: Any = LEAF
    for _ in range(depth):
        value = [value]
    batch = _batch(PARTS)
    first, second = batch.plan.steps
    catalog = batch.catalog
    if name == PLAN:
        first = replace(first, configuration={**first.configuration, "layers": value})
    else:
        pattern, other = catalog.patterns
        pattern = replace(pattern, mechanism={**pattern.mechanism, "layers": value})
        catalog = replace(catalog, patterns=(pattern, other))
        first = replace(first, pattern_digest=pattern.content_digest)
    plan = replace(
        batch.plan, steps=(first, second), pattern_catalog_digest=catalog.content_digest
    )
    return replace(batch, plan=plan, catalog=catalog, trusted_catalog_digest=catalog.content_digest)


def _deep_review(root: Path, name: str, depth: int) -> Review:
    # Pytest's call stack can exhaust the model constructor's recursion budget
    # at 495. Prepare evidence at script depth with the default recursion limit.
    script = Path(__file__).resolve()
    result = subprocess.run(
        [sys.executable, "-B", "-P", str(script), name, str(depth)],
        cwd=root,
        env={"PATH": os.defpath, "PYTHONPATH": str(script.parents[1])},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    return Review(root, **json.loads(result.stdout))


@pytest.mark.parametrize(("name", "field", "settings"), NESTED_FIELDS)
@pytest.mark.parametrize("depth", [494, 495])
@pytest.mark.parametrize("reverse", [False, True], ids=["sorted", "reversed"])
def test_deep_values_qualify_and_bind_the_innermost_literal(
    tmp_path: Path, name: str, field: str, settings: str, depth: int, reverse: bool
) -> None:
    """Rejecting a ready input or overlooking one edited leaf breaks the depth contract."""
    review = _deep_review(tmp_path, name, depth)
    document = json.loads((tmp_path / f"{name}.json").read_bytes())
    if reverse:
        document[field].reverse()
        review.bind({name: document})
    review.assert_clean()

    (layers,) = (
        entry[settings]["layers"] for entry in document[field] if "layers" in entry[settings]
    )
    for _ in range(depth - 1):
        (layers,) = layers
    assert layers == [LEAF]
    layers[0] += "!"
    review.bind({name: document})
    with pytest.raises(AdversarialReviewError, match="content"):
        review.verify()


def _wrap_leaf(data: bytes, depth: int) -> bytes:
    """Construct balanced JSON without requiring the fixture to parse it."""
    literal = json.dumps(LEAF).encode()
    assert data.count(literal) == 1
    return data.replace(literal, b"[" * depth + literal + b"]" * depth)


def _wrapped_digest(document: Document, depth: int) -> str:
    # The control is already in generation order. Adding arrays around a single
    # literal leaves every other byte of its compact, sorted-key rendering intact.
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    assert digest_bytes(canonical) == digest_obj(document)
    return digest_bytes(_wrap_leaf(canonical, depth))


def _bind_wrapped_leaf(review: Review, batch: BuildPlanBundle, name: str, depth: int) -> None:
    documents = _documents(batch)
    artifacts = review.subject["artifacts"]
    artifacts[name] = _wrapped_digest(documents[name], depth)
    review.bind_source(name, _wrap_leaf(_source(documents[name]), depth))

    # Keep the plan's references current so a stale binding cannot explain refusal.
    if name == CATALOG:
        plan = documents[PLAN]
        pattern = next(p for p in documents[CATALOG]["patterns"] if "layers" in p["mechanism"])
        step = next(s for s in plan["steps"] if s["pattern_id"] == pattern["pattern_id"])
        step["pattern_digest"] = _wrapped_digest(pattern, depth)
        plan["pattern_catalog_digest"] = artifacts[CATALOG]
        artifacts[PLAN] = digest_obj(plan)
        review.bind({PLAN: plan})


@pytest.mark.parametrize("name", [PLAN, CATALOG])
@pytest.mark.parametrize("depth", [2048, 16384])
def test_excessive_nesting_raises_review_error(tmp_path: Path, name: str, depth: int) -> None:
    """Neither processing a decoded value nor decoding the source may leak RecursionError."""
    batch = _nested_batch(name, 0)
    review = _review(tmp_path, batch)
    # Check the byte-level construction against generation at a processable depth.
    _bind_wrapped_leaf(review, batch, name, 1)
    control = _verified(_nested_batch(name, 1))
    assert review.subject["artifacts"][PLAN] == control.plan_digest
    assert review.subject["artifacts"][CATALOG] == control.catalog_digest
    review.assert_clean()

    _bind_wrapped_leaf(review, batch, name, depth)
    try:
        with pytest.raises(AdversarialReviewError):
            review.verify()
    except RecursionError as error:
        # Keep the failing input visible without formatting a thousand frames.
        raise AssertionError(f"{name} at depth {depth} leaked {error!r}") from None


def test_changing_oracle_pairings_changes_plan_identity(
    tmp_path: Path, batch: BuildPlanBundle
) -> None:
    """Sorting expectations and oracles separately would erase who checks what."""
    documents = _documents(batch)
    first, second = documents[PLAN]["oracle_links"]
    first["oracle"], second["oracle"] = second["oracle"], first["oracle"]
    _assert_content_change(tmp_path, batch, documents, PLAN)


@pytest.mark.parametrize(("name", "field"), ORDERS)
def test_incomplete_source_cannot_claim_verified_content(
    tmp_path: Path, batch: BuildPlanBundle, name: str, field: str
) -> None:
    """Reordering an array cannot excuse losing a required part of the document."""
    review = _review(tmp_path, batch)
    review.assert_clean()
    partial = _documents(batch)[name]
    del partial["schema_version"]
    partial[field].reverse()
    review.bind({name: partial})
    with pytest.raises(AdversarialReviewError):
        review.verify()


def _staged(batch: BuildPlanBundle, order: list[int]) -> dict[str, Document]:
    """Insert matching declarations one at a time, reloading between stages."""
    catalog = replace(batch.catalog, patterns=())
    plan = replace(batch.plan, steps=(), oracle_links=())
    for index in order:
        catalog = replace(catalog, patterns=(*catalog.patterns, batch.catalog.patterns[index]))
        plan = replace(
            plan,
            pattern_catalog_digest=catalog.content_digest,
            steps=(*plan.steps, batch.plan.steps[index]),
            oracle_links=(*plan.oracle_links, batch.plan.oracle_links[index]),
        )
        if index != order[-1]:
            catalog = PatternCatalog.from_dict(catalog.body())
            plan = BuildPlan.from_dict(plan.body())

    staged = replace(batch, catalog=catalog, plan=plan)
    _assert_same_content(batch, staged)
    # Preserve the last insertion order in the source, before canonical rendering.
    documents = _documents(staged)
    documents[CATALOG]["patterns"] = [pattern.body() for pattern in catalog.patterns]
    documents[PLAN]["steps"] = [step.to_dict() for step in plan.steps]
    documents[PLAN]["oracle_links"] = [link.to_dict() for link in plan.oracle_links]
    return documents


@pytest.mark.parametrize("seed", range(10))
def test_staged_and_batch_review_orders(tmp_path: Path, seed: int) -> None:
    """A later insertion, independent move or dictionary reload must preserve qualification."""
    rng = Random(seed)
    parts = (*PARTS, f"tail.*({seed})", f"fin+[{seed}]")
    batch = _batch(parts)
    review = _review(tmp_path, batch)
    review.assert_clean()
    errors = []
    for action in range(50):
        # Each group stages the batch, moves one member of each list, then reloads.
        turn = action % 5
        if turn == 0:
            documents = _staged(batch, rng.sample(range(len(parts)), len(parts)))
            moves = rng.sample(ORDERS, len(ORDERS))
        elif turn == 4:
            documents = _documents(_reload(batch, documents))
        else:
            name, field = moves.pop()
            entries = documents[name][field]
            old, new = rng.sample(range(len(entries)), 2)
            entries.insert(new, entries.pop(old))
        _assert_same_content(batch, _reload(batch, documents))
        review.bind(documents)
        try:
            review.assert_clean()
        except AdversarialReviewError as error:
            # Run every action on the unfixed base and report the rejected orders by seed.
            errors.append((action, str(error)))
    if errors:
        first, reason = errors[0]
        pytest.fail(f"Seed {seed} rejected {len(errors)} orders. Action {first} raised {reason}")


def _baseline(candidate: str, implementation: bytes) -> tuple[Document, Document]:
    """Embed an empty tree and one addition so review needs no repository or processes."""
    origin = {"resolved_commit": COMMIT, "resolved_tree": EMPTY_GIT_TREE_SHA1, "subpath": ""}
    snapshot = {
        **origin,
        "schema_version": "factory-base-source-snapshot/1",
        "hash_algorithm": "sha1",
        "files": [],
    }
    snapshot["snapshot_digest"] = digest_obj(snapshot)
    changes = {
        **origin,
        "schema_version": "factory-candidate-change-set/1",
        "construction_mode": "regenerate",
        "baseline_snapshot_digest": snapshot["snapshot_digest"],
        "candidate_digest": candidate,
        "changed_path_digest": digest_obj(["parts.py"]),
        "changes": [
            {
                "path": "parts.py",
                "kind": "added",
                "old_type": None,
                "new_type": "file",
                "old_mode": None,
                "new_mode": 0o644,
                "old_digest": None,
                "new_digest": digest_bytes(implementation),
            }
        ],
    }
    changes["change_set_digest"] = digest_obj(changes)
    return snapshot, changes


def _authority() -> tuple[bytes, Document]:
    request_text = "Return the literal names of every requested part."
    request = {
        "schema_version": "factory-execution-request/1",
        "request_id": "literal-parts",
        "repository_id": "parts",
        "run_id": RUN,
        "generation": 1,
        "target_manifest_digest": TARGET,
        "target_state_digest": STATE,
        "resolved_commit": COMMIT,
        "proposed_by": "approver",
        "verbatim_request": request_text,
        "verbatim_request_digest": digest_bytes(request_text.encode()),
        "requested_outcome": "All punctuation in part names is preserved.",
        "surfaces": [
            {
                "surface_id": "parts",
                "proposed_criticality": "critical",
                "reason": "Callers rely on exact names.",
            }
        ],
        "created_at": 1,
    }
    checkpoint = {"execution_request_digest": digest_obj(request)}
    raw = canonical_document_bytes(checkpoint)
    config = b'{"literal":true}\n'
    authority = build_review_authority_context(
        resume_checkpoint_digest=digest_obj(checkpoint),
        resume_checkpoint_source_digest=digest_bytes(raw),
        resume_checkpoint_bytes=raw,
        configuration_sources={"parts": config},
        expected_configuration_digests={"parts": digest_bytes(config)},
        changed_existing_tests=(),
        test_change_artifacts={},
        test_change_sources={},
    )
    return canonical_document_bytes(request), authority


def _acceptance(batch: BuildPlanBundle, execution: Document, assertion: Document) -> Document:
    """Cover every literal part with the same recorded assertion."""
    obligation = {
        "obligation_id": "literal-parts",
        "verifier_id": "validator-test-execution-v1",
        "criterion": "The function returns every part with punctuation intact.",
        "intent_backreferences": [
            link.to_dict()["expectation"] for link in batch.plan.oracle_links
        ],
        "required_evidence_ids": ["candidate", "acceptance-tests"],
        "test_assertions": [assertion],
    }
    return {
        "schema_version": "factory-acceptance-obligation-catalog/1",
        "catalog_id": "literal-parts",
        "version": "1",
        "run_id": RUN,
        "generation": 1,
        "target_state_digest": STATE,
        "phase_artifact_digests": dict(batch.plan.phase_artifact_digests),
        "human_ratifier": "approver",
        "validator_ratifier": REVIEWER,
        "max_review_rounds": 1,
        "triggers": [
            {
                "trigger_id": "check-parts",
                "from_state": "validating",
                "to_state": "preview",
                **execution,
                "obligations": [obligation],
            }
        ],
    }


def _author_files(root: Path, parts: tuple[str, ...]) -> tuple[bytes, bytes]:
    implementation = f"def parts():\n    return {parts!r}\n".encode()
    tests = f"from parts import parts\nassert parts() == {parts!r}\n".encode()
    (root / "implementation").mkdir()
    (root / "tests").mkdir()
    candidate_path = root / "implementation" / "parts.py"
    candidate_path.write_bytes(implementation)
    candidate_path.chmod(0o644)
    (root / "tests" / "test_parts.py").write_bytes(tests)
    return implementation, tests


def _review(root: Path, batch: BuildPlanBundle) -> Review:
    """Make the surrounding evidence once per test, with no build or execution."""
    checked = _verified(batch)
    implementation, tests = _author_files(root, checked.verified_step_ids)
    candidate = tree_digest(root / "implementation")
    acceptance_tests = tree_digest(root / "tests")
    snapshot, changes = _baseline(candidate, implementation)
    request, authority = _authority()
    build_input = _build_input(batch.provenance.artifacts)
    input_bytes = json.dumps(build_input, sort_keys=True, separators=(",", ":")).encode()
    catalog_bytes = _source(batch.catalog.body())
    plan_bytes = _source(batch.plan.body())
    execution = {
        "command_digest": digest_obj("check parts"),
        "configuration_digest": digest_obj("literal names"),
        "environment_digest": digest_obj("offline"),
    }
    assertion = {"test_id": "parts", "assertion_digest": digest_bytes(tests)}
    acceptance = _acceptance(batch, execution, assertion)
    validate_document("acceptance-obligation-catalog", acceptance)
    acceptance_bytes = canonical_document_bytes(acceptance)
    subject = build_validator_review_subject(
        run_id=RUN,
        generation=1,
        target_digest=TARGET,
        target_state_digest=STATE,
        resolved_commit=COMMIT,
        resolved_tree=EMPTY_GIT_TREE_SHA1,
        reviewer_identity=REVIEWER,
        base_source_snapshot=snapshot,
        candidate_change_set=changes,
        authority_context=authority,
        execution_request_bytes=request,
        build_input=build_input,
        build_input_digest=digest_obj(build_input),
        pattern_catalog_digest=checked.catalog_digest,
        pattern_catalog_source_digest=digest_bytes(catalog_bytes),
        build_plan_digest=checked.plan_digest,
        build_plan_source_digest=digest_bytes(plan_bytes),
        phase_artifact_digests=checked.phase_artifact_digests,
        acceptance_obligation_catalog_digest=digest_obj(acceptance),
        acceptance_obligation_catalog_source_digest=digest_bytes(acceptance_bytes),
        candidate_digest=candidate,
        acceptance_tests_digest=acceptance_tests,
        coder_output_snapshot_digest=digest_obj(["coder", candidate]),
        tester_output_snapshot_digest=digest_obj(["tester", acceptance_tests]),
        **execution,
    )
    assert subject["artifacts"][PLAN] == checked.plan_digest
    assert subject["artifacts"][CATALOG] == checked.catalog_digest
    result = {**assertion, "output_digest": digest_obj("all literal names match")}
    observed = {
        "obligation_id": "literal-parts",
        "verifier_id": "validator-test-execution-v1",
        "effect_digest": digest_obj(result),
    }
    observations = {
        "schema_version": "factory-acceptance-obligation-observations/1",
        "run_id": RUN,
        "generation": 1,
        "catalog_digest": digest_obj(acceptance),
        "trigger_id": "check-parts",
        "candidate_digest": candidate,
        "acceptance_tests_digest": acceptance_tests,
        **execution,
        "started_at": 1,
        "finished_at": 2,
        "results": [
            {
                **observed,
                "passed": True,
                "evidence_digests": {"candidate": candidate, "acceptance-tests": acceptance_tests},
                "test_results": [{**result, "exit_status": 0}],
            }
        ],
    }
    observations_bytes = canonical_document_bytes(observations)
    (root / "build-input.json").write_bytes(input_bytes)
    (root / "pattern-catalog.json").write_bytes(catalog_bytes)
    (root / "build-plan.json").write_bytes(plan_bytes)
    (root / "acceptance-obligation-catalog.json").write_bytes(acceptance_bytes)
    (root / "acceptance-obligation-observations.json").write_bytes(observations_bytes)
    sources = {
        "implementation": ("parts.py", implementation),
        "acceptance-tests": ("test_parts.py", tests),
        "operator-intent": ("execution-request.json", request),
        "build-input": ("build-input.json", input_bytes),
        CATALOG: ("pattern-catalog.json", catalog_bytes),
        PLAN: ("build-plan.json", plan_bytes),
        "candidate-change-set": ("candidate-change-set.json", canonical_document_bytes(changes)),
        "review-authority-context": (
            "review-authority-context.json",
            canonical_document_bytes(authority),
        ),
        "acceptance-obligation-catalog": ("acceptance-obligation-catalog.json", acceptance_bytes),
        "acceptance-observations": ("acceptance-obligation-observations.json", observations_bytes),
    }
    evidence = {name: _citation(name, path, data) for name, (path, data) in sources.items()}
    report = _report(subject, observations, observed, result, evidence)
    return Review(root, subject, report, observations)


def _report(
    subject: Document,
    observations: Document,
    observed: Document,
    result: Document,
    evidence: dict[str, Document],
) -> Document:
    """A complete synthetic review so the verifier must check both cited sources."""
    request = evidence["operator-intent"]
    build_input = evidence["build-input"]
    implementation = evidence["implementation"]
    proof = [evidence["acceptance-tests"], evidence["acceptance-observations"]]

    def dispositions(group: str, *produced: Document) -> list[Document]:
        return [
            {
                **target,
                "disposition": "CONFORMS",
                "summary": "The cited output preserves the specified literal names.",
                "evidence": [build_input, *produced],
                "finding_ids": [],
            }
            for target in subject["review_targets"][group]
        ]

    probe = {
        **observed,
        "test_result": result,
        "probe_method": "inspect-observed-test-result/1",
        "failure_mode": "The implementation could drop punctuation from a name.",
        "attempt": "Check the exact tuple against the retained acceptance assertion.",
        "expected_result": "Every literal part matches its specification.",
        "observed_result": "The recorded execution passed the complete comparison.",
        "outcome": "PASSED",
        "evidence": proof,
        "finding_ids": [],
    }
    challenge = {
        "challenge_method": "compare-exact-evidence/1",
        "authority_evidence_index": 0,
        "produced_evidence_index": 1,
        "hypothesis": "The candidate omits one of the requested parts.",
        "attempt": "Compare the original operator request with the entire returned tuple.",
        "observed_result": "The function includes all names in its result.",
        "outcome": "REFUTED",
        "evidence": [request, implementation],
        "finding_ids": [],
    }
    return {
        "schema_version": "factory-validator-adversarial-review/1",
        "authority": "review-evidence-only",
        "reviewer_identity": REVIEWER,
        "acceptance_observations_digest": digest_obj(observations),
        "dimensions": [
            {
                "dimension_id": dimension,
                "state": "COMPLETED",
                "summary": f"Checked literal part handling for {dimension}.",
                "evidence": [request, build_input, implementation],
            }
            for dimension in REQUIRED_REVIEW_DIMENSIONS
        ],
        "requirement_dispositions": dispositions("requirements", implementation),
        "architecture_dispositions": dispositions(
            "architecture_items", evidence["candidate-change-set"]
        ),
        "operational_maturity_dispositions": dispositions("operational_maturity_items", *proof),
        "failure_mode_probes": [{"probe_id": digest_obj(probe), **probe}],
        "clean_claim_challenges": [{"challenge_id": digest_obj(challenge), **challenge}],
        "findings": [],
        "completeness": {
            "state": "COMPLETED",
            "summary": "Checked every name against the exact source files.",
            "checks": [
                {
                    "check_id": check,
                    "state": "COMPLETED",
                    "summary": f"Reviewed literal parts evidence for {check}.",
                    "evidence": [build_input],
                }
                for check in REQUIRED_COMPLETENESS_CHECKS
            ],
            "evidence": list(evidence.values()),
        },
        "verdict": "CLEAN_QUALIFIED",
    }


if __name__ == "__main__":
    # Only prepare the generation-verified fixture. Pytest runs the actual review.
    prepared = _review(Path.cwd(), _nested_batch(sys.argv[1], int(sys.argv[2])))
    payload = {
        "subject": prepared.subject,
        "report": prepared.report,
        "observations": prepared.observations,
    }
    print(json.dumps(payload))
