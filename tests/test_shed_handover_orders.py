"""Arrival order must never turn disputed evidence into global completion."""

from dataclasses import dataclass, replace
from random import Random

import pytest

from factory_core.evidence import EvidenceIntegrity
from factory_core.handover import Handover, HandoverScope, compose_done
from factory_core.manifest import digest_obj
from tests.test_handover import _pass_verdict, _verb_map


@pytest.fixture
def compose():
    coverage = replace(_verb_map(), verb_ids=("brake",))
    verdict = _pass_verdict(coverage)

    def run(*records):
        return compose_done(coverage, records, verdict, validator="validator")

    return run


def signed(key="a", position=1, verbs=("brake",), claim="checked", event="", digests=()):
    record = Handover(
        handover_id=key,
        from_seat="coder",
        claim=claim,
        evidence_digests=digests,
        scope=HandoverScope(completed=verbs),
        ledger_position=position,
        retracts=bool(event),
        forcing_event_digest=event,
    )
    body = record.authority_body()
    return replace(record, evidence=EvidenceIntegrity(body=body, claimed_digest=digest_obj(body)))


@pytest.mark.parametrize("reverse", [False, True], ids=["completion-first", "retraction-first"])
def test_conflict_refuses_both_orders(compose, reverse):
    pair = (signed(), signed(verbs=(), event=digest_obj("reset")))
    result = compose(*(pair[::-1] if reverse else pair))
    assert result.reachable is False
    assert result.token == ""
    assert "handover-position-conflict:a:1" in result.reasons
    assert result == compose(*(pair if reverse else pair[::-1]))


def test_replay_and_higher_position_clear_of_stale_conflict(compose):
    latest = signed(position=2)
    result = compose(latest)
    assert result.reachable is True
    assert result.token == "__DONE__"
    assert result.covered_verbs == ("brake",)
    assert result.missing_verbs == result.reasons == ()
    assert compose(latest, signed(position=2)) == result
    stale = (signed(), signed(verbs=(), event=digest_obj("reset")))
    assert compose(*stale, latest) == compose(latest, *stale[::-1]) == result


def test_later_retraction_preserves_forcing_evidence(compose):
    event = digest_obj("reset\nsecond line")
    withdrawal = signed(position=2, verbs=(), event=event)
    result = compose(signed(), withdrawal)
    assert result == compose(withdrawal, signed(), withdrawal)
    assert result.reachable is False
    assert result.token == ""
    assert result.covered_verbs == ()
    assert result.missing_verbs == ("brake",)
    assert "verb-uncovered-by-handover:brake" in result.reasons
    assert f"handover-retracted:a:{event}" in result.reports


def test_split_coverage_depends_on_final_item():
    verbs = ("brake", "steer", "stop")
    coverage = replace(_verb_map(), verb_ids=verbs)
    verdict = _pass_verdict(coverage)
    whole = compose_done(coverage, (signed(verbs=verbs),), verdict, validator="validator")
    first = signed(verbs=verbs[:2])
    split = compose_done(
        coverage, (first, signed("b", verbs=("stop",))), verdict, validator="validator"
    )
    assert split.reachable is whole.reachable is True
    assert split.token == whole.token == "__DONE__"
    assert split.covered_verbs == whole.covered_verbs == verbs
    assert split.missing_verbs == whole.missing_verbs == ()
    changed = compose_done(
        coverage, (first, signed("b", verbs=("steer",))), verdict, validator="validator"
    )
    assert changed.reachable is False
    assert changed.token == ""
    assert changed.covered_verbs == verbs[:2]
    assert changed.missing_verbs == ("stop",)
    assert "verb-uncovered-by-handover:stop" in changed.reasons


@pytest.mark.parametrize("prefix", ["", "checked\ntrace\n"])
def test_distinct_signed_claims_are_not_replays(compose, prefix):
    left = signed(claim=prefix + "x")
    right = signed(claim=prefix + "y")
    replay = compose(left, signed(claim=prefix + "x"))
    assert replay.reachable is True
    assert replay.token == "__DONE__"
    result = compose(left, right)
    assert result == compose(right, left)
    assert result.reachable is False
    assert result.token == ""
    assert "handover-position-conflict:a:1" in result.reasons


def test_final_evidence_digest_distinguishes_otherwise_identical_records(compose):
    common = digest_obj("x")
    left = signed(digests=(common, digest_obj("trace\na")))
    right = signed(digests=(common, digest_obj("trace\nb")))
    assert compose(left, left).token == "__DONE__"
    result = compose(left, right)
    assert result == compose(right, left)
    assert result.reachable is False
    assert result.token == ""
    assert "handover-position-conflict:a:1" in result.reasons


def test_unverified_higher_record_cannot_erase_conflict(compose):
    invalid = replace(signed(position=2), claim="altered")
    result = compose(signed(), signed(claim="different"), invalid)
    assert result.reachable is False
    assert result.token == ""
    assert "handover-evidence-invalid:a" in result.reasons
    assert "handover-position-conflict:a:1" in result.reasons


@dataclass(frozen=True)
class Expected:
    reachable: bool
    token: str
    conflicts: frozenset[str]
    covered: tuple[str, ...]
    missing: tuple[str, ...]
    reports: frozenset[str]


def expected_state(history):
    """Read the full ledger as sets of facts, independent of delivery and signing."""
    covered = set()
    conflicts = set()
    reports = set()
    for key in {entry[0] for entry in history}:
        positions = {pos for owner, pos, _ in history if owner == key}
        top = max(positions)
        facts = {fact for owner, pos, fact in history if (owner, pos) == (key, top)}
        if len(facts) > 1:
            conflicts.add(f"handover-position-conflict:{key}:{top}")
        elif facts == {"reset"}:
            reports.add(f"handover-retracted:{key}:{digest_obj('reset')}")
        else:
            covered.add(key)
    missing = {"brake", "steer"} - covered
    allowed = not missing and not conflicts
    return Expected(
        allowed, "__DONE__" if allowed else "", frozenset(conflicts),
        tuple(sorted(covered)), tuple(sorted(missing)), frozenset(reports),
    )


def matches(result, expected):
    conflicts = {reason for reason in result.reasons if "conflict" in reason}
    if result.reachable is not expected.reachable or result.token != expected.token:
        return False
    if conflicts != expected.conflicts:
        return False
    # The contract leaves coverage reporting for disputed records unspecified.
    if conflicts:
        return True
    return (
        result.covered_verbs == expected.covered
        and result.missing_verbs == expected.missing
        and set(result.reports) == expected.reports
        and set(result.reasons) == {f"verb-uncovered-by-handover:{v}" for v in expected.missing}
    )


@pytest.mark.parametrize("seed", range(10))
def test_ledger_history(seed):
    """A stale delivery, retry or tie must never override the highest verified facts."""
    rng = Random(seed)
    verbs = ("brake", "steer")
    coverage = replace(_verb_map(), verb_ids=verbs)
    verdict = _pass_verdict(coverage)
    history = []
    records = []
    failures = []
    for step in range(50):
        key = rng.choice(verbs)
        top = max((pos for owner, pos, _ in history if owner == key), default=0)
        position = max(1, top + rng.choice((-1, 0, 1, 1)))
        fact = rng.choice(("checked", "checked\nagain", "reset"))
        history.append((key, position, fact))
        event = digest_obj(fact) if fact == "reset" else ""
        records.append(signed(key, position, () if event else (key,), fact, event))
        rng.shuffle(records)
        expected = expected_state(history)
        result = compose_done(coverage, tuple(records), verdict, validator="validator")
        if not matches(result, expected):
            failures.append((step, history[-1], expected, result))
    undisputed = [failure for failure in failures if not failure[2].conflicts]
    assert not undisputed, undisputed[:1]
    assert not failures, failures[:1]
