"""U-chiron-2751-1 regression. Only two receipt identities extend test-change names.

Synthetic receipt bytes exercise review construction and storage only. Receipt
issuance and authentication belong to the test-change authority.
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import shutil
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import count
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from factory_core.manifest import digest_obj
from factory_runtime.acceptance_obligations import verify_retained_acceptance_obligation_report
from factory_runtime.adversarial_review import (
    AdversarialReviewError,
    VerifiedAdversarialReview,
    build_review_authority_context,
    build_validator_review_subject,
    canonical_document_bytes,
    load_canonical_review_report,
    retain_validator_adversarial_review,
    verify_retained_validator_adversarial_review,
    verify_validator_adversarial_review,
)
from factory_runtime.durability import CHAIN_ROOT_KEY_FILENAME
from factory_runtime.schema import DocumentValidationError, validate_document
from factory_runtime.state import RunState, RunStore
from tests import conftest as fixtures

AUTHORIZATION = "test-change-authorization"
HUMAN = "test-change-authorization:human-receipt"
VALIDATOR = "test-change-authorization:validator-receipt"
CONTEXT = "validator-review-authority-context"
SUBJECT = "validator-review-subject"
RUN = "run-1"
Document = dict[str, Any]


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sources(changes: dict[str, bytes], separator: str = ":") -> dict[str, bytes]:
    # Both roles refer to the same edit. Distinct formatting exposes re-serialization.
    edits = {name: _digest(change) for name, change in changes.items()}
    authority = json.dumps(edits).encode() + b"\n"
    address = _digest(authority).encode()
    return {
        AUTHORIZATION: authority,
        HUMAN.replace(":", separator): b'{"human": "' + address + b'"}\r\n',
        VALIDATOR.replace(":", separator): b'{"validator":"' + address + b'"}\n',
    }


def _authority_inputs(inputs: Document, ids: list[str], sources: dict[str, bytes]) -> Document:
    request = json.loads(inputs["execution_request_bytes"])
    checkpoint = {"execution_request_digest": digest_obj(request)}
    raw = canonical_document_bytes(checkpoint)
    config = b'{"stitches": 3}\n'
    return {
        "resume_checkpoint_digest": digest_obj(checkpoint),
        "resume_checkpoint_source_digest": _digest(raw),
        "resume_checkpoint_bytes": raw,
        "configuration_sources": {"pattern.v1": config},
        "expected_configuration_digests": {"pattern.v1": _digest(config)},
        "changed_existing_tests": ids,
        "test_change_sources": dict(sources),
        "test_change_artifacts": {name: _digest(data) for name, data in sources.items()},
    }


def _assert_evidence(subject: Mapping[str, Any], ids: list[str], sources: dict[str, bytes]) -> None:
    context = subject["authority_context"]
    assert subject["artifacts"][CONTEXT] == digest_obj(context)
    assert context["changed_existing_tests"] == ids
    assert context["test_change_artifacts"] == {
        name: _digest(data) for name, data in sources.items()
    }
    entries = context["test_change_sources"]
    assert sorted(entry["name"] for entry in entries) == sorted(sources)
    for entry in entries:
        data = sources[entry["name"]]
        assert base64.b64decode(entry["content_base64"], validate=True) == data
        assert entry["content_utf8"].encode() == data
        assert entry["declared_digest"] == entry["content_digest"] == _digest(data)


def _stage(inputs: Document, ids: list[str], sources: dict[str, bytes]) -> Document:
    context = build_review_authority_context(**_authority_inputs(inputs, ids.copy(), sources))
    address = digest_obj(context)
    subject = build_validator_review_subject(authority_context=context, **inputs)
    assert subject["artifacts"][CONTEXT] == address
    _assert_evidence(subject, ids, sources)
    validate_document(SUBJECT, subject)
    return subject


@dataclass(frozen=True)
class Stage:
    test_id: str
    sources: dict[str, bytes]
    retained: Mapping[str, str]


@pytest.mark.parametrize("separator", [":", "-"], ids=["standard", "hyphen-control"])
@pytest.mark.parametrize("seed", range(10))
def test_patchwork_review_orders(
    tmp_path: Path, template: ReviewFiles, seed: int, separator: str
) -> None:
    """A retry, intervening read or later rename must not replace an earlier edit's evidence."""
    rng = random.Random(seed)
    files = template.copy_to(tmp_path / "work")
    inputs = _subject_inputs(files)
    path = tmp_path / "test_hem.py"
    path.write_bytes(b"def test_hem():\n    assert len('x') == 1\n")
    actions = ["rename", "edit", "repeat", "read", "copy"]
    rng.shuffle(actions)
    history: list[Stage] = []
    # Seed 1 fails on the base at the first stage, with one edit and one changed ID.
    for action in ["edit", *actions]:
        if action == "edit":
            width = rng.randrange(2, 1000)
            path.write_text(f"def test_hem():\n    assert len('x' * {width}) == {width}\n")
        elif action == "rename":
            path = path.rename(tmp_path / "test_fold.py")
        elif action == "copy":
            files = files.copy_to(tmp_path / "fresh")
            inputs = _subject_inputs(files)
            _assert_reopened(files, inputs, history[-1])
            continue
        elif action == "read":
            _assert_reopened(files, inputs, rng.choice(history))
            continue

        sources = _sources({path.name: path.read_bytes()}, separator)
        names = list(sources)
        rng.shuffle(names)
        subject = _stage(inputs, [path.name], {name: sources[name] for name in names})
        retained = _retain(files, subject)
        if action == "repeat":
            assert retained[SUBJECT] == history[-1].retained[SUBJECT]
        history.append(Stage(path.name, sources, retained))

    _assert_reopened(files, inputs, history[0])
    _assert_reopened(files, inputs, history[-1])


@pytest.mark.parametrize("name", [HUMAN, VALIDATOR, "a", "0_." + "x" * 125])
def test_individual_source_names(inputs: Document, name: str) -> None:
    """Neither receipt requires its sibling, and ordinary names still span 1 to 128 bytes."""
    _stage(inputs, ["test_hem.py"], {name: b'{"sample":1}\n'})


@pytest.mark.parametrize(
    "name",
    [
        "review:human-receipt",
        "test-change-authorization:other-receipt",
        "test-change-authorization:Human-receipt",
        HUMAN + "-copy",
        VALIDATOR + ":extra",
    ],
)
def test_unrelated_colon_names_are_refused(inputs: Document, name: str) -> None:
    """An artifact-map key may contain a colon without being a valid source name."""
    ids = ["test_hem.py"]
    sources = _sources({ids[0]: b"edit"}, "-")
    data = b'{"sample":1}\n'
    _stage(inputs, ids, {**sources, name.replace(":", "-"): data})
    context = build_review_authority_context(
        **_authority_inputs(inputs, ids, {**sources, name: data})
    )
    with pytest.raises(AdversarialReviewError, match="test_change_sources"):
        build_validator_review_subject(authority_context=context, **inputs)


@pytest.mark.parametrize("name", [None, "", "-leading", "a/b", "a" * 129])
def test_source_name_still_obeys_the_ordinary_limits(inputs: Document, name: str | None) -> None:
    """Isolate the source name from the artifact map's independent key restriction."""
    subject = _stage(inputs, ["test_hem.py"], {"a" * 128: b"sample"})
    context = subject["authority_context"]
    context["test_change_sources"][0]["name"] = name
    subject["artifacts"][CONTEXT] = digest_obj(context)
    with pytest.raises(DocumentValidationError, match="test_change_sources"):
        validate_document(SUBJECT, subject)


@pytest.mark.parametrize("name", [HUMAN, VALIDATOR, "other:name"])
@pytest.mark.parametrize(
    "field", ["configuration_sources", "resume_checkpoint", "execution_request"]
)
def test_receipt_exception_is_local(inputs: Document, field: str, name: str) -> None:
    """A global relaxation of content-entry names must fail even outside the builder."""
    subject = _stage(inputs, [], {})
    context = subject["authority_context"]
    entries = {
        "configuration_sources": context["configuration_sources"][0],
        "resume_checkpoint": context["resume_checkpoint"],
        "execution_request": subject["operator_intent"]["execution_request"],
    }
    entries[field]["name"] = name
    subject["artifacts"][CONTEXT] = digest_obj(context)
    with pytest.raises(DocumentValidationError, match=field):
        validate_document(SUBJECT, subject)


def test_builder_refuses_receipt_names_in_configuration(inputs: Document) -> None:
    """A builder that sanitizes a forbidden configuration name would hide it from validation."""
    args = _authority_inputs(inputs, [], {})
    for field in ("configuration_sources", "expected_configuration_digests"):
        args[field][HUMAN] = args[field].pop("pattern.v1")
    with pytest.raises(AdversarialReviewError, match="configuration"):
        context = build_review_authority_context(**args)
        build_validator_review_subject(authority_context=context, **inputs)


def test_duplicate_changed_id_is_refused(inputs: Document) -> None:
    """Distinct IDs may coexist. Repeating one must not silently discard it."""
    changes = {"test_fold.py": b"fold", "test_hem.py": b"hem"}
    _stage(inputs, list(changes), _sources(changes, "-"))
    args = _authority_inputs(inputs, [*changes, "test_hem.py"], _sources(changes))
    with pytest.raises(AdversarialReviewError, match="changed-test"):
        context = build_review_authority_context(**args)
        build_validator_review_subject(authority_context=context, **inputs)


def test_substituted_receipt_bytes_are_refused_at_construction(inputs: Document) -> None:
    """The subject builder must recheck evidence even after the context was built."""
    args = _authority_inputs(inputs, ["test_hem.py"], _sources({"test_hem.py": b"edit"}))
    context = build_review_authority_context(**args)
    entries = {entry["name"]: entry for entry in context["test_change_sources"]}
    entries[HUMAN]["content_base64"] = entries[VALIDATOR]["content_base64"]
    with pytest.raises(AdversarialReviewError, match="digest|content"):
        build_validator_review_subject(authority_context=context, **inputs)


@pytest.mark.parametrize(
    "fault", ["missing", "digest", "swapped", "configuration", "checkpoint", "source"]
)
def test_mismatched_evidence_is_refused(inputs: Document, fault: str) -> None:
    """Valid names cannot excuse an absent source, swapped roles or a stale digest."""
    args = _authority_inputs(inputs, ["test_hem.py"], _sources({"test_hem.py": b"edit"}))
    build_review_authority_context(**deepcopy(args))
    if fault == "missing":
        del args["test_change_sources"][VALIDATOR]
    elif fault == "digest":
        args["test_change_artifacts"][HUMAN] = _digest(b"different receipt")
    elif fault == "swapped":
        sources = args["test_change_sources"]
        sources[HUMAN], sources[VALIDATOR] = sources[VALIDATOR], sources[HUMAN]
    elif fault == "configuration":
        args["configuration_sources"]["pattern.v1"] += b" "
    elif fault == "checkpoint":
        args["resume_checkpoint_digest"] = _digest(b"another checkpoint")
    else:
        args["resume_checkpoint_source_digest"] = _digest(b"another encoding")
    with pytest.raises(AdversarialReviewError):
        build_review_authority_context(**args)


def _retain(files: ReviewFiles, subject: Document) -> Mapping[str, str]:
    address = digest_obj(subject)
    original = canonical_document_bytes(subject)
    context_address = digest_obj(subject["authority_context"])
    verified = _verify_review(files, subject)
    retained = retain_validator_adversarial_review(files.root, RUN, verified)
    assert retained[SUBJECT] == address
    assert retained[CONTEXT] == context_address
    assert (files.review(address) / "subject.json").read_bytes() == original
    return dict(retained)


def _assert_reopened(files: ReviewFiles, inputs: Document, stage: Stage) -> None:
    reopened = _reopen_review(files, inputs, stage.retained)
    assert reopened.subject_digest == digest_obj(reopened.subject) == stage.retained[SUBJECT]
    assert reopened.subject["artifacts"][CONTEXT] == stage.retained[CONTEXT]
    _assert_evidence(reopened.subject, [stage.test_id], stage.sources)


@dataclass(frozen=True)
class ReviewFiles:
    """Unchanged review inputs from the shared synthetic run fixtures."""

    root: Path
    generation: Mapping[str, str]
    validation: Mapping[str, str]
    preview: Mapping[str, str]

    @property
    def evidence(self) -> Path:
        return self.root / RUN / "evidence"

    def copy_to(self, root: Path) -> ReviewFiles:
        # Each writer gets isolated review evidence. The executable is not part of the review.
        fresh = replace(self, root=root)
        shutil.copytree(
            self.evidence, fresh.evidence, ignore=shutil.ignore_patterns("build-attempts")
        )
        return fresh

    def review(self, digest: str) -> Path:
        return self.evidence / "validator-adversarial-reviews" / digest.removeprefix("sha256:")

    @property
    def original(self) -> Path:
        return self.review(self.preview[SUBJECT])

    @property
    def catalog(self) -> Path:
        address = self.generation["acceptance-obligation-catalog"].removeprefix("sha256:")
        return self.evidence / "acceptance-obligation-catalogs" / address / "catalog.json"

    def blob(self, label: str) -> Path:
        key = label if label == "build-input" else label + "-source"
        address = self.generation[key].removeprefix("sha256:")
        return self.evidence / "generation" / label / address / "payload"

    def snapshot(self, role: str) -> Path:
        address = self.validation[role + "-output-snapshot"].removeprefix("sha256:")
        return self.evidence / "review-snapshots" / address / "files"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> ReviewFiles:
    home = tmp_path_factory.mktemp("original")
    (home / CHAIN_ROOT_KEY_FILENAME).write_bytes(b"synthetic-patchwork-ledger\n")
    root = home / "runs"
    root.mkdir()
    store = RunStore(root, clock=count(100).__next__)
    fixtures.create_intake_run(
        store, run_id=RUN, target_digest=_digest(b"cloth"), source_digest=_digest(b"pattern")
    )
    phases = fixtures.fixture_phase_artifact_digests()
    for phase, state in (
        ("product-specification", RunState.PRODUCT_SPECIFICATION_RATIFIED),
        ("architecture", RunState.ARCHITECTURE_RATIFIED),
        ("operational-maturity", RunState.OPERATIONAL_MATURITY_RATIFIED),
    ):
        store.transition(
            RUN,
            state,
            actor="validator",
            artifact_digests={phase: phases[phase], **fixtures.ratification_receipts(phase)},
        )
    generation = fixtures.retained_generation_artifacts(store)
    store.transition(
        RUN,
        RunState.BUILDING,
        actor="validator",
        artifact_digests=generation,
        payload=fixtures.build_payload(),
    )
    validation = fixtures.validation_artifacts(store)
    store.transition(
        RUN,
        RunState.VALIDATING,
        actor="validator",
        artifact_digests=validation,
        payload={"tester_identity": "tester"},
        implementer_identity="coder",
        verifier_identity="validator",
    )
    return ReviewFiles(
        root,
        MappingProxyType(generation),
        MappingProxyType(validation),
        MappingProxyType(fixtures.preview_artifacts(store)),
    )


@pytest.fixture
def inputs(template: ReviewFiles) -> Document:
    return _subject_inputs(template)


def _subject_inputs(files: ReviewFiles) -> Document:
    original = json.loads((files.original / "subject.json").read_bytes())
    generation = files.generation
    return dict(
        run_id=RUN,
        generation=1,
        reviewer_identity="validator",
        target_digest=original["target_digest"],
        target_state_digest=original["target_state_digest"],
        resolved_commit=original["resolved_commit"],
        resolved_tree=original["resolved_tree"],
        base_source_snapshot=original["base_source_snapshot"],
        candidate_change_set=original["candidate_change_set"],
        execution_request_bytes=(files.evidence / "intake" / "execution-request.json").read_bytes(),
        build_input=json.loads(files.blob("build-input").read_bytes()),
        build_input_digest=generation["build-input"],
        pattern_catalog_digest=generation["pattern-catalog"],
        pattern_catalog_source_digest=generation["pattern-catalog-source"],
        build_plan_digest=generation["build-plan"],
        build_plan_source_digest=generation["build-plan-source"],
        phase_artifact_digests=fixtures.fixture_phase_artifact_digests(),
        acceptance_obligation_catalog_digest=generation["acceptance-obligation-catalog"],
        acceptance_obligation_catalog_source_digest=_digest(files.catalog.read_bytes()),
        candidate_digest=files.validation["candidate"],
        acceptance_tests_digest=files.validation["acceptance-tests"],
        coder_output_snapshot_digest=files.validation["coder-output-snapshot"],
        tester_output_snapshot_digest=files.validation["tester-output-snapshot"],
        **original["validator_execution"],
    )


def _verify_review(files: ReviewFiles, subject: Document) -> VerifiedAdversarialReview:
    # A new authority context changes both the subject address and its evidence citation.
    report_id = files.preview["validator-adversarial-review"].removeprefix("sha256:")
    report = load_canonical_review_report(files.original / f"{report_id}.json")
    report["subject_digest"] = digest_obj(subject)
    for citation in report["completeness"]["evidence"]:
        if citation["source"] == "review-authority-context":
            citation["excerpt_digest"] = _digest(
                canonical_document_bytes(subject["authority_context"])
            )
    observations = files.original / "acceptance-obligation-observations.json"
    return verify_validator_adversarial_review(
        report,
        subject=subject,
        reviewer_identity="validator",
        acceptance_observations=json.loads(observations.read_bytes()),
        implementation_root=files.snapshot("coder") / "artifact",
        tests_root=files.snapshot("tester") / "tests",
        build_input_path=files.blob("build-input"),
        pattern_catalog_path=files.blob("pattern-catalog"),
        build_plan_path=files.blob("build-plan"),
        acceptance_catalog_path=files.catalog,
        acceptance_observations_path=observations,
    )


def _reopen_review(
    files: ReviewFiles, inputs: Document, retained: Mapping[str, str]
) -> VerifiedAdversarialReview:
    run_dir = files.evidence.parent
    identity = {
        key: inputs[key]
        for key in (
            "run_id",
            "generation",
            "target_state_digest",
            "resolved_commit",
            "resolved_tree",
            "phase_artifact_digests",
        )
    }
    catalog = inputs["acceptance_obligation_catalog_digest"]
    acceptance = verify_retained_acceptance_obligation_report(
        run_dir,
        **identity,
        catalog_digest=catalog,
        report_digest=files.preview["acceptance-obligation-report"],
        source="validating",
        destination="preview",
        candidate_digest=inputs["candidate_digest"],
        acceptance_tests_digest=inputs["acceptance_tests_digest"],
        trusted_evidence_digests=files.validation,
    )
    return verify_retained_validator_adversarial_review(
        run_dir,
        **identity,
        subject_digest=retained[SUBJECT],
        report_digest=retained["validator-adversarial-review"],
        target_digest=inputs["target_digest"],
        reviewer_identity=inputs["reviewer_identity"],
        generation_artifact_digests=files.generation,
        acceptance_obligation_catalog_digest=catalog,
        acceptance_report=acceptance,
        trusted_evidence_digests={**files.validation, **retained},
        observations_source_digest=retained["validator-review-observations-source"],
    )
