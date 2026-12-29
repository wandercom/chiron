"""Behavior of the work contract tool (harness/work_contract.py).

Two authors who never see each other's work build and test from this contract. What is
protected here is that a contract with a real gap is not handed to them as finished, that
both get the same one, and that the Tester is never told how the Coder will build it.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "harness" / "work_contract.py"

CONTRACT: dict[str, Any] = {
    "schema": "work-contract/1",
    "outcome": "A reader can borrow a book.",
    "done_when": [{"id": "D1", "statement": "A reader who borrows a book sees it on their loans."}],
    "out_of_scope": ["Fines"],
    "assumptions": ["One copy of each title."],
    "questions": [],
    "constraints": [{
        "id": "C1", "severity": "must", "applies_to": ["loans"],
        "rule": "A copy is lent to one reader at a time.",
        "violation": "Two readers both see the same copy on their loans.",
        "reason": "The second reader travels for a book that is gone."}],
    "components": [
        {"name": "loans", "purpose": "Lends copies.", "criticality": "Critical",
         "owns": ["who holds a copy"], "uses": ["catalog", "external:mailer"], "invariants": [],
         "operations": [{"name": "borrow", "takes": "reader, copy", "returns": "a loan",
                         "fails": [{"when": "the copy is out", "result": "refused, no loan"}]}]},
        {"name": "catalog", "purpose": "Lists copies.", "criticality": "Standard",
         "owns": ["which copies exist"], "uses": [], "invariants": [],
         "operations": [{"name": "count", "takes": "nothing", "returns": "a number",
                         "fails": [], "cannot_fail": "It reads a constant."}]},
    ],
    "guidance": [{"advice": "Hold the row lock across the insert.",
                  "reason": "Two borrowers can race."}],
}


def run(tmp_path: Path, contract: Any, *command: str) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "contract.json"
    path.write_text(contract if isinstance(contract, str) else json.dumps(contract))
    return subprocess.run(
        [sys.executable, str(SCRIPT), command[0], str(path), *command[1:]],
        capture_output=True, text=True, timeout=60, cwd=tmp_path)


def edited(change: Any) -> dict[str, Any]:
    contract = copy.deepcopy(CONTRACT)
    change(contract)
    return contract


def test_a_complete_contract_passes_and_reaches_both_authors(tmp_path: Path) -> None:
    assert run(tmp_path, CONTRACT, "check").returncode == 0
    coder = run(tmp_path, CONTRACT, "brief", "--role", "coder")
    tester = run(tmp_path, CONTRACT, "brief", "--role", "tester")
    assert (coder.returncode, tester.returncode) == (0, 0)
    # Everything either author can be held to is in both briefs.
    shared = [
        CONTRACT["outcome"], CONTRACT["done_when"][0]["statement"], "Fines",
        "One copy of each title.", CONTRACT["constraints"][0]["rule"],
        CONTRACT["constraints"][0]["violation"], "who holds a copy", "external:mailer",
        "reader, copy", "a loan", "the copy is out", "refused, no loan", "It reads a constant."]
    for output in (coder.stdout, tester.stdout):
        assert [text for text in shared if text not in output] == []


def test_the_tester_never_receives_the_coders_guidance(tmp_path: Path) -> None:
    advice = CONTRACT["guidance"][0]
    coder = run(tmp_path, CONTRACT, "brief", "--role", "coder")
    tester = run(tmp_path, CONTRACT, "brief", "--role", "tester")
    assert advice["advice"] in coder.stdout and advice["reason"] in coder.stdout
    for text in advice.values():
        assert text not in tester.stdout + tester.stderr


def test_authors_can_tell_whether_they_hold_the_same_contract(tmp_path: Path) -> None:
    def held(contract: dict[str, Any], role: str) -> str:
        text = run(tmp_path, contract, "brief", "--role", role).stdout
        found = re.search(r"\b[0-9a-f]{12}\b", text)
        assert found
        return found.group()

    original = held(CONTRACT, "tester")
    assert held(CONTRACT, "coder") == original
    # New guidance is not a new contract; a new failure is.
    assert held(edited(lambda c: c["guidance"].clear()), "coder") == original
    changed = edited(lambda c: c["components"][0]["operations"][0]["fails"].append(
        {"when": "the reader is barred", "result": "refused"}))
    assert held(changed, "coder") == held(changed, "tester") != original


def _two_owners(c: dict[str, Any]) -> None:
    c["components"][1]["owns"].append("Who holds  a copy")


def _two_results(c: dict[str, Any]) -> None:
    c["components"][0]["operations"][0]["fails"].append(
        {"when": "The copy  is out.", "result": "a loan is issued"})


def _circle(c: dict[str, Any]) -> None:
    c["components"][1]["uses"].append("loans")


def _unprotected(c: dict[str, Any]) -> None:
    c["constraints"][0]["severity"] = "should"


@pytest.mark.parametrize(("change", "names"), [
    (lambda c: c["done_when"].clear(), ["done_when"]),
    (lambda c: c["questions"].append("May a reader hold two?"), ["May a reader hold two?"]),
    (lambda c: c.update(outcome="  "), ["outcome"]),
    (lambda c: c["constraints"][0].update(violation="TBD"), ["violation", "TBD"]),
    (lambda c: c["constraints"][0]["applies_to"].append("desk"), ["C1", "desk"]),
    (lambda c: c["done_when"][0].update(id="C1"), ["C1"]),
    (_two_owners, ["who holds a copy", "loans", "catalog"]),
    (_two_results, ["loans.borrow", "the copy is out"]),
    (lambda c: c["out_of_scope"].append(c["done_when"][0]["statement"]), ["D1", "out of scope"]),
    (_circle, ["loans -> catalog -> loans"]),
    (_unprotected, ["loans", "Critical"]),
    (lambda c: c["components"][0]["uses"].append("mailer"), ["loans", "mailer"]),
    (lambda c: c["components"][1]["operations"].clear(), ["loans", "catalog"]),
    (lambda c: c["components"][1]["operations"][0].pop("cannot_fail"), ["catalog.count"]),
    (lambda c: c["components"][1].update(name="loans"), ["loans"]),
])
def test_a_gap_is_named_and_no_author_gets_the_contract(
        tmp_path: Path, change: Any, names: list[str]) -> None:
    broken = edited(change)
    result = run(tmp_path, broken, "check")
    assert result.returncode == 1
    assert [name for name in names if name not in result.stderr] == []
    brief = run(tmp_path, broken, "brief", "--role", "coder")
    assert (brief.returncode, brief.stdout) == (1, "")


@pytest.mark.parametrize("contract", [
    "{not json",
    "[]",
    '{"schema": "work-contract/1", "schema": "work-contract/1"}',
    edited(lambda c: c.update(schema="work-contract/2")),
    edited(lambda c: c.pop("questions")),
    # A misspelled key must not be dropped in silence.
    edited(lambda c: c["constraints"][0].update(violaton="x")),
    edited(lambda c: c["components"][0].update(owns="who holds a copy")),
    edited(lambda c: c["components"][0].update(criticality="Important")),
    edited(lambda c: c["components"][0]["operations"][0]["fails"].append("it breaks")),
])
def test_a_file_that_is_not_a_contract_is_refused(tmp_path: Path, contract: Any) -> None:
    result = run(tmp_path, contract, "check")
    assert result.returncode == 2
    assert result.stderr and "Traceback" not in result.stderr


def test_the_documented_example_is_a_usable_contract(tmp_path: Path) -> None:
    """People copy the example; one that the tool refuses would teach the wrong shape."""
    text = (ROOT / "docs" / "standards" / "CONTRACTS.md").read_text(encoding="utf-8")
    example = re.search(r"```json\n(.*?)```", text, re.S)
    assert example
    result = run(tmp_path, example.group(1), "check")
    assert result.returncode == 0, result.stderr
