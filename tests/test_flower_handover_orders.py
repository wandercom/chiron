"""Regression for U-chiron-2166-1: replay order cannot change a signed summary."""

import json
from random import Random

import pytest

from factory_runtime.cli import main
from tests import test_verdict_cli as inputs


@pytest.fixture
def verdict(tmp_path, capsys):
    def run(records, verbs=("bank",)):
        files = {
            "coverage": {**inputs._coverage_dict(), "verb_ids": list(verbs)},
            "promotion": {"allowed": True, "disposition": "promote"},
            "frame-check": inputs._frame_check_dict(),
            "deliverables": inputs._DELIVERABLES,
            "assessments": inputs._ASSESSMENTS,
            "attributions": inputs._ATTRIBUTIONS,
            "utterances": inputs._UTTERANCES,
            "handovers": records,
        }
        argv = [
            "verdict", "--candidate", inputs.CANDIDATE,
            "--evaluated-position", "1000", "--validator", inputs.VALIDATOR,
        ]
        for name, data in files.items():
            argv.extend([f"--{name}", inputs._write(tmp_path, f"{name}.json", data)])

        code = main(argv)
        captured = capsys.readouterr()
        assert code == 0, captured.err
        payload = json.loads(captured.out)
        decision = payload["verdict"]
        assert decision["disposition"] == "pass"
        assert decision["allowed"] is True
        summary = payload["composition"]
        assert summary["reachable"] is False
        assert summary["token"] == ""
        assert summary["covered_verbs"] == sorted(verbs)
        assert summary["missing_verbs"] == []
        assert summary["verdict_disposition"] == "pass"
        # Replay stability covers the composition and decision only (#379).
        return {
            "composition": summary,
            "verdict": {key: decision[key] for key in ("allowed", "disposition", "reasons")},
        }

    return run


def signed(key, completed, assumed=(), claim="checked"):
    body = {
        **inputs._handover_dict()["evidence"]["body"],
        "handover_id": key,
        "ledger_position": 1,
        "claim": claim,
        "scope": {
            "completed": sorted(completed),
            "explicitly_excluded": [],
            "assumed_in_scope_by_others": sorted(assumed),
        },
    }
    return {**body, "evidence": inputs._signed(body)}


def replay(original, labels):
    # Only the wire order changes. Both deliveries carry the very same evidence.
    scope = {**original["scope"], "assumed_in_scope_by_others": labels}
    return {**original, "scope": scope}


@pytest.mark.parametrize("duplicate_first", [False, True], ids=["appended", "prepended"])
def test_bank_replay_preserves_summary(verdict, duplicate_first):
    """A retry must neither duplicate reasons nor move stem ahead of bud."""
    original = signed("bank", ["bank"], ["bud", "stem"])
    duplicate = replay(original, ["stem", "bud"])
    single = verdict([original])
    assert single["composition"]["reasons"] == [
        "assumed-but-unclaimed:bank:bud",
        "assumed-but-unclaimed:bank:stem",
    ]
    pair = [original, duplicate]
    result = verdict(pair[::-1] if duplicate_first else pair)
    assert result == single


@pytest.mark.parametrize("seed", range(10))
def test_partial_completion_filters_only_claimed_labels(verdict, seed):
    """A replay cannot restore a completed label or reorder the remaining reasons."""
    rng = Random(seed)
    labels = rng.sample(["bud", "leaf", "root", "stem", "petal", "shoot"], 5)
    claimed = labels[:2]
    verbs = ["bank", *claimed]
    original = signed("bank", ["bank"], labels, claim="" if seed % 2 else "bloom\n" * 1024)
    other = signed("garden", claimed)
    duplicate = replay(original, labels)
    reverse = replay(original, labels[::-1])
    single = verdict([original, other], verbs)
    assert single["composition"]["reasons"] == [
        f"assumed-but-unclaimed:bank:{label}" for label in sorted(labels[2:])
    ]
    forward = verdict([duplicate, other, reverse], verbs)
    backward = verdict([reverse, other, duplicate], verbs)
    for result in (forward, backward):
        assert result == single


def test_changed_claim_is_not_an_equivalent_replay(verdict):
    """Reusing evidence after changing a claim must still signal invalid evidence."""
    original = signed("bank", ["bank"])
    altered = {**original, "claim": "changed"}
    result = verdict([original, altered])
    assert result["composition"]["reasons"] == ["handover-evidence-invalid:bank"]
