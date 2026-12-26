"""The fixture argument is a one-file protocol, never last-wins."""

import json
import os
import subprocess
import sys

import pytest

from tests.test_independent_arch_feedback_cli import _LIMIT, _ROOT, _case


def invoke(args, home):
    return subprocess.run(
        [sys.executable, "-m", "factory_runtime.cli", "arch-feedback", *args],
        cwd=_ROOT,
        env={"HOME": str(home), "PATH": os.defpath, "PYTHONNOUSERSITE": "1"},
        capture_output=True,
        timeout=5,
        check=False,
    )


def assert_refused(result):
    assert result.returncode != 0
    assert result.stdout == b""
    assert result.stderr.strip()
    assert b"Traceback" not in result.stderr
    assert b"invalid choice: 'arch-feedback'" not in result.stderr


def option(path, style):
    return ["--fixture", str(path)] if style == "split" else ["--fixture=" + str(path)]


@pytest.mark.parametrize(
    "styles", [("split", "split"), ("equals", "equals"), ("split", "equals"), ("equals", "split")]
)
@pytest.mark.parametrize("pair", ["different", "same", "oversized-first", "oversized-last"])
def test_duplicate_fixture_occurrences_refuse_even_if_one_is_valid(tmp_path, styles, pair):
    good = tmp_path / "good.json"
    second = tmp_path / "second.json"
    good.write_text(json.dumps(_case()))
    second.write_text(json.dumps(_case(True)))
    if pair == "same":
        second = good
    if pair.startswith("oversized"):
        second.write_bytes(b" " * (_LIMIT + 1))
    first, last = (second, good) if pair == "oversized-first" else (good, second)
    result = invoke(option(first, styles[0]) + option(last, styles[1]), tmp_path)
    assert_refused(result)


def test_duplicate_fifo_refuses_at_argument_boundary_not_file_access(tmp_path):
    fifo = tmp_path / "fixture-pipe"
    os.mkfifo(fifo)
    valid = tmp_path / "valid.json"
    valid.write_text(json.dumps(_case()))
    for pair in ((fifo, valid), (valid, fifo)):
        args = option(pair[0], "split") + option(pair[1], "equals")
        duplicate = invoke(args, tmp_path)
        assert_refused(duplicate)
        text = duplicate.stderr.lower()
        # Argument-level refusal must identify redundant fixture occurrence;
        # file readability/type errors cannot satisfy this control.
        assert b"fixture" in text and any(
            marker in text
            for marker in (
                b"exactly once",
                b"exactly one",

                b"duplicate",
                b"one occurrence",
                b"more than once",
                b"only once",
                b"repeated",
                b"already specified",
                b"multiple",
            )
        )


@pytest.mark.parametrize("style", ["split", "equals"])
def test_single_fixture_still_routes_uncertain_prediction_without_authority(tmp_path, style):
    case = _case()
    case["observations"][0]["prediction"]["verdict"] = "uncertain"
    path = tmp_path / "valid.json"
    path.write_text(json.dumps(case))
    result = invoke(option(path, style), tmp_path)
    assert result.returncode == 0 and not result.stderr
    report = json.loads(result.stdout)
    (row,) = report["rows"]
    assert row["route"] == "review_required"
    assert row["reason"] == "prediction-disagreement"
    assert row["hard_finding"] is True
    assert report["authority"] == "none" and report["dispatch"] is False
