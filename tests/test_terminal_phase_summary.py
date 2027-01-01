"""U-chiron-3896-1 regression for what a terminal failure can claim.

The ticket specifies both candidate messages and requires the earlier
dispositions from 7ff2ab9c7926 to stay unchanged. Only the recorded phase
can establish completion in a required lifecycle. Caller output and the
order in which the evidence arrives must never change that decision.
"""

from itertools import chain, combinations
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
OUTPUT_LIMIT = (
    "validator-harness",
    "runner-invocation-output-limit",
    "The Validator-owned runner exceeded its declared output limit.",
)
MISSING_REPORT = (
    "validator-harness",
    "caller-missing-terminal-report",
    "The Validator caller ended without writing a terminal report.",
)
EXCEPTION = (
    "validator-harness",
    "validator-caller-exception",
    "The Validator caller raised before it could complete the attempt protocol.",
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
    fields = capsule.owner, capsule.code, capsule.summary
    # The public failure receipt must convey the same diagnosis as the capsule.
    document = capsule.document()
    assert (document["owner"], document["code"], document["summary"]) == fields
    return fields


@pytest.mark.parametrize(
    "invocation",
    [{}, {"invocation_termination_reason": "completed"}],
    ids=["exact-reproduction", "caller-completed"],
)
def test_required_start_cannot_claim_completion(invocation) -> None:
    assert _fields(classify_terminal_failure(**_worksheet(**invocation))) == STARTED


@pytest.mark.parametrize(
    ("lifecycle", "expected"),
    [
        ({}, COMPLETED),
        ({"acceptance_phase": "behavior-started"}, COMPLETED),
        ({"acceptance_lifecycle_required": True}, SETUP),
        ({"acceptance_lifecycle_required": True, "acceptance_phase": None}, SETUP),
    ],
    ids=["defaults", "start-only", "required-without-phase", "required-null-phase"],
)
def test_only_a_required_lifecycle_needs_phase_evidence(lifecycle, expected) -> None:
    row = _worksheet()
    del row["acceptance_lifecycle_required"], row["acceptance_phase"]
    assert _fields(classify_terminal_failure(**row, **lifecycle)) == expected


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
    ("required", "phase"),
    [(True, "behavior-started"), (True, "behavior-complete"), (False, "behavior-started")],
    ids=["required-start", "required-completion", "optional-start"],
)
@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        pytest.param({"validator_result_present": False}, NO_RESULT, id="missing-result"),
        pytest.param({"tester_receipt_present": False}, NO_TESTER, id="missing-tester"),
        pytest.param({"coder_receipt_present": False}, NO_CODER, id="missing-coder"),
        pytest.param(
            {"caller_returncode": 1, "invocation_termination_reason": "exit-nonzero"},
            NONZERO,
            id="nonzero",
        ),
        pytest.param(
            {"final": None, "validator_result_present": False},
            MISSING_REPORT,
            id="missing-report-before-missing-result",
        ),
        pytest.param(
            {"final": {"status": "runtime-exception"}, "caller_returncode": 1},
            EXCEPTION,
            id="exception-before-nonzero",
        ),
        pytest.param(
            {"final": {"status": "runtime-exception"}, "validator_result_present": False},
            EXCEPTION,
            id="exception-before-missing-result",
        ),
        pytest.param(
            {"caller_returncode": 124, "invocation_termination_reason": "wall-limit"},
            TIMEOUT,
            id="wall-limit",
        ),
        pytest.param(
            {
                "final": None,
                "caller_returncode": 124,
                "invocation_termination_reason": "idle-limit",
            },
            TIMEOUT,
            id="idle-limit-before-missing-report",
        ),
        pytest.param(
            {"caller_returncode": 1, "invocation_termination_reason": "output-limit"},
            OUTPUT_LIMIT,
            id="output-limit",
        ),
        pytest.param(
            {
                "final": None,
                "caller_returncode": 124,
                "invocation_termination_reason": "output-limit",
            },
            OUTPUT_LIMIT,
            id="output-limit-before-missing-report",
        ),
    ],
)
def test_earlier_failures_outrank_the_phase_summary(required, phase, changes, expected) -> None:
    row = _worksheet(acceptance_lifecycle_required=required, acceptance_phase=phase, **changes)
    assert _fields(classify_terminal_failure(**row)) == expected


def _check_history(rows: list[dict]) -> None:
    # Keep both the original fields and the returned objects. A reused capsule
    # could look correct at the time of each call while rewriting past results.
    history = []
    for row in rows:
        expected = next(value for key, fact, value in WORKSHEET_PRIORITY if row[key] == fact)
        terminal = row["final"].copy()
        capsule = classify_terminal_failure(**row)
        assert row["final"] == terminal, "Classification rewrote the terminal evidence"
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
    """Filling the same gaps together or in either order must give the same diagnosis."""
    filled = _worksheet(acceptance_phase=new_phase)
    blanks = {
        "validator_result_present": False,
        "tester_receipt_present": False,
        "coder_receipt_present": False,
        "acceptance_phase": initial_phase,
        "caller_returncode": 7,
    }
    # Include three- and four-way conflicts so no priority depends on a lucky seed.
    groups = (combinations(blanks, size) for size in range(2, len(blanks) + 1))
    rows = []
    for fields in chain.from_iterable(groups):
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
    """Misleading words in either stream must never override the recorded evidence."""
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
