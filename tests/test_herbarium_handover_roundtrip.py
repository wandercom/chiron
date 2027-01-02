"""U-chiron-2622-1 regression. Reopening must preserve the facts bound by evidence.

Each handover completes exactly one fern. A replay adds no new work, and no
handover covers moss, so even a passing verdict cannot authorize completion.
"""

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from random import Random

import pytest

from factory_core.evidence import EvidenceIntegrity
from factory_core.handover import Handover, HandoverError, HandoverScope, compose_done
from factory_core.manifest import digest_obj
from factory_core.verdict import CoverageMap
from tests.test_audit import territory, verdict

FERNS = ("fern-1", "fern-l")
REQUIRED = (*FERNS, "moss")


def signed(item, preconditions=(), *, position=100, assumed=()):
    record = Handover(
        handover_id=item,
        from_seat="coder",
        claim="specimen filed",
        scope=HandoverScope(completed=(item,), assumed_in_scope_by_others=assumed),
        ledger_position=position,
        preconditions_for_next=preconditions,
    )
    body = record.authority_body()
    # Check the writer independently. Normalizing both sides would hide a lost spelling.
    assert body["preconditions_for_next"] == sorted(preconditions)
    return replace(record, evidence=EvidenceIntegrity(body=body, claimed_digest=digest_obj(body)))


def wire(record):
    assert record.evidence is not None
    return {
        **record.authority_body(),
        "evidence": {
            "body": record.evidence.body,
            "claimed_digest": record.evidence.claimed_digest,
        },
    }


def coverage_for(required):
    return CoverageMap(
        territories=(territory("catalogue"),), verb_ids=required, ratified_position=1
    )


def compose(records, required=REQUIRED):
    coverage = coverage_for(required)
    passed = replace(verdict(), coverage_digest=coverage.content_digest)
    return compose_done(coverage, tuple(records), passed, validator="validator")


def assert_credit(result, finished, *issues):
    pending = tuple(sorted(set(REQUIRED) - set(finished)))
    assert result.covered_verbs == tuple(sorted(finished)), result.reasons
    assert result.missing_verbs == pending
    gaps = [f"verb-uncovered-by-handover:{item}" for item in pending]
    assert sorted(result.reasons) == sorted([*gaps, *issues])
    assert result.verdict_disposition == "pass"
    assert result.reachable is False
    assert result.token == ""


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("spelling", ["Dry", "dry"])
def test_reopened_credit_survives_staging_reordering_and_replay(seed, spelling):
    """Losing either fern or crediting its lookalike early changes the coverage."""
    rng = Random(seed)
    required = tuple(rng.sample(REQUIRED, len(REQUIRED)))
    first, second = rng.sample(FERNS, 2)
    records = {
        "fern-1": signed("fern-1", (spelling,), position=rng.randint(10, 99)),
        "fern-l": signed("fern-l", position=rng.randint(100, 199)),
    }
    before = compose(records.values(), required)
    assert_credit(before, FERNS)
    saved = {item: json.dumps(wire(record)) for item, record in records.items()}

    staged = [Handover.from_dict(json.loads(saved[first]))]
    partial = compose(staged, required)
    staged.append(Handover.from_dict(json.loads(saved[second])))
    after = compose(staged, required)
    assert_credit(after, FERNS)
    assert_credit(partial, (first,))
    assert partial == compose([records[first]], required)

    fresh = [Handover.from_dict(json.loads(saved[item])) for item in (second, first)]
    assert before == after == compose(fresh, required)
    assert compose([*fresh, *staged], required) == before
    for item, reopened in zip((first, second), staged, strict=True):
        assert reopened.preconditions_for_next == records[item].preconditions_for_next
        assert wire(reopened) == json.loads(saved[item])
        assert reopened.evidence.verifies_binding(reopened.authority_body()) is True


def test_distinct_spellings_whitespace_and_repetitions_survive_reopening():
    """Trimming, folding or deduplicating changes the signed collection."""
    entries = ("dry", " Dry\t", "Dry", "Dry", "", "  ", "press\nFlat", "moss")
    record = signed("fern-1", entries)
    reopened = Handover.from_dict(json.loads(json.dumps(wire(record))))
    assert reopened.preconditions_for_next == tuple(sorted(entries))
    assert reopened.authority_body() == record.authority_body()
    assert reopened.evidence.verifies_binding(record.authority_body()) is True
    assert_credit(compose([reopened, signed("fern-l")]), FERNS)


@pytest.mark.parametrize(
    ("original", "edited"),
    [
        (("Dry",), "dry"),
        (("dry",), "Dry"),
        (("Dry",), "Wet"),
        ((" dry ",), "dry"),
        (("dry", "dry"), "dry"),
    ],
    ids=["lowered", "capitalized", "different-value", "trimmed", "removed-repeat"],
)
def test_edit_with_original_evidence_loses_only_its_own_credit(original, edited):
    """A valid original digest cannot vouch for a changed precondition."""
    first = signed("fern-1", original)
    other = signed("fern-l")
    assert_credit(compose([first, other]), FERNS)
    raw = json.loads(json.dumps(wire(first)))
    raw["preconditions_for_next"] = [edited]
    changed = Handover.from_dict(raw)
    result = compose([other, changed])
    assert_credit(result, ("fern-l",), "handover-evidence-invalid:fern-1")
    assert changed.preconditions_for_next == (edited,)
    assert changed.evidence.verifies_binding(first.authority_body()) is True
    assert changed.evidence.verifies_binding(changed.authority_body()) is False


def test_reopening_does_not_repair_a_wrong_digest():
    """Matching body fields alone cannot replace a valid digest."""
    other = signed("fern-l")
    raw = wire(signed("fern-1", ("dry",)))
    raw["evidence"]["claimed_digest"] = other.evidence.claimed_digest
    reopened = Handover.from_dict(json.loads(json.dumps(raw)))
    assert reopened.evidence.body == reopened.authority_body()
    assert reopened.evidence.verify() is False
    assert_credit(compose([reopened, other]), ("fern-l",), "handover-evidence-invalid:fern-1")


@pytest.mark.parametrize(
    "entries",
    [["Dry", None, "dry"], [False], [7, "Dry"], ["Dry", 1.5], [["Dry"]], [{"label": "Dry"}]],
    ids=["null", "boolean", "integer", "fraction", "array", "object"],
)
def test_non_string_precondition_is_refused(entries):
    """Silently dropping or stringifying a non-string would admit malformed input."""
    raw = wire(signed("fern-1", ("Dry",)))
    raw["preconditions_for_next"] = entries
    with pytest.raises(HandoverError):
        Handover.from_dict(raw)


def cli_inputs(command, candidate, handovers):
    """Supply a complete request so missing verdict inputs cannot hide a handover error."""
    frame = {
        "first_line": "yes",
        "artifact_digest": candidate,
        "scenario_instance_digest": digest_obj("press"),
    }
    return {
        "coverage": coverage_for(REQUIRED).to_dict(),
        "promotion": {"allowed": True, "disposition": "pass" if command == "audit" else "promote"},
        "frame-check": {**frame, "evidence": {"body": frame, "claimed_digest": digest_obj(frame)}},
        "deliverables": [
            {"deliverable_id": "file", "directive_ref": "request-1", "summary": "file specimens"}
        ],
        "assessments": [{"deliverable_id": "file", "disposition": "delivered"}],
        "attributions": [{"artifact_ref": "index", "deliverable_id": "file"}],
        "utterances": [
            {
                "utterance_id": "request-1",
                "speaker": "human",
                "position": 1,
                "line_digest": digest_obj("file specimens"),
            }
        ],
        "handovers": handovers,
    }


def run_cli(directory, command, handovers):
    candidate = digest_obj("catalogue")
    inputs = cli_inputs(command, candidate, handovers)
    argv = [sys.executable, "-B", "-P", "-s", "-m", "factory_runtime.cli", command]
    argv.extend(
        ["--candidate", candidate, "--evaluated-position", "1000", "--validator", "validator"]
    )
    if command == "audit":
        argv.extend(["--run-id", "shelf-1"])
    files = {}
    for option, data in inputs.items():
        path = directory / f"{option}.json"
        files[path] = json.dumps(data).encode()
        path.write_bytes(files[path])
        argv.extend([f"--{option}", path.name])
    result = subprocess.run(
        argv,
        cwd=directory,
        env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert set(directory.iterdir()) == set(files)
    for path, contents in files.items():
        assert path.read_bytes() == contents
    return result


@pytest.mark.parametrize("spelling", ["Dry", "dry"])
def test_verdict_cli_reports_only_moss_pending(tmp_path, spelling):
    """A successful evaluation must show both credits and withhold the done token."""
    records = [wire(signed("fern-1", (spelling,))), wire(signed("fern-l"))]
    result = run_cli(tmp_path, "verdict", records)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["verdict"]["disposition"] == "pass"
    summary = payload["composition"]
    assert summary["covered_verbs"] == list(FERNS)
    assert summary["missing_verbs"] == ["moss"]
    assert summary["reasons"] == ["verb-uncovered-by-handover:moss"]
    assert summary["reachable"] is False
    assert summary["token"] == ""
    assert "done_attestation_subject_digest" not in payload


@pytest.mark.parametrize(
    ("assumed", "code"), [("fern-1", "uncoded-pass"), ("moss", "scope-union-gap")]
)
def test_audit_cli_distinguishes_covered_and_pending_assumptions(tmp_path, assumed, code):
    """Only an assumption about the unclaimed moss should generate a scope gap."""
    records = [wire(signed("fern-1", ("Dry",))), wire(signed("fern-l", assumed=(assumed,)))]
    result = run_cli(tmp_path, "audit", records)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["codes"] == [code]
    [row] = payload["rows"]
    assert row["run_id"] == "shelf-1"
    assert row["code"] == code
    assert row["count"] == 1
    assert len(row["vocab_digest"]) == 64


@pytest.mark.parametrize("command", ["verdict", "audit"])
def test_cli_refuses_malformed_preconditions_without_partial_output(tmp_path, command):
    """A bad entry must produce a controlled refusal, never a result or a traceback."""
    bad = wire(signed("fern-1", ("Dry",)))
    bad["preconditions_for_next"] = ["Dry", 7]
    result = run_cli(tmp_path, command, [wire(signed("fern-l")), bad])
    assert result.returncode == 2, result
    assert result.stdout == ""
    assert "refused" in result.stderr.lower()
    assert "Traceback" not in result.stderr
