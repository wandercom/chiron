"""Regression for U-chiron-3832-1. Only complete headings can grant a role its cues.

The ticket supplies the errors and sheet format. The edit history owns the ordered
lines for each reader, so the oracle never has to find a heading in the input.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from random import Random
from threading import Barrier

import pytest

from factory_runtime.instruction_control import InstructionControlError, compile_role_contract

ROLES = ("coder", "tester")
TESTER_HEADING = "## Directive — Tester"
HEADING_ERROR = (
    "INVALID_ROLE_CONTRACT",
    "canonical role doctrine headings are missing or duplicated",
)
SheetResult = str | tuple[str, str]


@dataclass(frozen=True)
class Script:
    shared: tuple[str, ...] = ("Scene 4.",)
    coder: tuple[str, ...] = ("Lift prop 5.",)
    tester: tuple[str, ...] = ("Check drop 6.",)
    label: str = "WAIT"
    tester_heading: str = TESTER_HEADING

    def doctrine(self) -> str:
        lines = (
            "## Shared foundation",
            *self.shared,
            "## Directive — Coder",
            f"If prop 4 jams, show [{self.label}].",
            *self.coder,
            self.tester_heading,
            *self.tester,
            "## Directive — Validator",
            "Hold prop 7.",
        )
        return "\n".join(lines) + "\n"

    def expected(self) -> dict[str, SheetResult]:
        # Restoring the heading before clearing the printed marker leaves a duplicate.
        if self.tester_heading != TESTER_HEADING or self.label == TESTER_HEADING:
            return dict.fromkeys(ROLES, HEADING_ERROR)

        foundation = "## Shared foundation\n" + "\n".join(self.shared) + "\n\n"
        return {
            "coder": (
                f"# Factory role contract — Coder\n\n{foundation}"
                f"## Directive — Coder\nIf prop 4 jams, show [{self.label}].\n"
                + "\n".join(self.coder)
                + "\n"
            ),
            "tester": (
                f"# Factory role contract — Tester\n\n{foundation}"
                "## Directive — Tester\n" + "\n".join(self.tester) + "\n"
            ),
        }


VALID = Script().doctrine()


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(
    "doctrine",
    [
        pytest.param(Script(label=TESTER_HEADING, tester_heading="## Outcomes").doctrine(), id="A"),
        pytest.param(Script(tester_heading="### Directive — Tester").doctrine(), id="B"),
        pytest.param(Script(tester_heading="## Outcomes").doctrine(), id="A-with-WAIT"),
        pytest.param(Script(tester_heading=TESTER_HEADING + " notes").doctrine(), id="suffix"),
        pytest.param(Script(tester_heading=" " + TESTER_HEADING).doctrine(), id="indent"),
        pytest.param(
            VALID.replace("## Directive — Coder", "### Directive — Coder"), id="nested-coder"
        ),
        pytest.param(
            VALID.replace("## Directive — Validator", "## Directive — Validator!"),
            id="validator-suffix",
        ),
        pytest.param(VALID + TESTER_HEADING + "\nRepeat drop.\n", id="duplicate-heading"),
        pytest.param(Script(label=TESTER_HEADING).doctrine(), id="duplicate-marker"),
    ],
)
def test_false_or_duplicate_headings_refuse_both_sheets(doctrine: str, role: str) -> None:
    """A partial match or a check of just the requested role would issue a sheet."""
    with pytest.raises(InstructionControlError) as caught:
        compile_role_contract(doctrine_bytes=doctrine.encode("utf-8"), role=role)
    assert (caught.value.code, str(caught.value)) == HEADING_ERROR


@pytest.mark.parametrize("role", ROLES)
def test_directive_before_foundation_is_refused(role: str) -> None:
    """Finding all the headings alone must not make an out-of-order document valid."""
    doctrine = (
        "## Directive — Coder\nLift prop 5.\n"
        "## Shared foundation\nScene 4.\n"
        "## Directive — Tester\nCheck drop 6.\n"
        "## Directive — Validator\nHold prop 7.\n"
    )
    with pytest.raises(InstructionControlError) as caught:
        compile_role_contract(doctrine_bytes=doctrine.encode("utf-8"), role=role)
    assert caught.value.code == "INVALID_ROLE_CONTRACT"


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(
    "label", ["WAIT", "## Outcomes", "Directive — Tester", "## Directive — Test"]
)
def test_restored_sheets_keep_literal_labels_and_only_their_own_cues(label: str, role: str) -> None:
    """Dropping a label, leaking a neighboring cue or changing whitespace breaks the sheet."""
    script = Script(label=label)
    document = compile_role_contract(doctrine_bytes=script.doctrine().encode("utf-8"), role=role)
    assert document["instructions"] == script.expected()[role]


@pytest.mark.parametrize("role", ROLES)
def test_role_ends_at_next_level_two_section(role: str) -> None:
    """Validator can come first. A subheading stays, and an unrelated section ends the cues."""
    doctrine = (
        "## Shared foundation\nScene 4.\n"
        "## Directive — Validator\nHold prop 7.\n"
        "## Directive — Coder\nIf prop 4 jams, show [WAIT].\n### Props\nLift prop 5.\n"
        "## Outcomes\nDrop finished.\n"
        "## Directive — Tester\nCheck drop 6.\n"
    )
    document = compile_role_contract(doctrine_bytes=doctrine.encode("utf-8"), role=role)
    assert document["instructions"] == Script(coder=("### Props", "Lift prop 5.")).expected()[role]


def _actions(rng: Random) -> list[str]:
    # Reach A in both orders and undo through both intermediate states. B is one edit away.
    changes = ["print marker", "remove heading"]
    actions = changes + ["undo", "undo"] + changes[::-1] + ["undo", "undo"]
    actions.extend(["demote heading", "undo"])

    faults = ["move marker", "remove heading", "demote heading", "print marker"]
    rng.shuffle(faults)
    for index, fault in enumerate(faults):
        edits = ["coder cue", "tester cue", "label"]
        rng.shuffle(edits)
        actions.extend(["add scene", *edits, "reverse scenes"])
        actions.extend(["undo" if index % 2 else "repeat", "concurrent"])
        actions.extend([fault, "concurrent", "undo"])
    return actions


def _edit(script: Script, action: str, rng: Random) -> Script:
    number = rng.randrange(10, 100)
    match action:
        case "move marker":
            return replace(script, label=TESTER_HEADING, tester_heading="## Outcomes")
        case "print marker":
            return replace(script, label=TESTER_HEADING)
        case "remove heading":
            return replace(script, tester_heading="## Outcomes")
        case "demote heading":
            return replace(script, tester_heading="### Directive — Tester")
        case "add scene":
            return replace(script, shared=(*script.shared, f"Scene {number}."))
        case "reverse scenes":
            return replace(script, shared=script.shared[::-1])
        case "coder cue":
            return replace(script, coder=(*script.coder, f"Raise curtain {number}."))
        case "tester cue":
            return replace(script, tester=(f"Check rope {number}.", *script.tester))
        case "label":
            return replace(script, label=f"## Cue — {number}")
        case _:
            raise ValueError(action)


def _pick_up(script: Script, action: str, pool: ThreadPoolExecutor) -> dict[str, SheetResult]:
    source = script.doctrine().encode("utf-8")
    start = Barrier(len(ROLES), timeout=5) if action == "concurrent" else None

    def read(role: str) -> SheetResult:
        if start is not None:
            start.wait()
        try:
            document = compile_role_contract(doctrine_bytes=source, role=role)
        except InstructionControlError as error:
            return error.code, str(error)
        assert isinstance(document["instructions"], str)
        return document["instructions"]

    if start is not None:
        return dict(zip(ROLES, pool.map(read, ROLES), strict=True))
    roles = ROLES[::-1] if action == "repeat" else ROLES
    return {role: read(role) for role in roles}


@pytest.mark.parametrize("seed", range(10))
def test_role_sheets_follow_edit_order_and_undo(seed: int) -> None:
    """Reject stale, reordered or cross-role sheets even on repeated or simultaneous pickup."""
    rng = Random(seed)
    actions = _actions(rng)
    assert len(actions) == 50
    history = [Script()]
    failures = []
    with ThreadPoolExecutor(max_workers=len(ROLES)) as pool:
        for step, action in enumerate(actions, start=1):
            if action == "undo":
                history.pop()
            elif action not in ("repeat", "concurrent"):
                history.append(_edit(history[-1], action, rng))

            script = history[-1]
            expected = script.expected()
            actual = _pick_up(script, action, pool)
            if actual != expected:
                failures.append((step, action, expected, actual))

    # Exercise the whole history even on the unfixed formatter.
    if failures:
        step, action, expected, actual = failures[0]
        pytest.fail(
            f"Seed {seed}, {len(failures)} mismatches, first at step {step} ({action})\n"
            f"Expected {expected!r}\nReceived {actual!r}"
        )
