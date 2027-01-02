"""Regression tests for rejection evidence in docs/ARCH-FEEDBACK.md, Reading the report.

A caller may annotate one rejection without changing any other projection
or reissuing any receipt. The CLI follow-up requires one complete report
on success, a diagnostic with status 2 on refusal and no writes in either case.
"""

import json
import os
import random
import subprocess
import sys
from itertools import batched
from operator import itemgetter
from pathlib import Path

import pytest

from factory_core.arch_feedback import evaluate
from tests.test_independent_arch_feedback import (
    case,
    event,
    inspect,
    label,
    pin,
    pred_key,
    run,
    sha,
)
from tests.test_independent_arch_feedback_amend03 import variant
from tests.test_independent_arch_feedback_amend04 import bounded_fixture


def _rejections(reason, *events):
    return [{"event_id": e["id"], "reason": reason, "event_digest": sha(e)} for e in events]


def _ordered(records):
    return sorted(records, key=itemgetter("event_id", "reason", "event_digest"))


def _verifies(record, receipt="decision_receipt"):
    return record[receipt] == sha({key: value for key, value in record.items() if key != receipt})


def _bot_case():
    fixture = case()
    fixture["reviewers"] = []
    fixture["events"] = [dict(event(fixture["observations"][0]), kind="bot")]
    return fixture


@pytest.mark.parametrize("edit", ["quarantine", "row"])
def test_bot_rejection_edit_stays_with_its_owner(edit):
    """A bot annotation leaking in either direction corrupts independent evidence."""
    fixture = _bot_case()
    expected = _rejections("nonhuman", *fixture["events"])
    report = evaluate(fixture)
    (row,) = report["rows"]
    assert report["quarantine"] == row["rejected_dependencies"] == expected
    assert (row["route"], row["reason"]) == ("known_confirmed", "fixture-model-calibrated")
    assert report["summary"]["quarantined_events"] == 1
    assert report["summary"]["active_votes"] == 0
    assert _verifies(row)
    assert _verifies(report, "receipt_digest")
    decision, outer = row["decision_receipt"], report["receipt_digest"]

    if edit == "quarantine":
        report["quarantine"][0]["reason"] = "wash-07"
        assert row["rejected_dependencies"] == expected
        assert report["quarantine"] == [dict(expected[0], reason="wash-07")]
    else:
        row["rejected_dependencies"][0]["reason"] = "wash-07"
        assert report["quarantine"] == expected
        assert row["rejected_dependencies"] == [dict(expected[0], reason="wash-07")]
    assert (row["decision_receipt"], report["receipt_digest"]) == (decision, outer)
    assert _verifies(row) == (edit == "quarantine")


def test_two_label_collision_keeps_both_decision_receipts():
    """Changing one quarantined variant must leave both full digest sets intact."""
    fixture = case()
    first = fixture["observations"][0]
    second = variant(first, "second")
    fixture["observations"].append(second)
    fixture["events"] = [event(o, "shared") for o in (first, second)]
    variants = _ordered(_rejections("duplicate-conflict", *fixture["events"]))
    report = inspect(fixture)
    assert report["quarantine"] == variants
    assert [r["label_key"] for r in report["rows"]] == sorted([label(first), label(second)])
    receipts = [r["decision_receipt"] for r in report["rows"]]

    report["quarantine"][0]["reason"] = "wash-07"
    assert report["quarantine"] == [dict(variants[0], reason="wash-07"), variants[1]]
    for row, receipt in zip(report["rows"], receipts, strict=True):
        assert row["decision_receipt"] == receipt
        assert _verifies(row)
        assert row["rejected_dependencies"] == variants


def _chain(observation, *, verified):
    start = event(observation, "start")
    middle = event(observation, "middle", operation="revise", predecessor="start", at=2)
    middle["adapter_verified"] = verified
    end = event(observation, "end", operation="revoke", predecessor="middle", verdict=None, at=3)
    return start, middle, end


def test_unknown_label_edit_leaves_a_complete_revoked_chain_intact():
    """An ordinary unknown label belongs only in quarantine, even beside valid history."""
    fixture = case()
    observation = fixture["observations"][0]
    chain = _chain(observation, verified=True)
    unknown = event(variant(observation, "absent"), "outside")
    fixture["events"] = [*reversed(chain), unknown]
    report = inspect(fixture)
    (row,) = report["rows"]
    assert report["quarantine"] == _rejections("unknown-label", unknown)
    decision, outer = row["decision_receipt"], report["receipt_digest"]
    report["quarantine"][0]["reason"] = "wash-07"
    assert report["quarantine"] == _rejections("wash-07", unknown)
    assert (row["decision_receipt"], report["receipt_digest"]) == (decision, outer)
    assert row["rejected_dependencies"] == []
    assert row["dependencies"] == [
        {"event_id": e["id"], "event_digest": sha(e)} for e in sorted(chain, key=itemgetter("id"))
    ]
    assert report["summary"]["active_votes"] == 0
    assert (row["route"], row["reason"]) == ("known_confirmed", "fixture-model-calibrated")
    assert _verifies(row)


def _mixed_case():
    """Specify membership from the events, including an unobserved collision variant."""
    fixture = case()
    left = fixture["observations"][0]
    shared, right, broken, ordinary, clean, absent = (
        variant(left, name) for name in ("shared", "right", "broken", "ordinary", "clean", "absent")
    )
    fixture["observations"].extend([shared, right, broken, ordinary, clean])
    first = [event(o, "one") for o in (left, shared, absent)]
    second = [event(o, "two") for o in (shared, right)]
    start, middle, end = _chain(broken, verified=False)
    bot = dict(event(ordinary, "bot"), kind="bot")
    dependent = dict(event(ordinary, "dependent"), independent=False)
    vote = event(clean, "vote", evaluator="r2")
    fixture["events"] = [*first, *second, start, middle, end, bot, dependent, vote]

    # The unverified revision interrupts the chain. Neither endpoint can vote.
    chain = _rejections("invalid-chain", start, end) + _rejections("unverified", middle)
    refused = _rejections("nonhuman", bot) + _rejections("not-independent", dependent)
    one = _rejections("duplicate-conflict", *first)
    two = _rejections("duplicate-conflict", *second)
    review = ("review_required", "conflicting-feedback")
    expected = {
        label(left): (one, review),
        label(shared): (one + two, review),
        label(right): (two, review),
        label(broken): (chain, review),
        label(ordinary): (refused, ("known_confirmed", "fixture-model-calibrated")),
        label(clean): ([], ("known_confirmed", "fixture-consensus-calibrated")),
    }
    return fixture, expected, _ordered(one + two + chain + refused), vote


def _mixed_report():
    fixture, expected, quarantine, vote = _mixed_case()
    report = inspect(fixture)
    assert report["quarantine"] == quarantine
    assert report["summary"] == {
        "quarantined_events": 2 + 3 + 2,  # collision IDs, interrupted chain, ordinary refusals
        "active_votes": 1,
        "unique_lineages": 1,
        "known_confirmed": 2,
        "review_required": 4,
        "known_legitimate": 0,
        "incomplete": 0,
    }
    observations = {label(o): o for o in fixture["observations"]}
    assert [row["label_key"] for row in report["rows"]] == sorted(expected)
    for row in report["rows"]:
        evidence, route = expected[row["label_key"]]
        # A valid receipt can still bind the wrong observation to a collision.
        observation = observations[row["label_key"]]
        assert row["run_digest"] == run(observation)
        assert row["prediction_key"] == pred_key(observation["prediction"])
        assert row["prediction_digest"] == sha(observation["prediction"])
        assert row["rejected_dependencies"] == _ordered(evidence)
        assert (row["route"], row["reason"]) == route
        voted = row["label_key"] == vote["label_key"]
        assert row["dependencies"] == (
            [{"event_id": "vote", "event_digest": sha(vote)}] if voted else []
        )
        assert row["active_votes"] == dict(confirmed=int(voted), legitimate=0, uncertain=0)
        assert row["weighted_votes"] == dict(confirmed=4 if voted else 0, legitimate=0, uncertain=0)
        assert row["lineage_capped_weight"] == (4 if voted else 0)
    return fixture, report


def _projections(report):
    return {
        "quarantine": report["quarantine"],
        **{row["label_key"]: row["rejected_dependencies"] for row in report["rows"]},
    }


def _edit_batches(pristine, rng):
    # Ten quarantine records and fifteen row projections, each edited twice.
    actions = [
        (owner, index, field)
        for owner, records in _projections(pristine).items()
        for index in range(len(records))
        for field in ("reason", "event_digest")
    ]
    assert len(actions) == 50
    rng.shuffle(actions)
    return batched(enumerate(actions), 5)


def _check_edits(report, model, actions):
    assert report == model
    edited = set()
    for step, (owner, index, field) in actions:
        marker = f"wash-{step:02d}"
        value = pin(marker) if field == "event_digest" else marker
        _projections(model)[owner][index][field] = value
        _projections(report)[owner][index][field] = value
        edited.add(owner)
        for row in report["rows"]:
            untouched = row["label_key"] not in edited
            assert _verifies(row) == untouched, (step, owner, index, field, row["label_key"])
        assert report == model, (step, owner, index, field)


@pytest.mark.parametrize("seed", range(10))
def test_rejection_edit_orders(seed):
    """Catch shared records across quarantine, sibling rows and repeated deliveries."""
    rng = random.Random(seed)
    fixture, pristine = _mixed_report()
    # JSON breaks sharing between paths. deepcopy would preserve the defect.
    original = json.dumps(pristine)
    # Keep earlier edits live, then start a fresh report after another replay.
    for batch in _edit_batches(pristine, rng):
        fixture["events"].append(rng.choice(fixture["events"]).copy())
        rng.shuffle(fixture["events"])
        rng.shuffle(fixture["observations"])
        _check_edits(evaluate(fixture), json.loads(original), batch)
    assert evaluate(fixture) == json.loads(original)


def test_inclusive_limit_preserves_every_mutable_projection():
    """At 100 × 1,000, sharing even a late variant loses a caller's annotation."""
    fixture, _ = bounded_fixture(1000)
    # A new ordinary rejection adds exactly one row reference to the full report.
    extra = dict(event(fixture["observations"][0], "extra"), kind="bot")
    with pytest.raises(ValueError):
        evaluate(dict(fixture, events=[*fixture["events"], extra]))

    distinct = {sha(e): e for e in fixture["events"]}
    expected = _ordered(_rejections("duplicate-conflict", *distinct.values()))
    report = evaluate(fixture)
    rows = report["rows"]
    assert len(rows) == 100
    assert [row["label_key"] for row in rows] == sorted(label(o) for o in fixture["observations"])
    assert len(report["quarantine"]) == 1000
    assert report["summary"]["quarantined_events"] == 1
    assert report["summary"]["review_required"] == 100
    assert all(
        (row["route"], row["reason"]) == ("review_required", "conflicting-feedback") for row in rows
    )
    assert all(_verifies(row) for row in rows)
    _check_annotations(report, expected)


def _check_annotations(report, expected):
    rows = report["rows"]
    receipts = [row["decision_receipt"] for row in rows]
    records = [report["quarantine"], *(row["rejected_dependencies"] for row in rows)]
    assert all(group == expected for group in records)
    for owner, group in enumerate(records):
        for index, record in enumerate(group):
            record["reason"] = f"edit-{owner}-{index}"
        if owner == 0:
            assert all(_verifies(row) for row in rows)
    assert [row["decision_receipt"] for row in rows] == receipts
    for owner, group in enumerate(records):
        for index, record in enumerate(group):
            assert record["reason"] == f"edit-{owner}-{index}"


def _directory_entries(directory):
    # Replacing case.json can preserve its name, bytes and even its mtime.
    return {entry.name: entry.lstat().st_ino for entry in directory.iterdir()}


def _run_cli(tmp_path, payload, *, repeat=False):
    path = tmp_path / "case.json"
    path.write_bytes(payload)
    # Make a same-byte rewrite visible even on a filesystem with coarse timestamps.
    os.utime(path, (1, 1))
    original_mtime = path.stat().st_mtime_ns
    args = ["--fixture", path.name] * (2 if repeat else 1)

    # Exercise a colon even in ordinary checkouts. A path list would split this name.
    source = tmp_path / "source:tree"
    source.symlink_to(Path(__file__).resolve().parents[1], target_is_directory=True)
    entries = _directory_entries(tmp_path)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import runpy, sys\n"
            "sys.path.insert(0, sys.argv.pop(1))\n"
            "runpy.run_module('factory_runtime.cli', run_name='__main__', alter_sys=True)",
            source,
            "arch-feedback",
            *args,
        ],
        cwd=tmp_path,
        env={"PATH": os.defpath, "HOME": str(tmp_path)},
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert _directory_entries(tmp_path) == entries
    assert path.read_bytes() == payload
    assert path.stat().st_mtime_ns == original_mtime
    return result


def _report_object(pairs):
    # A later copy of a receipt or evidence field must not hide a conflicting value.
    record = {}
    for name, value in pairs:
        assert name not in record, f"duplicate report member {name!r}"
        record[name] = value
    return record


def test_cli_matches_complete_rejection_report_without_writing(tmp_path):
    """A missing collision variant or changed receipt must fail CLI agreement."""
    # Check the evidence against the input events even if both interfaces omit it.
    fixture, expected = _mixed_report()
    result = _run_cli(tmp_path, json.dumps(fixture).encode())
    assert result.returncode == 0, result.stderr
    assert result.stderr == b""
    report = json.loads(result.stdout, object_pairs_hook=_report_object)
    assert report == expected
    # Python equates False with 0, but the receipt also binds the JSON types.
    assert _verifies(report, "receipt_digest")


@pytest.mark.parametrize("fault", ["malformed-json", "v1", "unknown-mode", "repeated-fixture"])
def test_cli_refusals_exit_two_without_writing(tmp_path, fault):
    """A missing command, generic nonzero exit or rewritten fixture is not a valid refusal."""
    # Start with the successful CLI input so only the selected fault can cause refusal.
    fixture, *_ = _mixed_case()
    if fault == "v1":
        fixture["mode"] = "arch-feedback-fixture-v1"
    elif fault == "unknown-mode":
        fixture["mode"] = "unsupported"
    payload = json.dumps(fixture).encode()
    if fault == "malformed-json":
        payload = payload[:-1]

    result = _run_cli(tmp_path, payload, repeat=fault == "repeated-fixture")
    assert result.returncode == 2, result.stderr
    assert result.stdout == b""
    diagnostic = result.stderr.strip().lower()
    assert diagnostic
    assert b"traceback" not in diagnostic
    # The command parser can also exit 2 without ever reaching the fixture.
    assert b"invalid choice: 'arch-feedback'" not in diagnostic
