"""U-chiron-3896-1 regression for what a terminal failure can claim.

The ticket specifies both candidate messages. The earlier dispositions below
characterize the public baseline at 7ff2ab9c7926 for the preservation checks.
Only the recorded phase can establish completion in a required lifecycle.
"""

from itertools import combinations
from random import Random

import pytest

from factory_runtime.failure_classification import FailureCapsule, classify_terminal_failure

STARTED = (
    "coder",
    "candidate-failed-acceptance",
    "Behavior started without a recorded completion. "
    "The candidate did not satisfy Validator acceptance.",
)
COMPLETED = (
    "coder",
    "candidate-failed-acceptance",
    "The sealed oracle completed and the candidate did not satisfy Validator acceptance.",
)
NO_RESULT = (
    "validator-harness",
    "validator-acceptance-not-recorded",
    "Author outputs were not followed by a recorded Validator acceptance result.",
)
NO_TESTER = (
    "tester",
    "tester-receipt-missing",
    "Tester did not produce a valid completed receipt for this attempt.",
)
NO_CODER = (
    "coder",
    "coder-receipt-missing",
    "Coder did not produce a valid completed receipt for this attempt.",
)
SETUP = (
    "validator-harness",
    "acceptance-setup-not-reached",
    "The Validator-owned acceptance topology did not reach a recorded behavioral phase.",
)
NONZERO = (
    "validator-harness",
    "validator-caller-nonzero-exit",
    "The Validator caller ended nonzero after recording an incomplete terminal result.",
)
TIMEOUT = (
    "validator-harness",
    "runner-invocation-timeout",
    "The Validator-owned runner exceeded its declared invocation time limit.",
)

# For a failed terminal report with a required lifecycle, the first applicable
# row wins, regardless of the order in which the evidence arrived.
WORKSHEET_PRIORITY = (
    ("validator_result_present", False, NO_RESULT),
    ("tester_receipt_present", False, NO_TESTER),
    ("coder_receipt_present", False, NO_CODER),
    ("acceptance_phase", "tester-connected", SETUP),
    ("caller_returncode", 7, NONZERO),
    ("acceptance_phase", "behavior-started", STARTED),
    ("acceptance_phase", "behavior-complete", COMPLETED),
)


def _worksheet(**changes) -> dict:
    return {
        "final": {"status": "runtime-terminal", "passed": False},
        "caller_returncode": 0,
        "caller_stdout": "",
        "caller_stderr": "",
        "validator_result_present": True,
        "coder_receipt_present": True,
        "tester_receipt_present": True,
        "acceptance_lifecycle_required": True,
        "acceptance_phase": "behavior-started",
        **changes,
    }


def _fields(capsule: FailureCapsule) -> tuple[str, str, str]:
    return capsule.owner, capsule.code, capsule.summary


@pytest.mark.parametrize(
    "invocation",
    [{}, {"invocation_termination_reason": "completed"}],
    ids=["exact-reproduction", "caller-completed"],
)
def test_required_start_cannot_claim_completion(invocation) -> None:
    assert _fields(classify_terminal_failure(**_worksheet(**invocation))) == STARTED


def test_default_optional_lifecycle_keeps_the_original_display() -> None:
    row = _worksheet()
    del row["acceptance_lifecycle_required"], row["acceptance_phase"]
    assert _fields(classify_terminal_failure(**row)) == COMPLETED


@pytest.mark.parametrize(
    ("required", "phase"),
    [
        (True, "behavior-complete"),
        (False, None),
        (False, "tester-connected"),
        (False, "behavior-started"),
        (False, "behavior-complete"),
    ],
)
def test_completed_and_optional_lifecycles_keep_the_original_display(required, phase) -> None:
    row = _worksheet(acceptance_lifecycle_required=required, acceptance_phase=phase)
    assert _fields(classify_terminal_failure(**row)) == COMPLETED


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"validator_result_present": False}, NO_RESULT),
        ({"acceptance_phase": None}, SETUP),
        ({"caller_returncode": 1, "invocation_termination_reason": "exit-nonzero"}, NONZERO),
        (
            {"final": None, "validator_result_present": False},
            (
                "validator-harness",
                "caller-missing-terminal-report",
                "The Validator caller ended without writing a terminal report.",
            ),
        ),
        (
            {"final": {"status": "runtime-exception"}, "caller_returncode": 1},
            (
                "validator-harness",
                "validator-caller-exception",
                "The Validator caller raised before it could complete the attempt protocol.",
            ),
        ),
        ({"caller_returncode": 124, "invocation_termination_reason": "wall-limit"}, TIMEOUT),
        (
            {
                "final": None,
                "caller_returncode": 124,
                "invocation_termination_reason": "idle-limit",
            },
            TIMEOUT,
        ),
        (
            {"caller_returncode": 1, "invocation_termination_reason": "output-limit"},
            (
                "validator-harness",
                "runner-invocation-output-limit",
                "The Validator-owned runner exceeded its declared output limit.",
            ),
        ),
    ],
)
def test_earlier_failures_outrank_the_phase_summary(changes, expected) -> None:
    assert _fields(classify_terminal_failure(**_worksheet(**changes))) == expected


def _check_history(rows: list[dict]) -> None:
    # Keep both the original fields and the returned objects. A reused capsule
    # could look correct at the time of each call while rewriting past results.
    history = []
    for row in rows:
        expected = next(value for key, fact, value in WORKSHEET_PRIORITY if row[key] == fact)
        capsule = classify_terminal_failure(**row)
        history.append((capsule, _fields(capsule), expected))

    for step, (capsule, original, _) in enumerate(history):
        assert _fields(capsule) == original, f"Earlier call {step} changed for {rows[step]}"
    for step, (_, original, expected) in enumerate(history):
        assert original == expected, f"Call {step} with {rows[step]}"


@pytest.mark.parametrize(
    ("initial_phase", "new_phase"),
    [
        ("tester-connected", "behavior-started"),
        ("behavior-started", "behavior-complete"),
    ],
)
def test_opposite_and_joint_fills_preserve_earlier_summaries(initial_phase, new_phase) -> None:
    filled = _worksheet(acceptance_phase=new_phase)
    blanks = {
        "validator_result_present": False,
        "tester_receipt_present": False,
        "coder_receipt_present": False,
        "acceptance_phase": initial_phase,
        "caller_returncode": 7,
    }
    rows = []
    for fields in (*combinations(blanks, 2), tuple(blanks)):
        initial = filled | {key: blanks[key] for key in fields}
        for order in (fields, reversed(fields)):
            row = initial
            rows.append(row)
            for key in order:
                row = row | {key: filled[key]}
                rows.append(row)
        joint = {key: filled[key] for key in fields}
        rows.extend((initial, initial | joint))
    _check_history(rows)


@pytest.mark.parametrize("seed", [0, 1, 2, 4, 5, 7, 8, 9, 10, 11])
def test_weighted_worksheet_fills_and_margin_words(seed: int) -> None:
    rng = Random(seed)
    row = _worksheet()
    actions = (
        (4, {"acceptance_phase": "behavior-started"}),
        (3, {"acceptance_phase": "behavior-complete"}),
        (1, {"acceptance_phase": "tester-connected"}),
        (2, {"validator_result_present": False}),
        (3, {"validator_result_present": True}),
        (1, {"tester_receipt_present": False}),
        (1, {"coder_receipt_present": False}),
        (2, {"tester_receipt_present": True}),
        (2, {"coder_receipt_present": True}),
        (2, {"validator_result_present": True, "acceptance_phase": "behavior-complete"}),
        (1, {"caller_returncode": 7}),
        (2, {"caller_returncode": 0}),
        (2, _worksheet()),
    )
    margin_words = (
        STARTED[2],
        COMPLETED[2],
        "behavior-complete sealed oracle completed",
        "behavior-started without a recorded completion",
        "runtime-exception idle-limit missing receipt",
        "direnv coding_agent launch environment unavailable",
    )
    weights, fills = zip(*actions, strict=True)
    rows = []
    for fill in rng.choices(fills, weights=weights, k=50):
        row = row | fill
        out, err = rng.sample(margin_words, 2)
        stdout, stderr = {"caller_stdout": out}, {"caller_stderr": err}
        rows.extend((row, row | stdout, row | stderr, row | stdout | stderr))
    _check_history(rows)
