"""Pin the report's check verdict, polling boundary and wire identities."""

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from tests.test_run_report import Run, contents, heard, said


@pytest.mark.parametrize(
    ("status", "exit_code", "passed"),
    [
        ("tests-passed", 0, True),
        ("tests-passed", 1, False),
        ("tests-failed", 0, False),
        ("tests-failed", 1, False),
    ],
)
def test_finished_check_requires_both_success_signals(tmp_path, status, exit_code, passed):
    """Trusting either the status or the exit code alone accepts a contradiction."""
    run = Run(tmp_path, launched=())
    run.result(status=status, exit_code=exit_code)

    check = run.told()["check"]

    assert check["result"] == "validation/round-1/result.json"
    assert check["passed"] is passed


def test_once_accepts_maximum_interval_without_waiting_or_writing(tmp_path):
    """Rejecting the upper endpoint or waiting for another poll breaks one-shot output."""
    run = Run(tmp_path, launched=())
    before = contents(tmp_path)
    command = [
        sys.executable, "-B", "-m", "factory_runtime.cli", "report",
        "--runs", str(run.runs), "--once", "--every", "86400",
    ]

    done = subprocess.run(
        command, cwd=tmp_path, capture_output=True, text=True, timeout=10,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
    )

    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    [line] = done.stdout.splitlines()
    report = json.loads(line)
    assert report["schema"] == "factory-runs/1"
    assert datetime.fromisoformat(report["said_at"]).tzinfo is not None
    assert report["from"]["tool"] == "factory"
    body = report.copy()
    report_id = body.pop("id")
    assert report_id == hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    [reported] = report["runs"]
    assert reported["run"] == run.name
    assert contents(tmp_path) == before


@pytest.fixture
def journal_report(tmp_path):
    run = Run(tmp_path, launched=())
    prompt = heard("2031-04-03T08:01:00Z", "Notification", session="s-1",
                   notification_type="permission_prompt")
    run.write("validator-native-events.jsonl", "".join([
        heard("2031-04-03T08:00:00Z", "SessionStart", session="s-1"),
        prompt,
        heard("2031-04-03T08:01:00Z", "Notification", notification_type="auth_success"),
        prompt,
    ]))
    return said(run.runs)


def test_question_ids_use_one_based_journal_lines(journal_report):
    """Zero-based lines and question-only ordinals both misidentify repeated prompts."""
    [run] = journal_report["runs"]
    [seat] = run["seats"]
    [session] = seat["sessions"]
    expected = []
    for position in (2, 4):
        identity = ["labels", "validator", "s-1", position,
                    "2031-04-03T08:01:00Z", "permission_prompt"]
        expected.append(hashlib.sha256(json.dumps(identity).encode()).hexdigest())

    assert [ask["id"] for ask in session["asks"]] == expected


def test_report_id_hashes_sorted_body_without_id(journal_report):
    """Hashing insertion order or including the ID changes the content digest."""
    body = journal_report.copy()
    report_id = body.pop("id")

    assert body["said_at"] == "2031-04-03T09:00:00Z"
    assert report_id == hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
