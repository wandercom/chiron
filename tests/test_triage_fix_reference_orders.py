"""Regression for U-chiron-3995-1. Only a genuine fix can suppress a later eligible alert."""

from __future__ import annotations

import random

import pytest

from factory_core.manifest import SegregationPolicy
from factory_core.monitors import Monitor
from factory_core.triage import (
    AlertAssessment,
    NotificationDecision,
    TriageDecision,
    TriageRequest,
    decide_notification,
    decide_triage,
)


def _propose(
    monitor: Monitor, alert_id: str, fields: dict[str, str | None]
) -> tuple[TriageRequest, TriageDecision, Monitor]:
    request = TriageRequest.from_dict(
        {
            "alert_id": alert_id,
            "monitor_id": "m3",
            "actor": "u2",
            "action": "propose-fix",
            **fields,
        }
    )
    decision = decide_triage(request, SegregationPolicy())
    if decision.allowed and decision.appended_fix_reference:
        monitor = monitor.with_fix_reference(decision.appended_fix_reference)
    return request, decision, monitor


def _assert_proposal(decision: TriageDecision, alert_id: str, expected_reference: str) -> None:
    allowed = bool(expected_reference)
    assert decision.to_dict() == {
        "alert_id": alert_id,
        "monitor_id": "m3",
        "action": "propose-fix",
        "disposition": "allowed" if allowed else "denied",
        "allowed": allowed,
        "reasons": [] if allowed else ["triage-fix-reference-missing"],
        "appended_fix_reference": expected_reference,
    }, alert_id
    assert decision.allowed is allowed
    assert decision.appended_fix_reference == expected_reference


def _eligible_alert(monitor: Monitor, alert_id: str) -> NotificationDecision:
    return decide_notification(
        AlertAssessment(alert_id, "m3", "Recount row 8.", True, monitor.stands_down)
    )


def _assert_notification(decision: NotificationDecision, alert_id: str, *, notify: bool) -> None:
    assert decision.to_dict() == {
        "alert_id": alert_id,
        "monitor_id": "m3",
        "disposition": "notify-human" if notify else "record-only",
        "notifies_human": notify,
        "reasons": [] if notify else ["monitor-carries-proposed-fix"],
    }, alert_id
    assert decision.notifies_human is notify


@pytest.mark.parametrize("alert_first", [False, True], ids=["proposal-first", "alert-first"])
@pytest.mark.parametrize(
    ("fields", "expected_reference"),
    [
        pytest.param({"fix_reference": None}, "", id="null"),
        pytest.param({}, "", id="omitted"),
        pytest.param({"fix_reference": ""}, "", id="empty"),
        pytest.param({"fix_reference": " \t\n "}, "", id="whitespace"),
        pytest.param({"fix_reference": "  Fix-42\t"}, "Fix-42", id="genuine"),
    ],
)
def test_only_an_earlier_genuine_fix_suppresses_an_eligible_alert(
    fields: dict[str, str | None], expected_reference: str, alert_first: bool
) -> None:
    """A missing reference must neither load as 'None' nor cause stand-down."""
    monitor = Monitor("m3")
    if alert_first:
        notification = _eligible_alert(monitor, "a5")
        request, decision, monitor = _propose(monitor, "a4", fields)
    else:
        request, decision, monitor = _propose(monitor, "a4", fields)
        notification = _eligible_alert(monitor, "a5")

    _assert_notification(notification, "a5", notify=alert_first or not expected_reference)
    if fields.get("fix_reference") is None:
        assert request.fix_reference == ""
    _assert_proposal(decision, "a4", expected_reference)
    assert monitor.fix_references == ((expected_reference,) if expected_reference else ())
    assert monitor.stands_down is bool(expected_reference)


@pytest.mark.parametrize("null_first", [True, False], ids=["null-first", "genuine-first"])
def test_only_the_genuine_reference_remains_in_either_proposal_order(null_first: bool) -> None:
    """After a genuine fix, a record-only decision could hide an extra reference."""
    monitor = Monitor("m3")
    references = (None, "fix-7") if null_first else ("fix-7", None)
    for index, reference in enumerate(references):
        alert_id = f"a{index}"
        _, decision, monitor = _propose(monitor, alert_id, {"fix_reference": reference})
        _assert_proposal(decision, alert_id, "" if reference is None else "fix-7")

    assert monitor.fix_references == ("fix-7",)
    assert monitor.stands_down is True
    _assert_notification(_eligible_alert(monitor, "a2"), "a2", notify=False)


@pytest.mark.parametrize("seed", range(10))
def test_incomplete_proposals_never_suppress_later_eligible_alerts(seed: int) -> None:
    """No history of incomplete proposals may put even one alert into record-only."""
    rng = random.Random(seed)
    monitor = Monitor("m3")
    incomplete = ({"fix_reference": None}, {}, {"fix_reference": ""}, {"fix_reference": " \t"})
    notifications = []
    proposals = []
    for step in range(50):
        alert_id = f"a{step}"
        # Finish on an alert so every proposal has a later notification to check.
        if step == 49 or rng.choice((True, False)):
            notifications.append((alert_id, _eligible_alert(monitor, alert_id)))
        else:
            _, decision, monitor = _propose(monitor, alert_id, rng.choice(incomplete))
            proposals.append((alert_id, decision, monitor))

    # Exercise the entire history, including the consequences of a bad proposal.
    for alert_id, notification in notifications:
        _assert_notification(notification, alert_id, notify=True)
    for alert_id, proposal, state in proposals:
        _assert_proposal(proposal, alert_id, "")
        assert state.fix_references == (), (seed, alert_id)
        assert state.stands_down is False, (seed, alert_id)
