"""U-chiron-3602-1 regression. Audit the promotion that accompanied the proof.

The ticket supplies the permissions, silence on non-passes and residual pass code.
The four-piece oracle uses the delivery rules in test_fidelity and test_verdict.
For test_audit's strict overclaim comparison an allowed promotion claims a full
pass, even when the proof supports only the covered part of the request.
"""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from io import StringIO
from pathlib import Path
from random import Random
from typing import Any, NamedTuple

import pytest

from factory_core.audit import AuditError, AuditReport, audit_run, vocabulary_digest
from factory_core.handover import DoneComposition, compose_done
from factory_core.manifest import digest_obj
from factory_core.verdict import CoverageMap, Verdict, VerdictError
from factory_runtime.cli import main
from tests.test_audit import handover, territory, verdict

CANDIDATE = "sha256:" + "a" * 64
PIECES = ("cover", "poem", "puzzle", "index")
PERMISSIONS = {
    "promote": True,
    "report-and-promote": True,
    "risk-accepted": True,
    "gate": False,
    "block": False,
}
QUALIFIED = "pass-on-covered-unknown-on-named"
FULL_CLAIMS = ("pass", *(label for label, allowed in PERMISSIONS.items() if allowed))
AUDIT = ("audit", "--run-id", "zine")
Documents = dict[str, Any]


class Reply(NamedTuple):
    returncode: int
    stdout: str
    stderr: str

    def success(self) -> Documents:
        assert self.returncode == 0, self.stderr
        assert self.stderr == ""
        return json.loads(self.stdout)


def _with_evidence(body: Documents) -> Documents:
    return {**body, "evidence": {"body": body, "claimed_digest": digest_obj(body)}}


def _inputs(label: str, allowed: bool, *, complete: bool = True) -> Documents:
    reading = {
        "territory_id": "reading",
        "kind": "scenario",
        "status": "covered",
        "declared_by": "proof",
        "declaration_position": 1,
    }
    files = {
        "coverage": {"territories": [reading], "ratified_position": 2},
        "promotion": {"allowed": allowed, "disposition": label},
    }
    if not complete:
        return files

    return {
        **files,
        "frame-check": _frame(CANDIDATE),
        "deliverables": [
            {"deliverable_id": p, "directive_ref": f"ask-{p}", "summary": f"Print the {p}"}
            for p in PIECES
        ],
        "assessments": [{"deliverable_id": p, "disposition": "delivered"} for p in PIECES],
        "attributions": [{"artifact_ref": f"{p}.md", "deliverable_id": p} for p in PIECES],
        "utterances": [
            {
                "utterance_id": f"ask-{p}",
                "speaker": "human",
                "position": i,
                "line_digest": digest_obj(f"Print the {p}"),
            }
            for i, p in enumerate(PIECES, 1)
        ],
    }


def _frame(candidate: str) -> Documents:
    frame = {
        "first_line": "yes",
        "artifact_digest": candidate,
        "scenario_instance_digest": "sha256:" + "b" * 64,
    }
    return _with_evidence(frame)


def _write(directory: Path, files: Documents) -> list[str]:
    directory.mkdir(exist_ok=True)
    args = []
    for name, value in files.items():
        path = directory / f"{name}.json"
        data = json.dumps(value, separators=(",", ":")).encode()
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
        args.extend([f"--{name}", path.name])
    return [*args, "--candidate", CANDIDATE, "--evaluated-position", "9", "--validator", "proof"]


def _snapshot(directory: Path) -> dict[str, tuple[bytes, int]]:
    # Include timestamps to catch even a rewrite with identical bytes.
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in directory.iterdir()}


def _audit_once(directory: Path, args: list[str]) -> Reply:
    before = _snapshot(directory)
    result = subprocess.run(
        [sys.executable, "-B", "-P", "-s", "-m", "factory_runtime.cli", *AUDIT, *args],
        cwd=directory,
        env={
            "PATH": os.defpath,
            "HOME": str(directory),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert _snapshot(directory) == before
    return Reply(result.returncode, result.stdout, result.stderr)


def _read(directory: Path, argv: list[str]) -> Reply:
    """Exercise the same public entry point in process for repeated reads."""
    before = _snapshot(directory)
    with chdir(directory), redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
        status = main(argv)
    assert _snapshot(directory) == before
    return Reply(status, out.getvalue(), err.getvalue())


def _evaluate(
    directory: Path, files: Documents, *, audit_first: bool = False
) -> tuple[Reply, Reply]:
    args = _write(directory, files)
    if audit_first:
        report = _read(directory, [*AUDIT, *args])
        return _read(directory, ["verdict", *args]), report
    return _read(directory, ["verdict", *args]), _read(directory, [*AUDIT, *args])


def _check_verdict(decision: Documents, label: str, disposition: str) -> None:
    assert decision["candidate_digest"] == CANDIDATE
    assert decision["evaluated_position"] == 9
    assert decision["promotion_disposition"] == label
    assert decision["disposition"] == disposition
    assert decision["allowed"] is (disposition == "pass")
    if label in ("gate", "block"):
        assert f"promotion-not-allowed:{label}" in decision["reasons"]


def _check_audit(report: Documents | AuditReport, codes: list[str]) -> None:
    if isinstance(report, AuditReport):
        run_id, digest = report.run_id, report.vocab_digest
        actual, rows = report.codes, report.rows()
        assert isinstance(actual, tuple) and isinstance(rows, tuple)
    else:
        run_id, digest = report["run_id"], report["vocab_digest"]
        actual, rows = report["codes"], report["rows"]
        assert isinstance(actual, list) and isinstance(rows, list)
    # Codes come from the contract. The public digest ties each row to its vocabulary.
    assert run_id == "zine"
    assert digest == vocabulary_digest()
    assert len(digest) == 64
    assert sorted(actual) == sorted(codes)
    assert all(type(row["count"]) is int for row in rows)
    assert sorted(rows, key=lambda row: row["code"]) == [
        {"run_id": "zine", "code": code, "count": 1, "vocab_digest": digest}
        for code in sorted(codes)
    ]


@pytest.mark.parametrize(("label", "allowed"), [*PERMISSIONS.items(), ("pass", True)])
@pytest.mark.parametrize("complete", [False, True], ids=["minimal", "complete"])
def test_one_read_audit(tmp_path: Path, label: str, allowed: bool, complete: bool) -> None:
    """Rejecting the original promotion or going silent on a clean pass fails here."""
    args = _write(tmp_path, _inputs(label, allowed, complete=complete))
    result = _audit_once(tmp_path, args)
    payload = _read(tmp_path, ["verdict", *args]).success()
    decision = payload["verdict"]
    expected = "pass" if complete else "incomplete"
    _check_verdict(decision, label, expected if allowed else "block")
    if complete:
        assert decision["first_line"] == "yes"
        assert payload["fidelity"]["disposition"] == "delivers"
    elif allowed:
        assert "frame-check-missing" in decision["reasons"]
        assert "fidelity-missing" in decision["reasons"]
    _check_audit(result.success(), ["uncoded-pass"] if allowed and complete else [])


@pytest.mark.parametrize(
    ("label", "allowed", "complete"),
    [("promote-later", True, False), ("promote-later", True, True), ("blocked", False, True)],
)
def test_unknown_promotion_is_refused_even_without_a_pass(
    tmp_path: Path, label: str, allowed: bool, complete: bool
) -> None:
    """An unrecognised label must never be silently mapped or yield a partial report."""
    args = _write(tmp_path, _inputs(label, allowed, complete=complete))
    result = _audit_once(tmp_path, args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "refused" in result.stderr and label in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("label", ["pass", "promote"])
@pytest.mark.parametrize(
    ("frame_candidate", "disposition", "reason"),
    [
        pytest.param(None, "incomplete", "frame-check-missing", id="absent"),
        pytest.param("sha256:" + "c" * 64, "block", "frame-check-artifact-mismatch", id="stale"),
    ],
)
def test_delivery_alone_cannot_clear_the_frame(
    tmp_path: Path, label: str, frame_candidate: str | None, disposition: str, reason: str
) -> None:
    """Even a valid frame for a different candidate must leave the audit silent."""
    files = _inputs(label, True)
    if frame_candidate is None:
        del files["frame-check"]
    else:
        files["frame-check"] = _frame(frame_candidate)
    decision, audit = _evaluate(tmp_path, files)
    payload = decision.success()
    assert payload["fidelity"]["disposition"] == "delivers"
    _check_verdict(payload["verdict"], label, disposition)
    assert reason in payload["verdict"]["reasons"]
    _check_audit(audit.success(), [])


@pytest.mark.parametrize("label", FULL_CLAIMS)
def test_qualified_pass_keeps_both_findings(tmp_path: Path, label: str) -> None:
    """Neither the named gap nor the stronger claim may collapse into uncoded-pass."""
    files = _inputs(label, True)
    territories = files["coverage"]["territories"]
    territories.append({**territories[0], "territory_id": "printing", "status": "uncovered"})
    proof, audit = _evaluate(tmp_path, files)
    decision = proof.success()["verdict"]
    _check_verdict(decision, label, QUALIFIED)
    assert decision["unknown_territory_ids"] == ["printing"]
    _check_audit(audit.success(), ["uncovered-mass-shipped", "verdict-overclaim"])


@pytest.mark.parametrize("label", FULL_CLAIMS)
def test_full_pass_keeps_existing_findings(tmp_path: Path, label: str) -> None:
    """Accepting an allowed promotion must not shortcut the other pass checks."""
    files = _inputs(label, True)
    files["coverage"]["territories"][0]["kind"] = "oracle"
    files["coverage"]["verb_ids"] = ["print", "bind"]
    record = handover("press", completed=("print",), assumed=("bind",), position=5)
    files["handovers"] = [_with_evidence(record.authority_body())]
    proof, audit = _evaluate(tmp_path, files)
    payload = proof.success()
    _check_verdict(payload["verdict"], label, "pass")
    assert payload["composition"]["covered_verbs"] == ["print"]
    assert payload["composition"]["missing_verbs"] == ["bind"]
    _check_audit(audit.success(), ["oracle-frame-untested", "scope-union-gap"])


def _audit_supplied(
    coverage: CoverageMap, subject: Verdict, summary: DoneComposition
) -> AuditReport:
    """Check caller-owned inputs on refusals as well as successful returns."""
    before = deepcopy((coverage, subject, summary))
    try:
        report = audit_run(
            run_id="zine", coverage=coverage, verdict=subject, composition=summary, handovers=()
        )
        assert isinstance(report, AuditReport)
        return report
    finally:
        assert (coverage, subject, summary) == before


@pytest.mark.parametrize("label", [*PERMISSIONS, "pass", QUALIFIED, "incomplete"])
@pytest.mark.parametrize("disposition", [QUALIFIED, "incomplete", "block"])
def test_rank_comparison_preserves_the_supplied_verdict(label: str, disposition: str) -> None:
    """The same named gap is countable only on a pass, even with a stronger promotion."""
    coverage = CoverageMap(
        territories=(territory("reading"), territory("printing", status="uncovered")),
        ratified_position=2,
    )
    subject = replace(
        verdict(disposition=disposition, unknown=("printing",), promotion=label),
        coverage_digest=coverage.content_digest,
    )
    summary = compose_done(coverage, (), subject, validator="proof")
    report = _audit_supplied(coverage, subject, summary)
    assert subject.promotion_disposition == label
    expected = []
    if disposition == QUALIFIED:
        expected.append("uncovered-mass-shipped")
        if label in FULL_CLAIMS:
            expected.append("verdict-overclaim")
    _check_audit(report, expected)


@pytest.mark.parametrize("label", FULL_CLAIMS)
def test_clean_pass_retains_the_original_promotion(label: str) -> None:
    """An in-place rewrite to pass would be invisible in the CLI report."""
    coverage = CoverageMap(territories=(territory("reading"),))
    subject = replace(verdict(promotion=label), coverage_digest=coverage.content_digest)
    summary = compose_done(coverage, (), subject, validator="proof")
    report = _audit_supplied(coverage, subject, summary)
    assert subject.promotion_disposition == label
    _check_audit(report, ["uncoded-pass"])


@pytest.mark.parametrize("label", ["promote", "report-and-promote", "risk-accepted", "gate"])
def test_promotion_only_label_cannot_be_the_computed_verdict(label: str) -> None:
    """Accepting the promotion vocabulary in both fields weakens verdict validation."""
    coverage = CoverageMap(territories=(territory("reading"),))
    invalid = replace(
        verdict(disposition=label, promotion="pass"), coverage_digest=coverage.content_digest
    )
    summary = compose_done(coverage, (), invalid, validator="proof")
    with pytest.raises(VerdictError) as refused:
        _audit_supplied(coverage, invalid, summary)
    assert label in str(refused.value)


@pytest.mark.parametrize("disposition", ["pass", "incomplete", "block"])
def test_unknown_promotion_cannot_bypass_validation(disposition: str) -> None:
    """Returning early for a non-pass must still reject a bogus promotion."""
    coverage = CoverageMap(territories=(territory("reading"),))
    subject = replace(
        verdict(disposition=disposition, promotion="promote-later"),
        coverage_digest=coverage.content_digest,
    )
    summary = compose_done(coverage, (), subject, validator="proof")
    with pytest.raises((VerdictError, AuditError)) as refused:
        _audit_supplied(coverage, subject, summary)
    assert "promote-later" in str(refused.value)


@pytest.mark.parametrize("label", ["pass", "promote"])
@pytest.mark.parametrize("omission", ["no-flag", "empty-array"])
def test_missing_assessments_block_the_proof(tmp_path: Path, label: str, omission: str) -> None:
    """A matching frame and four artifacts cannot substitute for the assessments."""
    files = _inputs(label, True)
    if omission == "no-flag":
        del files["assessments"]
    else:
        files["assessments"] = []
    decision, audit = _evaluate(tmp_path, files)
    payload = decision.success()
    assert payload["fidelity"]["disposition"] == "unassessed"
    assert all(piece in payload["fidelity"]["reason"] for piece in PIECES)
    _check_verdict(payload["verdict"], label, "block")
    _check_audit(audit.success(), [])


@pytest.mark.parametrize("label", ["pass", "promote"])
@pytest.mark.parametrize(
    ("assessment", "fidelity", "disposition"),
    [
        (None, "unassessed", "block"),
        ("partial", "rework", "incomplete"),
        ("delivered", "delivers", "pass"),
    ],
)
def test_matching_assessment_wording(
    tmp_path: Path, label: str, assessment: str | None, fidelity: str, disposition: str
) -> None:
    """Even notes quoting the poem request cannot stand in for its own typed delivery."""
    files = _inputs(label, True)
    for row in files["assessments"]:
        row["divergence"] = "Print the poem"
    if assessment is None:
        files["assessments"].pop(1)
    elif assessment == "partial":
        files["assessments"][1].update(disposition="partial", fix_scope="bounded")
    decision, audit = _evaluate(tmp_path, files)
    payload = decision.success()
    evidence = payload["fidelity"]
    assert evidence["disposition"] == fidelity
    assert evidence["shortfalls"] == (["poem"] if assessment == "partial" else [])
    if assessment is None:
        assert [piece for piece in PIECES if piece in evidence["reason"]] == ["poem"]
    _check_verdict(payload["verdict"], label, disposition)
    _check_audit(audit.success(), ["uncoded-pass"] if disposition == "pass" else [])


def _orders(seed: int) -> Iterator[tuple[str, Documents]]:
    """Five promotions, each with ten edits or reads in a repeatable history."""
    rng = Random(seed)
    files = _inputs("promote", True)
    channels = ["assessments", "utterances", "attributions"]
    for label in rng.sample(list(PERMISSIONS), len(PERMISSIONS)):
        files["promotion"] = {"disposition": label, "allowed": PERMISSIONS[label]}
        for key in ["deliverables", *channels]:
            rng.shuffle(files[key])
        yield "reorder proof", files
        rng.shuffle(channels)
        for key in channels:
            row = files[key].pop(rng.randrange(len(PIECES)))
            yield f"remove {key}", files
            files[key].append(row)
            yield f"restore {key}", files
        delivered = deepcopy(files["assessments"])
        first, second = rng.sample(files["assessments"], 2)
        for assessment in (first, second):
            assessment.update(
                disposition="partial", divergence="Last line missing", fix_scope="bounded"
            )
        yield "partial pieces with matching assessment wording", files
        second["divergence"] = "Ready to promote"
        yield "partial piece reworded", files
        # Keep the same wording across the change from partial to delivered.
        for row in delivered:
            row["divergence"] = "Ready to promote"
        files["assessments"] = delivered
        yield "restore delivery with matching wording", files


class ExpectedProof(NamedTuple):
    disposition: str
    fidelity: str
    stated: dict[str, str]
    unserved: list[str]
    uncited: list[str]
    missing: list[str]
    partial: list[str]


def _oracle(files: Documents) -> ExpectedProof:
    """Handwritten four-piece oracle. Only IDs and typed assessments decide delivery."""
    built = {row["deliverable_id"] for row in files["attributions"]}
    human = {
        row["utterance_id"]: row["line_digest"]
        for row in files["utterances"]
        if row["speaker"] == "human"
    }
    assessed = {row["deliverable_id"]: row["disposition"] for row in files["assessments"]}
    unserved = [p for p in PIECES if p not in built]
    uncited = [p for p in PIECES if f"ask-{p}" not in human]
    missing = [p for p in PIECES if p not in assessed]
    partial = [p for p in PIECES if assessed.get(p) == "partial"]

    if unserved or uncited:
        fidelity, disposition = "scope-drift", "block"
    elif missing:
        fidelity, disposition = "unassessed", "block"
    elif partial:
        fidelity, disposition = "rework", "incomplete"
    else:
        fidelity, disposition = "delivers", "pass"
    if not files["promotion"]["allowed"]:
        disposition = "block"
    return ExpectedProof(disposition, fidelity, human, unserved, uncited, missing, partial)


def _check_proof(payload: Documents, label: str, expected: ExpectedProof) -> None:
    evidence = payload["fidelity"]
    assert evidence["disposition"] == expected.fidelity
    assert evidence["unasked"] == []
    assert evidence["unserved"] == expected.unserved
    assert evidence["uncited"] == expected.uncited
    assert sorted(evidence["stated_refs"]) == sorted(expected.stated)
    receipts = payload["directive_receipts"]
    assert sorted((r["utterance_id"], r["line_digest"]) for r in receipts) == sorted(
        expected.stated.items()
    )
    assert sorted(evidence["shortfalls"]) == sorted(expected.partial)
    assert evidence["risk_acceptance_available"] is False
    if expected.missing:
        assert [p for p in PIECES if p in evidence["reason"]] == expected.missing
    assert payload["verdict"]["first_line"] == "yes"
    _check_verdict(payload["verdict"], label, expected.disposition)


@pytest.mark.parametrize("seed", range(10))
def test_proof_orders(tmp_path: Path, seed: int) -> None:
    """A stale verdict, wording-dependent decision or different fresh read must fail."""
    failures = []
    for step, (action, files) in zip(range(50), _orders(seed), strict=True):
        label = files["promotion"]["disposition"]
        expected = _oracle(files)
        try:
            decision, audit = _evaluate(tmp_path / "current", files)
            # A fresh audit cannot rely on a preceding verdict read in this directory.
            copied_decision, copied_audit = _evaluate(
                tmp_path / f"copy-{step}", deepcopy(files), audit_first=True
            )
            payload, copied_payload = decision.success(), copied_decision.success()
            for proof in (payload, copied_payload):
                _check_proof(proof, label, expected)
            assert payload["verdict"] == copied_payload["verdict"]
            assert payload["fidelity"] == copied_payload["fidelity"]
            assert payload["directive_receipts"] == copied_payload["directive_receipts"]
            report, copied_report = audit.success(), copied_audit.success()
            for result in (report, copied_report):
                _check_audit(result, ["uncoded-pass"] if expected.disposition == "pass" else [])
            for key in ("run_id", "vocab_digest", "codes", "rows"):
                assert report[key] == copied_report[key]
        except AssertionError as error:
            # Run all 50 actions even on the unfixed base. Keep the first failure replayable.
            failures.append((step, action, label, str(error)))
    if failures:
        pytest.fail(f"Seed {seed} had {len(failures)} mismatches. First failure {failures[0]}")
