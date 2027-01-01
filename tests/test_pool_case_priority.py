"""U-chiron-2095-1 permits keeping Critical or explicitly rejecting both orders."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from harness import strategy_plan

ORDERS = (("Critical", "Standard"), ("Standard", "Critical"))
INVENTORY = Path(__file__).resolve().parents[1] / "harness" / "test_inventory.py"


def _plan(case: str, classes: tuple[str, ...]) -> list[str]:
    return ["test-modules: *.txt", *(f"planned-case: {case} {level}" for level in classes)]


def _cases(case: str, classes: tuple[str, ...]) -> dict[str, str] | None:
    """Only contradictory declarations may be refused, and then in both orders."""
    try:
        return strategy_plan.planned_cases(_plan(case, classes))
    except strategy_plan.PlanError as error:
        assert len(classes) == 2 and case in str(error)
        with pytest.raises(strategy_plan.PlanError) as reverse:
            strategy_plan.planned_cases(_plan(case, classes[::-1]))
        assert case in str(reverse.value)
        return None


@pytest.mark.parametrize("classes", [("Critical",), ("Standard",), *ORDERS])
@pytest.mark.parametrize("source", ["shell", "coral"])
def test_traceability_reports_the_gap_and_blocks_only_missing_critical(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], classes: tuple[str, ...], source: str
) -> None:
    """Catch silent downgrades, false success receipts and blanket rejection of valid plans."""
    plan = tmp_path / "plan"
    lines = _plan("coral", classes)
    plan.write_text("\n".join(lines) + "\n")
    files = tmp_path / "files"
    files.mkdir()
    (files / "reef.txt").write_text(source)
    status = strategy_plan.main(["traceability", "--strategy", str(plan), "--files", str(files)])
    output = capsys.readouterr()

    cases = _cases("coral", classes)
    if cases is None:
        assert status == 70
        assert "coral" in output.err
        return

    level = "Critical" if "Critical" in classes else "Standard"
    gaps: dict[str, list[str]] = {"Critical": [], "Standard": [], "Cosmetic": []}
    if source == "shell":
        gaps[level].append("coral")
    assert status == (70 if gaps["Critical"] else 0)
    assert json.loads(output.out)["traceability_gaps"] == gaps
    assert cases == {"coral": level}
    assert strategy_plan.untraced(cases, files, ["*.txt"]) == gaps


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("length", [0, 4096])
@pytest.mark.parametrize("order", [("Critical",), *ORDERS],
                         ids=["single", "critical-first", "standard-first"])
def test_runnable_names_preserve_critical_across_suites(
    seed: int, length: int, order: tuple[str, ...]
) -> None:
    """Repeated unrelated titles cannot cover a case. A runnable exact match must."""
    rng = random.Random(seed)
    case = f"reef{rng.randrange(10000)}"

    description = "".join(rng.choices("abcdef ", k=length))
    names = [f"{suite} > shell {description}" for suite in ("bay", "shoal")]
    cases = _cases(case, order)
    if cases is None:
        return
    assert strategy_plan.untested(cases, names) == {
        "Critical": [case], "Standard": [], "Cosmetic": []
    }
    assert strategy_plan.untested(cases, [*names, f"bay > {description} {case}"]) == {
        "Critical": [], "Standard": [], "Cosmetic": []
    }


@pytest.mark.parametrize("runnable", [False, True])
def test_skipped_sibling_cannot_supply_or_cancel_runnable_coverage(
    tmp_path: Path, runnable: bool
) -> None:
    """Only the runnable suite can discharge coral, even with an identical skipped title."""
    title = "coral" if runnable else "shell"
    (tmp_path / "test_reef.py").write_text(
        "import pytest\n"
        "class TestBay:\n"
        "    @pytest.mark.skip(reason='later')\n"
        "    @pytest.mark.parametrize('case', ['coral'])\n"
        "    def test_tide(self, case): assert case\n"
        "class TestShoal:\n"
        f"    @pytest.mark.parametrize('case', ['{title}'])\n"
        "    def test_tide(self, case): assert case\n"
    )
    result = subprocess.run(
        [sys.executable, str(INVENTORY), "pytest", "--", sys.executable, "-m", "pytest",
         "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, check=True, timeout=10,
    )
    inventory = json.loads(result.stdout)
    assert [row["name"] for row in inventory["skipped"]] == ["TestBay::test_tide[coral]"]
    names = [row["name"] for row in inventory["tests"]]
    assert names == [f"TestShoal::test_tide[{title}]"]
    for classes in (("Critical",), *ORDERS):
        cases = _cases("coral", classes)
        if cases is None:
            continue
        assert strategy_plan.untested(cases, names) == {
            "Critical": [] if runnable else ["coral"], "Standard": [], "Cosmetic": []
        }
