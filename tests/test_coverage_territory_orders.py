"""A closed coverage map cannot lose declarations during parsing or reporting."""

import json
import random
from pathlib import Path
from typing import Any

import pytest

from factory_core.verdict import (
    CoverageMap,
    PromotionFloor,
    VerdictError,
    compute_verdict,
    render_headline,
)
from factory_runtime.cli import main

CANDIDATE = "sha256:" + "a" * 64


def _territory(index: int, status: str = "uncovered") -> dict[str, Any]:
    return {
        "territory_id": f"zone-{index}",
        "kind": "scenario",
        "status": status,
        "declared_by": "ratification",
        "declaration_position": 1,
    }


INVALID = [
    pytest.param([], id="empty"),
    pytest.param([{"territory_id": "zone-0"}], id="incomplete"),
    pytest.param([None], id="null-only"),
    pytest.param([_territory(0), None], id="null-last"),
    pytest.param([None, _territory(0)], id="null-first"),
    *[
        pytest.param([_territory(0), item, _territory(1)], id=name)
        for name, item in [
            ("null", None),
            ("boolean", False),
            ("integer", 1),
            ("decimal", 0.5),
            ("string", "zone-2"),
            ("array", [_territory(2)]),
        ]
    ],
]


@pytest.mark.parametrize("members", INVALID)
def test_invalid_enumeration_fails_on_first_read(members: list[object]) -> None:
    """Deferring the error until a serialized empty map is reloaded is too late."""
    with pytest.raises(VerdictError):
        CoverageMap.from_dict({"territories": members, "ratified_position": 2})


def test_tuple_cannot_hide_a_non_object() -> None:
    valid = CoverageMap.from_dict({"territories": (_territory(0),), "ratified_position": 2})
    assert len(valid.territories) == 1
    with pytest.raises(VerdictError):
        CoverageMap.from_dict({"territories": (_territory(0), None), "ratified_position": 2})


def _offline(tmp_path: Path, members: list[object]) -> int:
    coverage = tmp_path / "coverage.json"
    promotion = tmp_path / "promotion.json"
    coverage.write_text(
        json.dumps({"territories": members, "ratified_position": 2}), encoding="utf-8"
    )
    promotion.write_text('{"allowed": true, "disposition": "promote"}', encoding="utf-8")
    argv = [
        "verdict",
        "--coverage", str(coverage),
        "--promotion", str(promotion),
        "--candidate", CANDIDATE,
        "--evaluated-position", "1000",
        "--validator", "validator-seat",
    ]
    return main(argv)


@pytest.mark.parametrize("members", INVALID)
def test_cli_refuses_invalid_map_without_report(
    members: list[object], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _offline(tmp_path, members) == 2
    output = capsys.readouterr()
    assert not output.out.strip()
    assert "refused" in output.err and "Traceback" not in output.err


def test_cli_reports_valid_neighbor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Refusing every invocation would also refuse the valid prefix of the null-last case."""
    assert _offline(tmp_path, [_territory(0)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"]["unknown_territory_ids"] == ["zone-0"]
    assert "Unknown territory (1): zone-0" in report["headline"]


def _check_report(coverage: CoverageMap, expected: dict[str, str]) -> None:
    assert len(coverage.territories) == len(expected)
    assert {t.territory_id: t.status for t in coverage.territories} == expected
    verdict = compute_verdict(
        coverage=coverage,
        promotion=PromotionFloor(allowed=True, disposition="promote"),
        frame_check=None,
        candidate_digest=CANDIDATE,
        evaluated_position=1000,
    )
    unknown = sorted(key for key, status in expected.items() if status == "uncovered")
    assert sorted(verdict.unknown_territory_ids) == unknown
    headline = render_headline(verdict)
    if unknown:
        assert f"Unknown territory ({len(unknown)}):" in headline
    else:
        assert "Unknown territory (" not in headline


@pytest.mark.parametrize("seed", range(10))
def test_staged_reload_and_batch_keep_counts(seed: int) -> None:
    """Dropping a covered or uncovered entry must fail at the step that loses it."""
    rng = random.Random(seed)
    staged: dict[str, Any] = {"territories": [], "ratified_position": 2}
    batch: list[dict[str, Any]] = []
    expected: dict[str, str] = {}
    for index in range(50):
        status = rng.choice(["covered", "uncovered"])
        expected[f"zone-{index}"] = status
        batch.append(_territory(index, status))
        staged["territories"].insert(rng.randrange(index + 1), _territory(index, status))
        current = CoverageMap.from_dict(staged)
        _check_report(current, expected)
        staged = json.loads(json.dumps(current.to_dict()))
        _check_report(CoverageMap.from_dict(staged), expected)
        together = CoverageMap.from_dict({"territories": batch, "ratified_position": 2})
        _check_report(together, expected)
