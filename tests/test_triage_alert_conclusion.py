"""Regression for F-chiron-free-triage-null-conclusion-1 at the JSON assessment boundary."""

import json

import pytest

from factory_core.triage import AlertAssessment, decide_notification

CONCLUSION = "Recount the blue tiles."


def _load(**fields: object) -> AlertAssessment:
    alert = {
        "alert_id": "a-7",
        "monitor_id": "m-4",
        "survived_refutation": True,
        "monitor_stands_down": False,
        **fields,
    }
    return AlertAssessment.from_dict(json.loads(json.dumps(alert)))


@pytest.mark.parametrize(
    "conclusion",
    [None, False, True, 0, 2.5, [CONCLUSION], {"text": CONCLUSION}],
    ids=["null", "false", "true", "zero", "fraction", "array", "object"],
)
def test_non_text_conclusions_load_as_absent_and_cannot_notify(conclusion: object) -> None:
    """Stringifying any non-text JSON value would invent an actionable conclusion."""
    assessment = _load(actionable_conclusion=conclusion)
    decision = decide_notification(assessment)

    assert decision.disposition == "record-only"
    assert decision.notifies_human is False
    assert decision.reasons == ("no-human-actionable-conclusion",)
    assert assessment.actionable_conclusion == _load().actionable_conclusion


def test_replacing_null_with_actionable_text_earns_notification() -> None:
    """Discarding all conclusions would also suppress the ticket's positive control."""
    assessment = _load(actionable_conclusion=CONCLUSION)
    decision = decide_notification(assessment)

    assert assessment.actionable_conclusion == CONCLUSION
    assert decision.disposition == "notify-human"
    assert decision.notifies_human is True
    assert decision.reasons == ()


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({}, "no-human-actionable-conclusion"),
        ({"actionable_conclusion": ""}, "no-human-actionable-conclusion"),
        ({"actionable_conclusion": " \t\n"}, "no-human-actionable-conclusion"),
        (
            {"actionable_conclusion": CONCLUSION, "survived_refutation": False},
            "finding-not-refuted-before-reporting",
        ),
        (
            {"actionable_conclusion": CONCLUSION, "monitor_stands_down": True},
            "monitor-carries-proposed-fix",
        ),
    ],
    ids=["omitted", "empty", "whitespace", "refutation", "stand-down"],
)
def test_record_only_alerts_keep_their_reason(fields: dict[str, object], reason: str) -> None:
    """Blank text or bypassing either flag must never earn a notification."""
    decision = decide_notification(_load(**fields))

    assert decision.disposition == "record-only"
    assert decision.notifies_human is False
    assert decision.reasons == (reason,)
