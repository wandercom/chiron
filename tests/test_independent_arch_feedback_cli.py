"""Normative independent CLI fixture contract; no real evidence, policy, or provider."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from factory_core.arch_feedback import evaluate

_LIMIT = 1 << 20
_ROOT = Path(__file__).resolve().parents[1]


def _pin(value: object) -> str:
    return sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    ).hexdigest()


def _case(empty: bool = False) -> dict:
    # Public docs/ARCH-FEEDBACK.md minimal fixture: independent digest inputs,
    # calibrated confirmed recommendation, no reviewer votes and no authority.
    observation = {
        "repo": "fixture",
        "blob": _pin("blob"),
        "span": {"start": 1, "end": 2},
        "rule": "core-effect-boundary",
        "policy_pin": _pin("architecture-policy"),
        "family": "direct-effect",
        "target": "fixture-effect",
        "context_pin": _pin("resolved-context"),
        "lineage": "fixture-lineage",
        "base": _pin("base"),
        "head": _pin("head"),
        "tree": _pin("tree"),
        "evidence_pin": _pin("source-evidence"),
        "author": "fixture-author",
        "hard_finding": True,
        "prediction": None,
    }
    label = _pin(
        [
            "arch-label-v1",
            *(
                observation[key]
                for key in (
                    "repo", "blob", "span", "rule", "policy_pin", "family",
                    "target", "context_pin", "lineage",
                )
            ),
        ]
    )
    run = _pin(
        ["arch-run-v1", label, *(observation[k] for k in ("base", "head", "tree", "evidence_pin"))]
    )
    pins = {
        "model_pin": _pin("model"),
        "feature_pin": _pin("features"),
        "scoring_pin": _pin("scoring"),
        "calibration_pin": _pin("calibration"),
    }
    observation["prediction"] = {
        "label_key": label,
        "run_digest": run,
        **pins,
        "verdict": "confirmed",
        "support_bps": 9000,
    }
    return {
        "mode": "arch-feedback-fixture-v2",
        "policy": {
            "pin": _pin("fixture-routing-policy"),
            "reviewer_cap": 3,
            "lineage_cap": 4,
            "exploration_bps": 0,
            "seed": _pin("fixture-seed"),
            "thresholds": [
                {
                    "family": "direct-effect",
                    "verdict": "confirmed",
                    "minimum_n": 40,
                    "minimum_precision_lower_bps": 8000,
                    "minimum_coverage_bps": 8000,
                    "minimum_support_bps": 8500,
                }
            ],
        },
        "observations": [] if empty else [observation],
        "reviewers": [],
        "events": [],
        "calibrations": [] if empty else [
            {
                "family": "direct-effect",
                "verdict": "confirmed",
                **pins,
                "reference_pin": _pin("synthetic-reference"),
                "reference_verified": True,
                "effective_n": 50,
                "precision_lower_bps": 8500,
                "coverage_bps": 9000,
            }
        ],
    }


def _invoke(path: Path, home: Path) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "factory_runtime.cli", "arch-feedback", "--fixture", str(path)],
        cwd=_ROOT,
        env={"HOME": str(home), "PATH": os.defpath, "PYTHONNOUSERSITE": "1"},
        capture_output=True,
        timeout=5,
        check=False,
    )


def _refused(path: Path, home: Path) -> None:
    result = _invoke(path, home)
    assert result.returncode != 0
    assert result.stdout == b""
    assert result.stderr.strip()
    assert b"Traceback" not in result.stderr
    # A missing CLI route is an earlier refusal, not proof of file validation.
    assert b"invalid choice: 'arch-feedback'" not in result.stderr


@pytest.mark.parametrize("empty", [False, True])
def test_arch_feedback_cli_matches_public_fixture_decision_without_writing(
    tmp_path: Path, empty: bool
) -> None:
    case = _case(empty)
    path = tmp_path / "fixture.json"
    payload = json.dumps(case, ensure_ascii=False).encode()
    path.write_bytes(payload)
    before = set(tmp_path.iterdir())
    result = _invoke(path, tmp_path)
    assert result.returncode == 0, result.stderr.decode()
    assert result.stderr == b""
    report = json.loads(result.stdout)
    # The CLI is the public transport of the same fixture decision, not a
    # second evaluator. Independently documented outcome guards both paths.
    assert report == evaluate(case)
    assert report["authority"] == "none"
    assert report["dispatch"] is False
    assert report["training"] is False
    if empty:
        assert report["rows"] == []
    else:
        (row,) = report["rows"]
        assert row["route"] == "known_confirmed"
        assert row["reason"] == "fixture-model-calibrated"
        assert sum(row["active_votes"].values()) == 0
    assert path.read_bytes() == payload
    assert set(tmp_path.iterdir()) == before


def test_arch_feedback_cli_exact_size_boundary(tmp_path: Path) -> None:
    case = _case(True)
    data = json.dumps(case).encode()
    exact = data + b" " * (_LIMIT - len(data))
    path = tmp_path / "fixture.json"
    path.write_bytes(exact)
    result = _invoke(path, tmp_path)
    assert result.returncode == 0, result.stderr.decode()
    assert json.loads(result.stdout) == evaluate(case)
    assert result.stderr == b""
    path.write_bytes(exact + b" ")
    _refused(path, tmp_path)
    assert path.stat().st_size == _LIMIT + 1


@pytest.mark.parametrize(
    "fault",
    ["syntax", "utf8", "wrong-root", "unknown-mode", "duplicate-root", "duplicate-nested",
     "duplicate-escaped", "nonfinite"],
)
def test_arch_feedback_cli_refuses_malformed_or_ambiguous_json(
    tmp_path: Path, fault: str
) -> None:
    case = _case()
    payload = json.dumps(case).encode()
    if fault == "syntax":
        payload = b'{"mode":'
    elif fault == "utf8":
        payload = b'{"mode":"\xff"}'
    elif fault == "wrong-root":
        payload = b"[]"
    elif fault == "unknown-mode":
        payload = payload.replace(b"arch-feedback-fixture-v2", b"real-production")
    elif fault == "duplicate-root":
        payload = payload.replace(
            b'"mode": "arch-feedback-fixture-v2"',
            b'"mode":"arch-feedback-fixture-v2","mode":"arch-feedback-fixture-v2"',
        )
    elif fault == "duplicate-nested":
        payload = payload.replace(
            b'"hard_finding": true', b'"hard_finding": false,"hard_finding": true'
        )
    elif fault == "duplicate-escaped":
        payload = payload.replace(
            b'"support_bps": 9000', b'"support_bps": 1,"support_\\u0062ps":9000'
        )
    elif fault == "nonfinite":
        payload = payload.replace(b'"support_bps": 9000', b'"support_bps": NaN')
    path = tmp_path / "bad.json"
    path.write_bytes(payload)
    _refused(path, tmp_path)
    assert path.read_bytes() == payload


@pytest.mark.parametrize("kind", ["missing", "directory", "fifo"])
def test_arch_feedback_cli_refuses_nonregular_input_without_hanging(
    tmp_path: Path, kind: str
) -> None:
    path = tmp_path / "not-file"
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    _refused(path, tmp_path)
