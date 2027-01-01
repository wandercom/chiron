"""U-chiron-3602-1 regression. Audit the promotion that accompanied the proof.

The ticket supplies the permissions and audit outcomes. The four pieces below
use the existing fidelity contract (test_fidelity and test_verdict). A human
request needs its own work and assessment, regardless of the order of the files.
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

from factory_core.audit import audit_run, vocabulary_digest
from factory_core.handover import compose_done
from factory_core.manifest import digest_obj
from factory_core.verdict import CoverageMap, VerdictError
from factory_runtime.cli import main
from tests.test_audit import territory, verdict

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
AUDIT = ["audit", "--run-id", "zine"]
Documents = dict[str, Any]


class Reply(NamedTuple):
    returncode: int
    stdout: str
    stderr: str

    def success(self) -> Documents:
        assert self.returncode == 0, self.stderr
        assert self.stderr == ""
        return json.loads(self.stdout)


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

    frame = {
        "first_line": "yes",
        "artifact_digest": CANDIDATE,
        "scenario_instance_digest": "sha256:" + "b" * 64,
    }
    return {
        **files,
        "frame-check": {
            **frame,
            "evidence": {"body": frame, "claimed_digest": digest_obj(frame)},
        },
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


def _check_audit(report: Documents, codes: list[str]) -> None:
    digest = vocabulary_digest()
    assert report["run_id"] == "zine"
    assert report["vocab_digest"] == digest
    assert len(digest) == 64
    assert isinstance(report["codes"], list)
    assert isinstance(report["rows"], list)
    assert sorted(report["codes"]) == sorted(codes)
    assert all(type(row["count"]) is int for row in report["rows"])
    assert sorted(report["rows"], key=lambda row: row["code"]) == [
        {"run_id": "zine", "code": code, "count": 1, "vocab_digest": digest}
        for code in sorted(codes)
    ]


@pytest.mark.parametrize(("label", "allowed"), [*PERMISSIONS.items(), ("pass", True)])
@pytest.mark.parametrize("complete", [False, True], ids=["minimal", "complete"])
def test_one_read_audit(tmp_path: Path, label: str, allowed: bool, complete: bool) -> None:
    """Rejecting the original promotion or going silent on a clean pass fails here."""
    args = _write(tmp_path, _inputs(label, allowed, complete=complete))
    result = _audit_once(tmp_path, args)
    decision = _read(tmp_path, ["verdict", *args]).success()["verdict"]
    assert decision["promotion_disposition"] == label
    assert decision["allowed"] is (allowed and complete)
    expected = "pass" if complete else "incomplete"
    assert decision["disposition"] == (expected if allowed else "block")
    if not allowed:
        assert f"promotion-not-allowed:{label}" in decision["reasons"]
    elif not complete:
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


@pytest.mark.parametrize("label", ["pass", "promote", "report-and-promote", "risk-accepted"])
def test_qualified_pass_keeps_both_findings(tmp_path: Path, label: str) -> None:
    """Neither the named gap nor the stronger claim may collapse into uncoded-pass."""
    files = _inputs(label, True)
    territories = files["coverage"]["territories"]
    territories.append({**territories[0], "territory_id": "printing", "status": "uncovered"})
    args = _write(tmp_path, files)
    decision = _read(tmp_path, ["verdict", *args]).success()["verdict"]
    assert decision["disposition"] == QUALIFIED
    assert decision["allowed"] is False
    assert decision["promotion_disposition"] == label
    assert decision["unknown_territory_ids"] == ["printing"]
    report = _read(tmp_path, [*AUDIT, *args]).success()
    _check_audit(report, ["uncovered-mass-shipped", "verdict-overclaim"])


@pytest.mark.parametrize("label", [*PERMISSIONS, "pass", QUALIFIED, "incomplete"])
def test_rank_comparison_preserves_the_supplied_verdict(label: str) -> None:
    """Compare even the lower ranks with a fixed qualified verdict, without rewriting it."""
    coverage = CoverageMap(
        territories=(territory("reading"), territory("printing", status="uncovered")),
        ratified_position=2,
    )
    subject = replace(
        verdict(disposition=QUALIFIED, unknown=("printing",), promotion=label),
        coverage_digest=coverage.content_digest,
    )
    summary = compose_done(coverage, (), subject, validator="proof")
    before = deepcopy((coverage, subject, summary))
    report = audit_run(
        run_id="zine", coverage=coverage, verdict=subject, composition=summary, handovers=()
    )
    assert (coverage, subject, summary) == before
    assert subject.promotion_disposition == label
    expected = ["uncovered-mass-shipped"]
    if label in ("pass", "promote", "report-and-promote", "risk-accepted"):
        expected.append("verdict-overclaim")
    assert sorted(report.codes) == expected
    assert sorted(row["code"] for row in report.rows()) == expected


def test_promotion_only_label_cannot_be_the_computed_verdict() -> None:
    """Accepting promote in both fields would weaken validation of computed verdicts."""
    coverage = CoverageMap(territories=(territory("reading"),))
    valid = replace(verdict(promotion="pass"), coverage_digest=coverage.content_digest)
    summary = compose_done(coverage, (), valid, validator="proof")
    invalid = replace(valid, disposition="promote")
    with pytest.raises(VerdictError) as refused:
        audit_run(
            run_id="zine", coverage=coverage, verdict=invalid, composition=summary, handovers=()
        )
    assert "promote" in str(refused.value)


@pytest.mark.parametrize("label", ["pass", "promote"])
@pytest.mark.parametrize("omission", ["no-flag", "empty-array", "one-piece"])
def test_missing_assessments_block_the_proof(tmp_path: Path, label: str, omission: str) -> None:
    """A matching frame and four artifacts cannot substitute for the assessments."""
    files = _inputs(label, True)
    missing = PIECES
    if omission == "no-flag":
        del files["assessments"]
    elif omission == "one-piece":
        files["assessments"].pop(1)
        missing = ("poem",)
    else:
        files["assessments"] = []
    args = _write(tmp_path, files)
    payload = _read(tmp_path, ["verdict", *args]).success()
    assert payload["fidelity"]["disposition"] == "unassessed"
    reason = payload["fidelity"]["reason"]
    assert tuple(piece for piece in PIECES if piece in reason) == missing
    assert payload["verdict"]["disposition"] == "block"
    assert payload["verdict"]["allowed"] is False
    _check_audit(_read(tmp_path, [*AUDIT, *args]).success(), [])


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
        second["divergence"] = "Only the final line remains to set"
        yield "partial piece reworded", files
        # A note on a matching delivered assessment must not create a shortfall.
        delivered[0]["divergence"] = "The copy matches the proof"
        files["assessments"] = delivered
        yield "restore delivery with matching wording", files


class ExpectedProof(NamedTuple):
    disposition: str
    fidelity: str
    unserved: list[str]
    uncited: list[str]
    missing: list[str]
    partial: list[str]


def _oracle(files: Documents) -> ExpectedProof:
    """Handwritten four-piece oracle. Only IDs and typed assessments decide delivery."""
    built = {row["deliverable_id"] for row in files["attributions"]}
    human = {row["utterance_id"] for row in files["utterances"] if row["speaker"] == "human"}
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
    return ExpectedProof(disposition, fidelity, unserved, uncited, missing, partial)


def _check_decision(payload: Documents, label: str, expected: ExpectedProof) -> None:
    evidence = payload["fidelity"]
    assert evidence["disposition"] == expected.fidelity
    assert evidence["unserved"] == expected.unserved
    assert evidence["uncited"] == expected.uncited
    assert sorted(evidence["shortfalls"]) == sorted(expected.partial)
    if expected.missing:
        assert [p for p in PIECES if p in evidence["reason"]] == expected.missing
    decision = payload["verdict"]
    assert decision["promotion_disposition"] == label
    assert decision["disposition"] == expected.disposition
    assert decision["allowed"] is (expected.disposition == "pass")


def _evaluate(directory: Path, files: Documents) -> tuple[Reply, Reply]:
    args = _write(directory, files)
    return _read(directory, ["verdict", *args]), _read(directory, [*AUDIT, *args])


@pytest.mark.parametrize("seed", range(10))
def test_proof_orders(tmp_path: Path, seed: int) -> None:
    """A stale verdict, wording-dependent decision or different fresh read must fail."""
    failures = []
    for step, (action, files) in zip(range(50), _orders(seed), strict=True):
        label = files["promotion"]["disposition"]
        expected = _oracle(files)
        try:
            decision, audit = _evaluate(tmp_path / "current", files)
            copied_decision, copied_audit = _evaluate(tmp_path / f"copy-{step}", deepcopy(files))
            payload, copied_payload = decision.success(), copied_decision.success()
            _check_decision(payload, label, expected)
            assert payload["verdict"] == copied_payload["verdict"]
            assert payload["fidelity"] == copied_payload["fidelity"]
            report, copied_report = audit.success(), copied_audit.success()
            _check_audit(report, ["uncoded-pass"] if expected.disposition == "pass" else [])
            for key in ("run_id", "vocab_digest", "codes", "rows"):
                assert report[key] == copied_report[key]
        except AssertionError as error:
            # Run all 50 actions even on the unfixed base. Keep the first failure replayable.
            failures.append((step, action, label, str(error)))
    if failures:
        pytest.fail(f"Seed {seed} had {len(failures)} mismatches. First failure {failures[0]}")
