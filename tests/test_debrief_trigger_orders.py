"""U-chiron-1069-1 regression. Only a valid assessment can renew the deadline."""

import datetime as dt
import json
import random
from pathlib import Path

import pytest

from harness.validator_debrief import DebriefError, check, main, overdue

START = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
LIMIT = dt.timedelta(minutes=60)


def assessment(trigger: object, when: dt.datetime = START) -> dict[str, object]:
    return {
        "schema_version": "factory-validator-debrief/1",
        "recorded_at": when.isoformat(),
        "through_cursor": 1,
        "trigger": trigger,
        "summary": "Review pending",
        "signal_class": "informative",
        "verified": [],
        "unverified": [{"claim": "Tests pass", "claimed_by": "coder",
                        "next_check": "Run suite", "signal_class": "informative"}],
        "risks": [],
        "decisions_owed": [],
    }


@pytest.fixture
def reports(tmp_path: Path) -> Path:
    directory = tmp_path / "artifacts" / "debriefs"
    directory.mkdir(parents=True)
    return directory


@pytest.mark.parametrize("trigger", [[], {}, False, ["interval"], "interval "])
def test_invalid_trigger_has_typed_error(trigger: object) -> None:
    with pytest.raises(DebriefError, match="trigger"):
        check(assessment(trigger))


@pytest.mark.parametrize("trigger", [[], {}, False, ["interval"], "interval "])
def test_bad_file_returns_70_with_reason(
    reports: Path, trigger: object, capsys: pytest.CaptureFixture[str]
) -> None:
    path = reports / "one.json"
    path.write_text(json.dumps(assessment(trigger)), encoding="utf-8")
    assert main(["check", str(path)]) == 70
    assert "trigger" in capsys.readouterr().err


@pytest.mark.parametrize("trigger", [[], {}])
def test_bad_file_leaves_no_assessment(tmp_path: Path, reports: Path, trigger: object) -> None:
    (reports / "one.json").write_text(json.dumps(assessment(trigger)), encoding="utf-8")
    assert overdue(tmp_path, now=START) == "no well-formed debrief has been written"


@pytest.mark.parametrize("trigger", [[], {}])
def test_empty_copy_cannot_hide_age(tmp_path: Path, reports: Path, trigger: object) -> None:
    original = assessment("interval")
    path = reports / "first.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    assert main(["check", str(path)]) == 0
    assert overdue(tmp_path, now=START + LIMIT) is None
    later = START + dt.timedelta(minutes=61)
    copy = dict(original, recorded_at=later.isoformat(), unverified=[], trigger=trigger)
    (reports / "later.json").write_text(json.dumps(copy), encoding="utf-8")
    reason = overdue(tmp_path, now=later)
    assert reason is not None and " 61 minutes old" in reason


@pytest.mark.parametrize("seed", range(10))
def test_only_assessments_renew_deadline(tmp_path: Path, reports: Path, seed: int) -> None:
    """A bad write resetting the clock or filename order deciding freshness fails here."""
    rng = random.Random(seed)
    actions = [
        ("interval", True), ("human-request", True), ("slice-boundary", True),
        ([], False), ({}, False), ("unknown", False), (None, False),
        ("interval", False), ("slice-boundary", False), ({"interval": True}, False),
    ] * 5
    rng.shuffle(actions)
    now = START
    deadline = None
    for step, (trigger, valid) in enumerate(actions):
        now += dt.timedelta(minutes=rng.choice([0, 1, 59, 60, 61]))
        body = assessment(trigger, now)
        body["summary"] = ("plain", "plain", "café", "cafe\u0301")[step % 4]
        if not valid and trigger == "interval":
            body["unverified"] = []
        raw = json.dumps(body, ensure_ascii=False)
        if not valid and trigger == "slice-boundary":
            raw = raw[:-1]
        path = reports / f"{50 - step:02}.json"
        path.write_text(raw, encoding="utf-8")
        assert main(["check", str(path)]) == (0 if valid else 70), (seed, step)
        if valid:
            deadline = now + LIMIT
        reason = overdue(tmp_path, now=now)
        if deadline is None:
            assert reason == "no well-formed debrief has been written", (seed, step)
        elif now <= deadline:
            assert reason is None, (seed, step)
        else:
            age = 60 + (now - deadline) // dt.timedelta(minutes=1)
            assert reason and f" {age} minutes old" in reason, (seed, step, reason)
