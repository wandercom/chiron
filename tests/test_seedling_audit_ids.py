"""U-chiron-3644-1 regression for exact run identities in read-only audits.

The ticket counts original IDs once per vocabulary and once per firing code.
The padded-retry finding requires both commands to trim surrounding whitespace.
Expected IDs come from the fixtures, independently of the exported rows. The
PASS predicates and table labels follow test_audit and test_canal_audit_orders.
The shared run_command fixture checks for new files and changed input bytes.
"""

import json
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from random import Random
from subprocess import CompletedProcess

import pytest

from factory_core.audit import (
    AuditError,
    AuditReport,
    audit_run,
    frequency_table,
    vocabulary_digest,
)
from factory_core.evidence import EvidenceIntegrity
from factory_core.handover import Handover, compose_done
from factory_core.manifest import digest_obj
from factory_core.verdict import VERDICT_PASS_ON_COVERED, CoverageMap
from tests.test_audit import composition, handover, territory, verdict
from tests.test_kite_audit_orders import cli_inputs, run_command, wire

UNCODED = "uncoded-pass"
MASS = "uncovered-mass-shipped"
OVERCLAIM = "verdict-overclaim"
GAP = "scope-union-gap"
FRAME = "oracle-frame-untested"
CODE_ORDER = (MASS, OVERCLAIM, GAP, FRAME, UNCODED)


def _completed(texture: str) -> tuple[CoverageMap, Handover]:
    labels = ("green", texture)
    coverage = CoverageMap(territories=(territory("flight"),), verb_ids=labels, ratified_position=1)
    record = handover("leaf", completed=labels, position=2)
    body = record.authority_body()
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    return coverage, replace(record, evidence=evidence)


def _clean_pass(run_id: str, texture: str) -> AuditReport:
    coverage, record = _completed(texture)
    passed = replace(verdict(), coverage_digest=coverage.content_digest)
    done = compose_done(coverage, (record,), passed, validator="validator")
    assert done.reachable, done.reasons
    return audit_run(
        run_id=run_id, coverage=coverage, verdict=passed, composition=done, handovers=(record,)
    )


def _partial_pass(run_id: str, assumed: str) -> AuditReport:
    """The only scenario is unknown, promotion overclaims PASS and ribbed is missing."""
    coverage = CoverageMap(
        territories=(territory("flight", status="uncovered"),), verb_ids=("green", "ribbed")
    )
    partial = VERDICT_PASS_ON_COVERED
    decision = verdict(disposition=partial, unknown=("flight",), promotion="pass")
    done = composition(covered=("green",), missing=("ribbed",), disposition=partial)
    return audit_run(
        run_id=run_id,
        coverage=coverage,
        verdict=replace(decision, coverage_digest=coverage.content_digest),
        composition=replace(done, coverage_digest=coverage.content_digest),
        handovers=(handover("leaf", completed=("green",), assumed=(assumed,)),),
    )


def _row(run_id: str, code: str, digest: str) -> dict[str, object]:
    return {"run_id": run_id, "code": code, "count": 1, "vocab_digest": digest}


def _entry(digest: str, code: str, firings: int, runs: int) -> dict[str, object]:
    return {
        "vocab_digest": digest,
        "code": code,
        "firings": firings,
        "runs_observed": runs,
        "label": f"{code} — {firings} firings across {runs} runs",
    }


@pytest.mark.parametrize("run_id", ["tray-a", "TrAy-A"])
@pytest.mark.parametrize(
    ("assumed", "codes"),
    [
        ("smooth", (MASS, OVERCLAIM, FRAME)),
        ("RiBbEd", (MASS, OVERCLAIM, GAP, FRAME)),
    ],
    ids=["unrelated", "same-label"],
)
def test_only_labels_ignore_case(run_id: str, assumed: str, codes: tuple[str, ...]) -> None:
    """Folding an ID, matching an unrelated assumption or reordering a row loses evidence."""
    report = _partial_pass(run_id, assumed)
    assert report.codes == codes
    assert report.run_id == run_id
    digest = vocabulary_digest()
    assert report.vocab_digest == digest
    assert report.rows() == tuple(_row(run_id, code, digest) for code in codes)


@pytest.mark.parametrize(
    ("supplied", "expected"),
    [("Tray-B", "Tray-B"), ("\ttray-b ", "tray-b")],
    ids=["mixed-case", "padded"],
)
def test_silent_report_keeps_its_id(supplied: str, expected: str) -> None:
    """A blocked run still needs its case preserved and padding removed even without rows."""
    coverage, record = _completed("ribbed")
    blocked = replace(
        verdict(disposition="block", promotion="block"), coverage_digest=coverage.content_digest
    )
    done = compose_done(coverage, (record,), blocked, validator="validator")
    report = audit_run(
        run_id=supplied, coverage=coverage, verdict=blocked, composition=done, handovers=(record,)
    )
    assert report.codes == ()
    assert report.rows() == ()
    assert report.run_id == expected


def _deliveries(seed: int):
    """Each pair contributes two exports, an exact retry and two padded, annotated retries."""
    rng = Random(seed)
    prior = []
    # The first four IDs collide under case folding. The last pair differs in its only byte.
    fixed_pairs = (("tray-a", "tray-A"), ("Tray-a", "Tray-A"), ("a", "A"))
    indices = list(range(10))
    rng.shuffle(indices)
    for index in indices:
        if index < len(fixed_pairs):
            lower, upper = fixed_pairs[index]
        else:
            suffix = f"-{seed}-{index}"
            lower = "pot" + suffix
            upper = rng.choice(("Pot", "pOt", "poT", "POT")) + suffix
        if index % 2 == 0:
            pair = [
                (lower, _clean_pass, "ribbed", (UNCODED,)),
                (upper, _clean_pass, "smooth", (UNCODED,)),
            ]
        else:
            pair = [
                (lower, _partial_pass, "smooth", (MASS, OVERCLAIM, FRAME)),
                (upper, _partial_pass, "RiBbEd", (MASS, OVERCLAIM, GAP, FRAME)),
            ]
        rng.shuffle(pair)
        prior.extend(pair)
        yield pair[0], None, ""
        yield pair[0], None, ""
        # Dropping described rows is observable only if one introduces a new firing.
        yield pair[1], (None, "", "green")[index % 3], ""
        yield rng.choice(pair), "", " "
        yield rng.choice(prior), rng.choice(("green", "ribbed", "smooth")), "\t"


def _tally(by_id: dict[str, set[str]], digest: str) -> tuple[dict[str, object], ...]:
    """Each original ID contributes to every denominator, even for codes it lacks."""
    expected = []
    for code in CODE_ORDER:
        count = sum(code in findings for findings in by_id.values())
        if count:
            expected.append(_entry(digest, code, count, len(by_id)))
    return tuple(expected)


@pytest.mark.parametrize("seed", range(10))
def test_reopened_exports_follow_exact_id_tally(tmp_path: Path, seed: int) -> None:
    """Case collisions, inflated retries and stale reads change the tally at a prefix."""
    path = tmp_path / "rows.json"
    digest = vocabulary_digest()
    by_id: dict[str, set[str]] = defaultdict(set)
    rows = []
    mismatches = []
    for step, (delivery, description, padding) in zip(range(50), _deliveries(seed), strict=True):
        run_id, audit, label, codes = delivery
        by_id[run_id].update(codes)
        report = audit(f"{padding}{run_id}{padding}", label)
        exported = report.rows()
        assert report.codes == codes
        assert report.vocab_digest == digest
        expected_rows = tuple(_row(run_id, code, digest) for code in codes)
        if report.run_id != run_id:
            mismatches.append((step, "report ID", run_id, report.run_id))
        if exported != expected_rows:
            mismatches.append((step, "exported rows", expected_rows, exported))
        for row in exported:
            rows.append(row if description is None else {**row, "description": description})

        expected = _tally(by_id, digest)
        path.write_text(json.dumps(rows), encoding="utf-8")
        reopened = json.loads(path.read_text(encoding="utf-8"))
        for read, batch in (
            ("live", rows),
            ("reopened", reopened),
            ("reread", reopened),
            ("reversed", json.loads(path.read_text(encoding="utf-8"))[::-1]),
        ):
            before = [row.copy() for row in batch]
            table = frequency_table(batch)
            assert batch == before, (step, read)
            if table != expected:
                mismatches.append((step, read, expected, table))
    # Exercise all 50 updates even on the base that collapses the first pair.
    if mismatches:
        step, field, wanted, observed = mismatches[0]
        pytest.fail(
            f"{len(mismatches)} mismatches. At step {step}, {field} expected {wanted!r}, "
            f"got {observed!r}"
        )


def _audit_cli(directory: Path, run_id: str, texture: str) -> CompletedProcess[str]:
    coverage, record = _completed(texture)
    candidate = digest_obj(["green", texture])
    args = ["audit", "--run-id", run_id, "--candidate", candidate]
    args.extend(["--evaluated-position", "100", "--validator", "validator"])
    return run_command(directory, args, cli_inputs(candidate, coverage, [wire(record)]))


def _success(result: CompletedProcess[str]) -> dict:
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return json.loads(result.stdout)


def test_cli_counts_both_exports_in_either_order(tmp_path: Path) -> None:
    """Folding merges distinct runs. Retaining padding misidentifies a retry."""
    digest = vocabulary_digest()
    exports = [
        ("tray-a", _success(_audit_cli(tmp_path, "tray-a", "ribbed"))),
        ("tray-A", _success(_audit_cli(tmp_path, "tray-A", "smooth"))),
        ("tray-A", _success(_audit_cli(tmp_path, " \ttray-A\n ", "smooth"))),
    ]

    directory = tmp_path / "tables"
    directory.mkdir()
    lower, upper, padded = (payload["rows"] for _, payload in exports)
    tables = []
    for rows in (lower + upper, upper + lower, upper + upper, upper + padded):
        result = run_command(directory, ["audit-table"], {"rows": rows})
        tables.append(_success(result)["table"])
    shared = [_entry(digest, UNCODED, 2, 2)]
    once = [_entry(digest, UNCODED, 1, 1)]
    assert tables == [shared, shared, once, once]
    for run_id, payload in exports:
        assert payload["run_id"] == run_id
        assert payload["codes"] == [UNCODED]
        assert payload["vocab_digest"] == digest
        assert payload["rows"] == [_row(run_id, UNCODED, digest)]


@pytest.mark.parametrize("retry_id", ["tray-A", " \ttray-A\n "], ids=["exact", "padded"])
def test_cli_counts_each_code_within_its_vocabulary(tmp_path: Path, retry_id: str) -> None:
    """A retry cannot add a run or repeat a firing, but it can introduce a new code."""
    first, second = "1" * 64, "2" * 64
    # Supply raw IDs directly. A correct exporter would already have removed padding.
    rare = _row(retry_id, OVERCLAIM, first)
    rows = [
        {**_row("tray-a", MASS, first), "description": "smooth"},
        _row("tray-A", MASS, second),
        rare,
        {**_row("tray-A", MASS, first), "description": ""},
        {**rare, "description": "green"},
        _row(retry_id, MASS, first),
        _row(retry_id, MASS, second),
    ]
    expected = [
        _entry(first, MASS, 2, 2),
        _entry(first, OVERCLAIM, 1, 2),
        _entry(second, MASS, 1, 1),
    ]
    for batch in (rows, rows[::-1]):
        before = [row.copy() for row in batch]
        result = run_command(tmp_path, ["audit-table"], {"rows": batch})
        assert _success(result)["table"] == expected
        assert frequency_table(batch) == tuple(expected)
        assert batch == before


@pytest.mark.parametrize("blank", ["", " \t\n"])
def test_blank_id_still_refused(tmp_path: Path, blank: str) -> None:
    """Preserving case must not admit an empty or whitespace-only identity."""
    with pytest.raises(AuditError, match="run_id"):
        _clean_pass(blank, "smooth")
    result = _audit_cli(tmp_path, blank, "smooth")
    assert result.returncode == 2, result
    assert result.stdout == ""
    assert "run_id" in result.stderr
    assert "Traceback" not in result.stderr
    assert '"rows"' not in result.stderr
    assert '"codes"' not in result.stderr


@pytest.mark.parametrize("identity", [" \t", None], ids=["blank", "null"])
def test_malformed_row_refuses_the_entire_table(tmp_path: Path, identity: str | None) -> None:
    """A malformed ID between valid exports cannot produce a partial tally."""
    digest = vocabulary_digest()
    first = _row("tray-a", UNCODED, digest)
    rows = [first, {**first, "run_id": identity}, _row("tray-A", UNCODED, digest)]
    result = run_command(tmp_path, ["audit-table"], {"rows": rows})
    assert result.returncode == 1, result
    assert result.stdout == ""
    assert "malformed row" in result.stderr
    assert "Traceback" not in result.stderr
    assert '"table"' not in result.stderr
    assert "firings" not in result.stderr
