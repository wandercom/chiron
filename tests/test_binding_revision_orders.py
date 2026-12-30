"""U-chiron-597-1. Declaring a predecessor cannot authorize different intent.

The falsifier is a two-cord citation resolving to three cords, even when
a separate phase error already makes the overall verdict negative.
"""

import os
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from random import Random
from xml.etree import ElementTree

import pytest

from factory_core.provenance import (
    CLAIM_TASK,
    PHASE_ARCHITECTURE,
    PHASE_OPERATIONAL_MATURITY,
    PHASE_PRODUCT_SPECIFICATION,
    IntentItem,
    PhaseArtifact,
    ProvenanceBundle,
    ProvenanceClaim,
    ProvenanceReport,
    ResolvedClaim,
    verify_intent_provenance,
)


def _artifact(name: str, phase: str, item: str, statement: str) -> PhaseArtifact:
    return PhaseArtifact(
        artifact_id=name,
        phase=phase,
        version="0",
        source_digest="sha256:" + "a" * 64,
        human_ratifier="reviewer-1",
        validator_ratifier="validator-1",
        items=(IntentItem(item, statement),),
    )


def _original() -> PhaseArtifact:
    return _artifact("binding", PHASE_PRODUCT_SPECIFICATION, "fold", "Bind with 2 cords.")


def _revise(old: PhaseArtifact, cords: int, declare: bool) -> PhaseArtifact:
    predecessor = (old.backreference(old.items[0]),) if declare else ()
    item = IntentItem("fold", f"Bind with {cords} cords.", predecessor)
    return replace(old, version=str(int(old.version) + 1), items=(item,))


def _check_report(
    report: ProvenanceReport,
    current: PhaseArtifact,
    accepted: set[str],
    rejected: dict[str, PhaseArtifact],
    repeated: bool,
) -> None:
    item = current.items[0]
    expected = [
        ResolvedClaim(
            claim_id=name,
            kind=CLAIM_TASK,
            artifact_id=current.artifact_id,
            artifact_digest=current.content_digest,
            item_id="fold",
            intent_digest=item.intent_digest,
            canonical_statement=item.canonical_statement,
        )
        for name in sorted(accepted)
    ]
    assert sorted(report.resolved_claims, key=lambda claim: claim.claim_id) == expected
    # Undeclared older versions can fail at either digest check.
    issues = Counter(report.issues)
    if repeated:
        duplicate = f"phase-duplicate:{PHASE_ARCHITECTURE}:2"
        assert issues.pop(duplicate, 0) == 1
    for name, source in rejected.items():
        artifact = f"backreference-artifact-digest-mismatch:{name}:binding"
        intent = f"intent-digest-mismatch:{name}:binding:fold"
        if source.backreference(source.items[0]) in item.supersedes:
            assert issues.pop(intent, 0) == 1, report.issues
        else:
            assert issues.pop(artifact, 0) + issues.pop(intent, 0) == 1, report.issues
    assert not issues
    assert report.satisfied is (not rejected and not repeated)


def _check(
    current: PhaseArtifact,
    citations: dict[str, PhaseArtifact],
    accepted: set[str],
    repeated: bool = False,
) -> None:
    design = _artifact("design", PHASE_ARCHITECTURE, "frame", "Use a frame.")
    monitor = _artifact("checks", PHASE_OPERATIONAL_MATURITY, "count", "Count cords.")
    artifacts = (current, design, monitor)
    if repeated:
        artifacts += (replace(design, artifact_id="alternate"),)
    trust = {a.artifact_id: a.content_digest for a in artifacts}
    claims = tuple(
        ProvenanceClaim(name, CLAIM_TASK, source.backreference(source.items[0]))
        for name, source in citations.items()
    )
    bundle = ProvenanceBundle(artifacts, claims, trust)
    reports = [(bundle.verify(), set(citations))]
    reports.extend(
        (verify_intent_provenance(artifacts, (claim,), trust), {claim.claim_id})
        for claim in claims
    )
    failures = []
    for report, names in reports:
        try:
            rejected = {name: citations[name] for name in names - accepted}
            _check_report(report, current, names & accepted, rejected, repeated)
        except AssertionError as error:
            failures.append(f"{sorted(names)}: {error}")
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("repeated", [False, True], ids=["minimal", "duplicate-phase"])
def test_changed_intent_rejects_declared_predecessor(repeated: bool) -> None:
    old = _original()
    _check(_revise(old, 3, True), {"task-1": old}, set(), repeated)


@pytest.mark.parametrize("declare", [True, False], ids=["declared", "undeclared"])
def test_unchanged_renewal_requires_declaration(declare: bool) -> None:
    old = _original()
    _check(_revise(old, 2, declare), {"task-1": old}, {"task-1"} if declare else set())


def test_refreshed_citation_authorizes_changed_intent() -> None:
    old = _original()
    current = _revise(old, 3, True)
    _check(current, {"task-10": current}, {"task-10"})


def test_similar_task_ids_keep_independent_citations() -> None:
    old = _original()
    current = _revise(old, 3, True)
    _check(current, {"task-1": old, "task-10": current}, {"task-10"})


@pytest.mark.parametrize("seed", range(10))
def test_revision_orders(seed: int) -> None:
    """Catch transitive renewal, lost refreshes and order-dependent authorization."""
    rng = Random(seed)
    current = _original()
    citations = dict.fromkeys(("task-1", "task-10", "task-11"), current)
    accepted = set(citations)
    cords = 2
    repeated = False
    failures = []
    for step in range(1, 51):
        action = rng.choice(("change", "renew", "omit", "refresh", "repeat", "reorder"))
        if action == "refresh":
            name = rng.choice(tuple(citations))
            citations[name] = current
            accepted.add(name)
        elif action == "repeat":
            repeated = not repeated
        elif action == "reorder":
            citations = dict(reversed(tuple(citations.items())))
        else:
            # Only tasks actually citing this outgoing edition can renew directly.
            accepted = {key for key, source in citations.items() if source is current}
            if action != "renew":
                accepted.clear()
            if action == "change":
                cords += 1
            current = _revise(current, cords, action != "omit")
        try:
            _check(current, citations, accepted, repeated)
        except AssertionError as error:
            failures.append(f"seed={seed} step={step} action={action}: {error}")
    assert not failures, failures[0]


def test_standalone_regression_runs_every_case(tmp_path: Path) -> None:
    """A missing entry point or a partial suite must not count as a successful run."""
    root = Path(__file__).resolve().parents[1]
    entry = root / "regressions" / "binding_revision_orders.py"
    assert entry.is_file() and not entry.is_symlink(), entry
    results = tmp_path / "results.xml"
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(entry),
            # Avoid recursion if the entry point collects this test too.
            "-k",
            "not test_standalone_regression_runs_every_case",
            "-p",
            "no:cacheprovider",
            f"--junitxml={results}",
        ],
        cwd=root,
        env={
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(root),
            "PYTHONSAFEPATH": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    expected = {
        "test_changed_intent_rejects_declared_predecessor[minimal]",
        "test_changed_intent_rejects_declared_predecessor[duplicate-phase]",
        "test_unchanged_renewal_requires_declaration[declared]",
        "test_unchanged_renewal_requires_declaration[undeclared]",
        "test_refreshed_citation_authorizes_changed_intent",
        "test_similar_task_ids_keep_independent_citations",
        *(f"test_revision_orders[{seed}]" for seed in range(10)),
    }
    cases = ElementTree.parse(results).iter("testcase")
    passed = {case.attrib["name"] for case in cases if case.find("skipped") is None}
    assert expected <= passed
