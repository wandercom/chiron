"""U-chiron-2689-1 regression tests for journal request identity.

One assessment cannot clear two requests that share a deliverable ID. The
ticket supplies the two-request example and the distinct-ID outcomes. The
same rules apply after reordering, rereading or copying a journal.

The controls use the unchecked-citation rule from test_fidelity and the
report contracts exercised in test_verdict_cli and test_audit.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from random import Random
from time import monotonic

import pytest

from factory_core.fidelity import (
    FIDELITY_UNASSESSED,
    Assessment,
    Attribution,
    Deliverable,
    FidelityError,
    render,
)
from factory_core.manifest import digest_obj

EAST = "east/a.md"
WEST = "west/b.md"
AUTHORIZED = frozenset({EAST, WEST})
CANDIDATE = "sha256:" + "c" * 64

Journal = tuple[list[Deliverable], list[Assessment], list[Attribution], frozenset[str]]
Outcome = type[FidelityError] | tuple[str, tuple[str, ...], bool]


def _journal(
    second_id: str, *, complete: bool = False
) -> tuple[list[Deliverable], list[Assessment], list[Attribution]]:
    requests = [Deliverable("g", EAST, "# Mist"), Deliverable(second_id, WEST, "# Pool")]
    assessments = [Assessment("g", "delivered")]
    work = [Attribution(EAST, "g")]
    if complete:
        assessments.append(Assessment(second_id, "delivered"))
        work.append(Attribution(WEST, second_id))
    return requests, assessments, work


def _assert_identifies(message: str, *ids: str) -> None:
    # All fixture IDs are alphanumeric. A letter inside a word cannot identify "g".
    tokens = set(re.findall(r"[A-Za-z0-9]+", message))
    assert set(ids) <= tokens, message


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
@pytest.mark.parametrize(
    "refs", [AUTHORIZED, None, frozenset()], ids=["cited", "unchecked", "unauthorized"]
)
def test_one_delivery_cannot_clear_two_requests(
    reverse: bool, refs: frozenset[str] | None
) -> None:
    """Neither request order nor a failed citation check may hide the collision."""
    requests, assessments, work = _journal("g")
    if reverse:
        requests.reverse()
    with pytest.raises(FidelityError) as rejected:
        render(requests, assessments, work, refs)
    _assert_identifies(str(rejected.value), "g")


def test_identical_entries_are_still_duplicate_ids() -> None:
    """Collapsing equal records would silently discard a journal entry."""
    requests, assessments, work = _journal("g")
    with pytest.raises(FidelityError) as rejected:
        render([requests[0], requests[0]], assessments, work, AUTHORIZED)
    _assert_identifies(str(rejected.value), "g")


def test_identifies_every_repeated_id_before_reporting_missing_work() -> None:
    """An early scope-drift result or a first-collision-only error loses evidence."""
    ids = ["mist43", "pool81", "rain9", "pool81", "mist43", "pool81"]
    requests = [Deliverable(key, f"rain/{i}.md", f"# Drop {i}") for i, key in enumerate(ids)]
    refs = frozenset(item.directive_ref for item in requests)
    with pytest.raises(FidelityError) as rejected:
        render(requests, [], [], refs)
    _assert_identifies(str(rejected.value), "mist43", "pool81")


def test_changing_only_the_second_id_exposes_the_unserved_request() -> None:
    """The eastern work cannot make the distinct western request disappear."""
    result = render(*_journal("b"), AUTHORIZED)
    assert result.disposition == "scope-drift"
    assert result.unserved == ("b",)
    assert result.may_reach_done is False


@pytest.mark.parametrize("shared_text", [False, True], ids=["separate", "same-citation-and-text"])
def test_distinct_requests_with_their_own_work_can_reach_done(shared_text: bool) -> None:
    """Treating the citation or summary as the ID would reject a valid delivery."""
    requests, assessments, work = _journal("b", complete=True)
    if shared_text:
        requests[1] = Deliverable("b", EAST, "# Mist")
    result = render(requests, assessments, work, AUTHORIZED)
    assert result.disposition == "delivers"
    assert result.unserved == result.shortfalls == result.uncited == result.unasked == ()
    assert result.may_reach_done is True


def test_distinct_ids_do_not_bypass_unchecked_citations() -> None:
    """Valid IDs alone cannot grant completion without a citation check."""
    result = render(*_journal("b", complete=True), None)
    assert result.disposition == FIDELITY_UNASSESSED
    assert result.may_reach_done is False


def _seeded_journals(seed: int) -> Iterator[tuple[Journal, str, Outcome]]:
    """Ten journals per seed, each read five ways with the same expected outcome."""
    rng = Random(seed)
    for group in range(10):
        ids = [f"rain{seed}x{group}x{i}" for i in range(rng.randint(2, 9))]
        # Only the last request varies. All preceding ones have their own work.
        covered = ids[:-1]
        if group % 3 == 0:
            ids[-1] = rng.choice(covered)
            expected: Outcome = FidelityError
        elif group % 3 == 1:
            expected = ("scope-drift", (ids[-1],), False)
        else:
            covered = ids
            expected = ("delivers", (), True)

        requests = [Deliverable(key, f"{i}.md", f"# Drop {i}") for i, key in enumerate(ids)]
        assessments = [Assessment(key, "delivered") for key in covered]
        work = [Attribution(f"{i}.md", key) for i, key in enumerate(covered)]
        refs = frozenset(item.directive_ref for item in requests)
        original = (requests, assessments, work, refs)
        reverse = (requests[::-1], assessments, work, refs)
        shuffled = (rng.sample(requests, len(requests)), assessments, work, refs)
        for journal in (original, original, reverse, shuffled, deepcopy(original)):
            yield journal, ids[-1], expected


def test_seeded_journal_reads() -> None:
    """A collision anywhere must survive retries, permutations and fresh copies."""
    start = monotonic()
    mismatches = []
    for seed in range(10):
        for action, (journal, key, expected) in zip(range(50), _seeded_journals(seed), strict=True):
            try:
                result = render(*journal)
            except FidelityError as error:
                _assert_identifies(str(error), key)
                observed: Outcome = FidelityError
            else:
                observed = (result.disposition, result.unserved, result.may_reach_done)
            if observed != expected:
                mismatches.append((seed, action, key, expected, observed))

    # Exercise all 10 x 50 actions even on the unfixed base.
    assert monotonic() - start < 30
    if mismatches:
        seed, action, key, expected, observed = mismatches[0]
        pytest.fail(
            f"{len(mismatches)} incorrect reads. At seed {seed}, action {action}, "
            f"ID {key!r} expected {expected!r} and got {observed!r}"
        )


def _cli_inputs(command: str, second_id: str, complete: bool) -> dict[str, object]:
    """Valid frame evidence keeps unrelated failures from withholding completion."""
    frame = {
        "first_line": "yes",
        "artifact_digest": CANDIDATE,
        "scenario_instance_digest": digest_obj("rainfall"),
    }
    covered = [("mist43", EAST)]
    if complete:
        covered.append((second_id, WEST))
    return {
        "deliverables": [
            {"deliverable_id": "mist43", "directive_ref": EAST, "summary": "# Mist"},
            {"deliverable_id": second_id, "directive_ref": WEST, "summary": "# Pool"},
        ],
        "assessments": [{"deliverable_id": key, "disposition": "delivered"} for key, _ in covered],
        "attributions": [{"artifact_ref": ref, "deliverable_id": key} for key, ref in covered],
        "utterances": [
            {
                "utterance_id": ref,
                "speaker": "human",
                "position": position,
                "line_digest": "sha256:" + digit * 64,
            }
            for position, (ref, digit) in enumerate([(EAST, "a"), (WEST, "b")], start=1)
        ],
        "coverage": {
            "territories": [
                {
                    "territory_id": "rainfall",
                    "kind": "scenario",
                    "status": "covered",
                    "declared_by": "ratification",
                    "declaration_position": 10,
                }
            ],
            "adequacy": [],
            "verb_ids": ["record-rain"],
            "ratified_position": 1,
        },
        "promotion": {
            "allowed": True,
            "disposition": "pass" if command == "audit" else "promote",
        },
        "frame-check": {
            **frame,
            "evidence": {"body": frame, "claimed_digest": digest_obj(frame)},
        },
    }


def _run_cli(
    tmp_path: Path, command: str, second_id: str, *, complete: bool = False
) -> subprocess.CompletedProcess[bytes]:
    args = [
        command,
        "--candidate",
        CANDIDATE,
        "--evaluated-position",
        "100",
        "--validator",
        "validator-seat",
    ]
    if command == "audit":
        args.extend(["--run-id", "rainfall"])
    originals = {}
    for option, payload in _cli_inputs(command, second_id, complete).items():
        path = tmp_path / f"{option}.json"
        originals[path] = json.dumps(payload).encode("utf-8")
        path.write_bytes(originals[path])
        args.extend([f"--{option}", path.name])

    process = subprocess.run(
        [sys.executable, "-B", "-P", "-s", "-m", "factory_runtime.cli", *args],
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "HOME": str(tmp_path),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=10,
    )
    assert set(tmp_path.iterdir()) == set(originals)
    for path, content in originals.items():
        assert path.read_bytes() == content, path.name
    return process


@pytest.mark.parametrize("command", ["verdict", "audit"])
def test_cli_rejects_duplicate_ids_without_a_report(tmp_path: Path, command: str) -> None:
    """A duplicate must produce a refusal, never a successful or partial report."""
    process = _run_cli(tmp_path, command, "mist43")
    assert process.returncode == 2, process.stderr
    assert process.stdout == b""
    _assert_identifies(process.stderr.decode("utf-8"), "mist43")


@pytest.mark.parametrize("complete", [False, True], ids=["only-second-id-changed", "covered"])
def test_verdict_distinguishes_missing_and_delivered_work(tmp_path: Path, complete: bool) -> None:
    """Changing only the second ID permits evaluation. Only its own work clears it."""
    process = _run_cli(tmp_path, "verdict", "pool81", complete=complete)
    assert process.returncode == 0, process.stderr
    report = json.loads(process.stdout)
    assert report["fidelity"]["disposition"] == ("delivers" if complete else "scope-drift")
    assert report["fidelity"]["unserved"] == ([] if complete else ["pool81"])
    assert report["verdict"]["disposition"] == ("pass" if complete else "block")
    assert report["verdict"]["allowed"] is complete


@pytest.mark.parametrize("complete", [False, True], ids=["only-second-id-changed", "covered"])
def test_audit_marks_a_clean_pass_only_with_both_deliveries(tmp_path: Path, complete: bool) -> None:
    """The audit CLI's uncoded-pass evidence belongs only to a fully covered run."""
    process = _run_cli(tmp_path, "audit", "pool81", complete=complete)
    assert process.returncode == 0, process.stderr
    report = json.loads(process.stdout)
    if complete:
        assert report["codes"] == ["uncoded-pass"]
        [row] = report["rows"]
        assert row["run_id"] == "rainfall"
        assert row["code"] == "uncoded-pass"
    else:
        assert report["codes"] == []
        assert report["rows"] == []
