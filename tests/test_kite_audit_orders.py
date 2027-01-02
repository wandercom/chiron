"""U-chiron-2781-1 regression. Only a current assumption explains unfinished work.

In the seeded histories every live claim cuts a rib and none balances it.
The oracle tracks issued changes per ID independently of delivery order.
"""

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from random import Random

import pytest

from factory_core.audit import AuditReport, audit_run, frequency_table, vocabulary_digest
from factory_core.evidence import EvidenceIntegrity
from factory_core.handover import DoneComposition, Handover, HandoverScope, compose_done
from factory_core.manifest import digest_obj
from factory_core.verdict import VERDICT_PASS_ON_COVERED, CoverageMap, Verdict
from tests.test_audit import composition, handover, territory, verdict

PLAIN = "uncoded-pass"
GAP = "scope-union-gap"


def signed(key: str, position: int, action: str, *, assumed_verb: str = "balance") -> Handover:
    withdrawn = action == "withdraw"
    completed_verb = "cut" if action == "assume" else action
    record = Handover(
        handover_id=key,
        from_seat="coder",
        claim="reopen" if withdrawn else completed_verb,
        scope=HandoverScope(
            completed=() if withdrawn else (completed_verb,),
            assumed_in_scope_by_others=(assumed_verb,) if action == "assume" else (),
        ),
        ledger_position=position,
        retracts=withdrawn,
        forcing_event_digest=digest_obj([key, position, "reopen"]) if withdrawn else "",
    )
    body = record.authority_body()
    evidence = EvidenceIntegrity(body=body, claimed_digest=digest_obj(body))
    assert evidence.verifies_binding(body)
    return replace(record, evidence=evidence)


@pytest.fixture
def coverage() -> CoverageMap:
    return CoverageMap(
        territories=(territory("flight"),), verb_ids=("cut", "balance"), ratified_position=1
    )


def audit(
    coverage: CoverageMap,
    records: tuple[Handover, ...],
    *,
    run_id: str = "kite",
    decision: Verdict | None = None,
) -> tuple[DoneComposition, AuditReport]:
    if decision is None:
        decision = verdict()
    subject = replace(decision, coverage_digest=coverage.content_digest)
    summary = compose_done(coverage, records, subject, validator="validator")
    before = subject.to_dict(), summary.to_dict()
    report = audit_run(
        run_id=run_id,
        coverage=coverage,
        verdict=subject,
        composition=summary,
        handovers=records,
    )
    assert (subject.to_dict(), summary.to_dict()) == before
    return summary, report


def assert_unfinished(summary: DoneComposition, *, cut: bool) -> None:
    """Silencing the gap by granting completion would be a different defect."""
    assert summary.verdict_disposition == "pass"
    assert summary.covered_verbs == (("cut",) if cut else ()), summary.reasons
    assert summary.missing_verbs == (("balance",) if cut else ("balance", "cut"))
    assert summary.reachable is False
    assert summary.token == ""


def expected_row(code: str, run_id: str = "kite") -> dict[str, object]:
    return {"run_id": run_id, "code": code, "count": 1, "vocab_digest": vocabulary_digest()}


def single_code(report: AuditReport) -> str:
    """The one code must survive storage and counting as one firing in one run."""
    (code,) = report.codes
    assert report.run_id == "kite"
    assert len(report.vocab_digest) == 64
    assert report.vocab_digest == vocabulary_digest()
    assert report.rows() == (expected_row(code),)
    (entry,) = frequency_table(report.rows())
    assert entry["vocab_digest"] == report.vocab_digest
    assert (entry["code"], entry["firings"], entry["runs_observed"]) == (code, 1, 1)
    return code


@pytest.mark.parametrize("action", ["cut", "withdraw"])
@pytest.mark.parametrize(
    "order", [(0, 1), (1, 0), (0, 1, 1, 0)], ids=["forward", "reverse", "retry"]
)
def test_obsolete_assumption_matches_current_claim_alone(coverage, action, order):
    """An old assumption must not turn an ordinary omission into a shared gap."""
    pair = (signed("rib", 1, "assume"), signed("rib", 2, action))
    compact, current = audit(coverage, (pair[1],))
    assert_unfinished(compact, cut=action == "cut")
    assert single_code(current) == PLAIN
    summary, replay = audit(coverage, tuple(pair[i] for i in order))
    assert_unfinished(summary, cut=action == "cut")
    assert "assumed-but-unclaimed:rib:balance" not in summary.reasons
    if action == "withdraw":
        assert f"handover-retracted:rib:{pair[1].forcing_event_digest}" in summary.reports
    assert single_code(replay) == PLAIN
    assert replay.rows() == current.rows()


def histories(seed: int):
    """Issue changes in ledger order. A retry delivers old evidence without issuing work."""
    rng = Random(seed)
    history: list[Handover] = []
    live: dict[str, str] = {}
    for position in range(1, 51):
        # Seed 4 opens with rib assuming balance and then dropping that assumption.
        choices = [("spar", "cut"), ("rib", "assume"), ("rib", "cut"), ("spar", "assume")]
        choices.extend((key, "withdraw") for key in live)
        if history:
            choices.append(("", "retry"))
        key, action = rng.choice(choices)
        if action == "retry":
            history.append(rng.choice(history))
        else:
            history.append(signed(key, position, action))
            if action == "withdraw":
                del live[key]
            else:
                live[key] = action

        yield position, tuple(history), live.copy()


@pytest.mark.parametrize("seed", range(4, 14))
def test_each_delivery_tracks_live_assumptions(coverage, seed):
    """A late delivery or retry must never undo the newest change for its ID."""
    expected = []
    observed = []
    for position, history, live in histories(seed):
        code = GAP if "assume" in live.values() else PLAIN
        for order, records in (("forward", history), ("reverse", history[::-1])):
            summary, report = audit(coverage, records)
            assert_unfinished(summary, cut=bool(live))
            expected.append((position, order, code))
            observed.append((position, order, single_code(report)))
    assert observed == expected


@pytest.mark.parametrize("other_id", ["spar", "spar:left"])
@pytest.mark.parametrize(("update", "code"), [(None, GAP), ("cut", PLAIN), ("withdraw", PLAIN)])
def test_typed_assumption_ignores_punctuation_in_another_id(coverage, other_id, update, code):
    """W5/C1 regression. An unrelated ID cannot hide a current Balance or revive an old one."""
    rib = signed("rib", 1, "assume", assumed_verb="Balance")
    assert rib.scope.assumed_in_scope_by_others == ("Balance",)
    history = (rib, signed(other_id, 2, "cut"))
    if update is not None:
        history += (signed("rib", 3, update),)
    for records in (history, history[::-1]):
        summary, report = audit(coverage, records)
        assert_unfinished(summary, cut=True)
        assert single_code(report) == code


@pytest.mark.parametrize(("other_action", "code"), [("cut", PLAIN), ("assume", GAP)])
def test_disputed_position_cannot_supply_an_assumption_or_cancel_another(
    coverage, other_action, code
):
    """A tie disqualifies rib alone. Neither an older claim nor a retry breaks it."""
    old = signed("rib", 1, "assume")
    disputed = signed("rib", 2, "assume")
    contrary = signed("rib", 2, "cut")
    other = signed("spar", 3, other_action)
    history = (old, disputed, disputed, contrary, other)
    for records in (history, history[::-1]):
        summary, report = audit(coverage, records)
        assert_unfinished(summary, cut=True)
        assert "handover-position-conflict:rib:2" in summary.reasons
        assert single_code(report) == code


def test_higher_verified_assumption_supersedes_a_dispute(coverage):
    """A conflict below the current position must not silence a genuine gap."""
    latest = signed("rib", 3, "assume")
    records = (latest, signed("rib", 2, "cut"), signed("rib", 2, "withdraw"), latest)
    summary, report = audit(coverage, records)
    assert_unfinished(summary, cut=True)
    assert "handover-position-conflict:rib:2" not in summary.reasons
    assert single_code(report) == GAP


def test_distinct_id_keeps_its_assumption_and_retries_count_once(coverage, tmp_path):
    """A later claim for spar cannot supersede rib or add another observed run."""
    rib = signed("rib", 1, "assume")
    spar = signed("spar", 2, "cut")
    summary, gap = audit(coverage, (rib, spar))
    assert_unfinished(summary, cut=True)
    assert "assumed-but-unclaimed:rib:balance" in summary.reasons
    assert single_code(gap) == GAP
    _, retry = audit(coverage, (spar, rib, rib))
    assert retry.rows() == gap.rows()
    _, plain = audit(coverage, (spar,), run_id="glider")
    _, other = audit(coverage, (rib,), run_id="sail")
    assert plain.rows() == (expected_row(PLAIN, "glider"),)
    assert other.rows() == (expected_row(GAP, "sail"),)
    rows = gap.rows() + retry.rows() + plain.rows() + other.rows()
    result = run_command(tmp_path, ["audit-table"], {"rows": rows})
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    for table in (frequency_table(rows), json.loads(result.stdout)["table"]):
        assert sorted((r["code"], r["firings"], r["runs_observed"]) for r in table) == [
            (GAP, 2, 3),
            (PLAIN, 1, 3),
        ]
        assert {r["vocab_digest"] for r in table} == {vocabulary_digest()}


def test_live_assumption_must_name_the_missing_verb(coverage):
    """An unrelated assumption about trim cannot explain a missing balance."""
    old = signed("rib", 1, "assume")
    current = signed("rib", 2, "assume", assumed_verb="trim")
    summary, report = audit(coverage, (old, current))
    assert_unfinished(summary, cut=True)
    assert "assumed-but-unclaimed:rib:trim" in summary.reasons
    assert single_code(report) == PLAIN


@pytest.mark.parametrize("remaining", [(), ("trim",)], ids=["complete", "other-verb-missing"])
def test_completed_assumed_verb_is_no_longer_a_gap(coverage, remaining):
    """Once balance is covered, only the remaining work can prevent completion."""
    coverage = replace(coverage, verb_ids=(*coverage.verb_ids, *remaining))
    summary, report = audit(coverage, (signed("rib", 1, "assume"), signed("spar", 2, "balance")))
    assert summary.verdict_disposition == "pass"
    assert summary.covered_verbs == ("balance", "cut")
    assert summary.missing_verbs == remaining
    assert summary.reachable is (not remaining)
    assert summary.token == ("" if remaining else "__DONE__")
    assert single_code(report) == PLAIN


@pytest.mark.parametrize("fault", ["edited", "wrong-digest", "missing"])
@pytest.mark.parametrize(
    ("first", "later", "code"), [("assume", "withdraw", GAP), ("cut", "assume", PLAIN)]
)
def test_invalid_higher_evidence_cannot_change_an_assumption(coverage, first, later, code, fault):
    """An unverified update cannot erase or add a gap in an evidence-bound history."""
    update = signed("rib", 2, later)
    assert update.evidence is not None
    if fault == "edited":
        altered = replace(update, claim="edited")
    elif fault == "wrong-digest":
        altered = replace(update, evidence=replace(update.evidence, claimed_digest=digest_obj("x")))
    else:
        altered = replace(update, evidence=None)
    original = signed("rib", 1, first)
    reason = "missing" if fault == "missing" else "invalid"
    for records in ((original, altered), (altered, original)):
        summary, report = audit(coverage, records)
        assert_unfinished(summary, cut=True)
        assert f"handover-evidence-{reason}:rib" in summary.reasons
        assert single_code(report) == code


def test_rejected_evidence_alone_is_not_a_bare_scope_snapshot(coverage):
    """Having no verified claims cannot turn a rejected assumption into a current one."""
    rejected = replace(signed("rib", 1, "assume"), claim="edited")
    summary, report = audit(coverage, (rejected,))
    assert_unfinished(summary, cut=False)
    assert "handover-evidence-invalid:rib" in summary.reasons
    assert single_code(report) == PLAIN


@pytest.mark.parametrize(
    ("assumed", "code"), [(("balance",), GAP), (("trim",), PLAIN), ((), PLAIN)]
)
def test_bare_scope_snapshot_still_reports_current_assumption(coverage, assumed, code):
    """Older callers can supply the scope without evidence or composition diagnostics."""
    summary = composition(covered=("cut",), missing=("balance",))
    report = audit_run(
        run_id="kite",
        coverage=coverage,
        verdict=replace(verdict(), coverage_digest=coverage.content_digest),
        composition=replace(summary, coverage_digest=coverage.content_digest),
        handovers=(handover("rib", completed=("cut",), assumed=assumed),),
    )
    assert single_code(report) == code


@pytest.mark.parametrize(
    ("key", "extra"), [("rib", ()), ("spar", (GAP,))], ids=["superseded", "active"]
)
def test_other_pass_codes_survive_supersession(coverage, key, extra):
    """Other findings must coexist with a real gap and survive removal of a stale one."""
    uncovered = replace(coverage, territories=(territory("flight", status="uncovered"),))
    partial = verdict(disposition=VERDICT_PASS_ON_COVERED, unknown=("flight",), promotion="pass")
    records = (signed("rib", 1, "assume"), signed(key, 2, "cut"))
    _, report = audit(uncovered, records, decision=partial)
    expected = ["oracle-frame-untested", "uncovered-mass-shipped", "verdict-overclaim", *extra]
    assert sorted(report.codes) == sorted(expected)
    assert sorted(report.rows(), key=lambda row: row["code"]) == [
        expected_row(code) for code in sorted(expected)
    ]
    table = frequency_table(report.rows())
    assert sorted((r["code"], r["firings"], r["runs_observed"]) for r in table) == [
        (code, 1, 1) for code in sorted(expected)
    ]


def test_non_pass_stays_silent_even_with_a_live_assumption(coverage):
    """A blocked verdict cannot enter the pass denominator."""
    blocked = verdict(disposition="block", promotion="block")
    _, report = audit(coverage, (signed("rib", 1, "assume"),), decision=blocked)
    assert report.codes == ()
    assert report.rows() == ()


def wire(record: Handover):
    assert record.evidence is not None
    return {**record.authority_body(), "evidence": record.evidence.to_dict()}


def cli_inputs(candidate, coverage, handovers):
    frame = {
        "first_line": "yes",
        "artifact_digest": candidate,
        "scenario_instance_digest": digest_obj("flight"),
    }
    return {
        "coverage": coverage.to_dict(),
        "promotion": {"allowed": True, "disposition": "pass"},
        "frame-check": {**frame, "evidence": {"body": frame, "claimed_digest": digest_obj(frame)}},
        "deliverables": [
            {"deliverable_id": "wing", "directive_ref": "request", "summary": "cut a wing"}
        ],
        "assessments": [{"deliverable_id": "wing", "disposition": "delivered"}],
        "attributions": [{"deliverable_id": "wing", "artifact_ref": "pattern"}],
        "utterances": [
            {
                "utterance_id": "request",
                "speaker": "human",
                "position": 1,
                "line_digest": digest_obj("cut a wing"),
            }
        ],
        "handovers": handovers,
    }


def run_audit_cli(
    directory: Path, coverage: CoverageMap, handovers
) -> subprocess.CompletedProcess[str]:
    candidate = digest_obj("kite")
    inputs = cli_inputs(candidate, coverage, handovers)
    args = ["audit", "--run-id", "kite", "--candidate", candidate]
    args.extend(["--evaluated-position", "100", "--validator", "validator"])
    return run_command(directory, args, inputs)


def run_command(
    directory: Path, args: list[str], inputs: dict[str, object]
) -> subprocess.CompletedProcess[str]:
    """Run from the fixture alone and check that only the original inputs remain."""
    argv = [sys.executable, "-B", "-P", "-s", "-m", "factory_runtime.cli", *args]
    originals = {}
    for name, data in inputs.items():
        path = directory / f"{name}.json"
        originals[path] = json.dumps(data).encode()
        path.write_bytes(originals[path])
        argv.extend([f"--{name}", path.name])
    result = subprocess.run(
        argv,
        cwd=directory,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert set(directory.iterdir()) == set(originals)
    for path, original in originals.items():
        assert path.read_bytes() == original
    return result


@pytest.mark.parametrize(
    ("key", "action", "code"),
    [("rib", "cut", PLAIN), ("rib", "withdraw", PLAIN), ("spar", "cut", GAP)],
)
@pytest.mark.parametrize("order", [(0, 1), (1, 0, 0)], ids=["forward", "reverse-retry"])
def test_cli_reports_only_current_assumptions(tmp_path, coverage, key, action, code, order):
    """Replaying an earlier delivery through --handovers cannot revive its assumption."""
    pair = (wire(signed("rib", 1, "assume")), wire(signed(key, 2, action)))
    result = run_audit_cli(tmp_path, coverage, [pair[i] for i in order])
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["run_id"] == "kite"
    # Even a real gap exits successfully. The explanatory wording can vary.
    assert "gating" in payload
    assert payload["vocab_digest"] == vocabulary_digest()
    assert payload["codes"] == [code]
    assert payload["rows"] == [expected_row(code)]


@pytest.mark.parametrize(("good_pos", "bad_pos"), [(1, 2), (2, 1)], ids=["current", "obsolete"])
def test_cli_refuses_malformed_handover_without_partial_report(
    tmp_path, coverage, good_pos, bad_pos
):
    """Even an obsolete claim cannot both complete and explicitly exclude cut."""
    body = signed("rib", bad_pos, "cut").authority_body()
    body["scope"]["explicitly_excluded"] = ["cut"]
    bad = {**body, "evidence": {"body": body, "claimed_digest": digest_obj(body)}}
    result = run_audit_cli(tmp_path, coverage, [wire(signed("rib", good_pos, "assume")), bad])
    assert result.returncode == 2, result
    assert result.stdout == ""
    assert "handover" in result.stderr.lower()
    assert '"rows"' not in result.stderr
    assert '"codes"' not in result.stderr
    assert "Traceback" not in result.stderr
