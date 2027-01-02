"""U-chiron-3761-1 regression. Only a worksheet's selector chooses its thresholds."""

import sys
from decimal import Decimal
from fractions import Fraction
from random import Random

import pytest

from factory_core.comprehensiveness import (
    ComprehensivenessGate,
    ConditionalSpec,
    SubstanceRequirement,
    SubstanceSpec,
)

# Round 3. Spell out the digits so the oracle never needs Python's limited str(10**4300).
_LARGE_DECIMAL = "1" + "0" * 4300
_LARGE_NEIGHBOR = "1" + "0" * 4299 + "1"
_LARGE_NEGATIVE = "-1" + "0" * 4299 + "7"


def _worksheet_gate(*conditions: ConditionalSpec) -> ComprehensivenessGate:
    return ComprehensivenessGate.from_requirements(
        [
            SubstanceRequirement(field, field, conditional_specs=conditions)
            for field in ("wing", "tail")
        ]
    )


@pytest.mark.parametrize(("first", "second"), [(1, 2), ("1", "2")], ids=["numeric", "text"])
def test_paired_worksheets(first: int | str, second: int | str) -> None:
    """Done 1–2. Falling back for category 2 would accept both two-token rows."""
    gate = _worksheet_gate(
        ConditionalSpec("kind", "1", SubstanceSpec(min_tokens=2)),
        ConditionalSpec("kind", "2", SubstanceSpec(min_tokens=3)),
    )
    a = {"kind": first, "wing": "Fold wing", "tail": "Lock tab"}
    b = dict(a, kind=second)
    expected = [
        {"verdict": "comprehensive", "gaps": []},
        {
            "verdict": "needs_info",
            "gaps": [{"rule_id": "wing", "detail": ""}, {"rule_id": "tail", "detail": ""}],
        },
    ]
    assert [gate.evaluate(row).to_dict() for row in (a, b)] == expected
    assert [gate.evaluate(row).to_dict() for row in (b, a)] == expected[::-1]


@pytest.mark.parametrize(
    ("selectors", "expected"),
    [
        pytest.param({"style": "plain", "kind": 0}, (5, 2), id="integer-zero"),
        pytest.param({"style": "plain", "kind": " 0\t"}, (5, 2), id="text-zero"),
        pytest.param({"style": "plain", "kind": -0.0}, (8, 3), id="negative-zero"),
        pytest.param({"style": " PLAIN ", "kind": 0.0}, (4, 1), id="later-field"),
        pytest.param({"kind": 0.0}, (6, 2), id="base"),
    ],
)
def test_spec_for_distinguishes_equal_numbers_by_spelling(
    selectors: dict[str, object], expected: tuple[int, int]
) -> None:
    """Done 1. Numeric equality or worksheet key order would select the wrong thresholds."""
    # 0, -0.0 and 0.0 compare equal in Python. Only the first two spellings have a rule.
    requirement = SubstanceRequirement(
        "fold",
        "wing",
        spec=SubstanceSpec(min_chars=6, min_tokens=2),
        conditional_specs=(
            ConditionalSpec("kind", " 0 ", SubstanceSpec(min_chars=5, min_tokens=2)),
            ConditionalSpec("kind", "-0.0", SubstanceSpec(min_chars=8, min_tokens=3)),
            ConditionalSpec("style", "Plain", SubstanceSpec(min_chars=4, min_tokens=1)),
        ),
    )
    selected = requirement.spec_for(selectors)
    assert (selected.min_chars, selected.min_tokens) == expected


@pytest.mark.parametrize("value", [10**4300, _LARGE_DECIMAL], ids=["integer", "text"])
@pytest.mark.parametrize(
    ("label", "expected"),
    [
        pytest.param("0", {"verdict": "comprehensive", "gaps": []}, id="short"),
        pytest.param(_LARGE_NEIGHBOR, {"verdict": "comprehensive", "gaps": []}, id="last-digit"),
        pytest.param(
            _LARGE_DECIMAL,
            {"verdict": "needs_info", "gaps": [{"rule_id": "wing", "detail": ""}]},
            id="exact",
        ),
    ],
)
def test_oversized_integer_selector(
    value: int | str, label: str, expected: dict[str, object]
) -> None:
    """A 4,301-digit selector must not raise, lose precision or change Python's digit limit."""
    limit = sys.get_int_max_str_digits()
    gate = _worksheet_gate(ConditionalSpec("token_budget", label, SubstanceSpec(min_tokens=3)))
    row = {"token_budget": value, "wing": "Fold wing", "tail": "Lock the tab"}
    actual = gate.evaluate(row).to_dict()
    assert sys.get_int_max_str_digits() == limit
    assert actual == expected


@pytest.mark.parametrize(
    ("value", "label", "near_miss"),
    [
        pytest.param(Fraction(0, 7), "0", "0/1", id="zero"),
        pytest.param(Fraction(6, 8), "3/4", "0.75", id="reduced"),
        pytest.param(
            Fraction(10**4300, 3),
            f"{_LARGE_DECIMAL}/3",
            f"{_LARGE_NEIGHBOR}/3",
            id="large-numerator",
        ),
        pytest.param(
            Fraction(1, 10**4300),
            f"1/{_LARGE_DECIMAL}",
            f"1/{_LARGE_NEIGHBOR}",
            id="large-denominator",
        ),
        # Doubling both parts preserves the number but changes the selector text.
        pytest.param(
            Fraction(1, 10**4300),
            f"1/{_LARGE_DECIMAL}",
            "2/2" + "0" * 4300,
            id="unreduced-label",
        ),
        # Cancel the common factor of two. The remaining denominator has only
        # factors of two and five, so the numerator ending in seven is coprime.
        pytest.param(
            Fraction(-2 * (10**4300 + 7), 2 * 10**4300),
            f"{_LARGE_NEGATIVE}/{_LARGE_DECIMAL}",
            f"{_LARGE_NEGATIVE[1:]}/{_LARGE_DECIMAL}",
            id="large-negative-reduced",
        ),
        pytest.param(
            Fraction(2 * 10**4300, 2),
            _LARGE_DECIMAL,
            f"{_LARGE_DECIMAL}/1",
            id="large-whole",
        ),
    ],
)
def test_fraction_selector_matches_exactly(value: Fraction, label: str, near_miss: str) -> None:
    """Round 3. Rounding, losing a sign or appending /1 would select the wrong threshold."""
    limit = sys.get_int_max_str_digits()
    near_miss_condition = ConditionalSpec("kind", near_miss, SubstanceSpec(min_tokens=4))
    fallback_gate = _worksheet_gate(near_miss_condition)
    conditions = (
        near_miss_condition,
        ConditionalSpec("kind", f" {label}\t", SubstanceSpec(min_tokens=3)),
    )
    gate = ComprehensivenessGate.from_requirements(
        [
            SubstanceRequirement(
                field, field, spec=SubstanceSpec(min_tokens=minimum), conditional_specs=conditions
            )
            for field, minimum in (("wing", 2), ("tail", 4))
        ]
    )
    # Without an exact match the default accepts both descriptions. On the custom
    # gate the base rejects only tail, a false match rejects both, and the exact
    # three-token minimum rejects only wing.
    expected = {"verdict": "needs_info", "gaps": [{"rule_id": "wing", "detail": ""}]}
    for kind in (label, value):
        row = {"kind": kind, "wing": "Fold wing", "tail": "Lock the tab"}
        fallback = fallback_gate.evaluate(row.copy()).to_dict()
        assert sys.get_int_max_str_digits() == limit
        assert fallback == {"verdict": "comprehensive", "gaps": []}, type(kind).__name__
        actual = gate.evaluate(row).to_dict()
        assert sys.get_int_max_str_digits() == limit
        assert actual == expected, type(kind).__name__


@pytest.mark.parametrize(
    ("label", "kind"),
    [
        ("0", 0),
        ("0", "0"),
        ("0.0", 0.0),
        ("0.0", " 0.0 "),
        ("-0.0", -0.0),
        ("-0.0", " -0.0 "),
        ("-7", -7),
        ("-7", "-7"),
        ("2.5", 2.5),
        ("2.5", "\t2.5 "),
        ("1E+20", 1e20),
        ("1E+20", " 1e+20 "),
        # Decimal keeps the trailing zero and writes an uppercase E before case folding.
        ("1.20e+8", Decimal("1.20E+8")),
        ("1.20e+8", " 1.20E+8 "),
        # Beyond the digit limit, retain both the sign and the final nonzero digit.
        pytest.param(_LARGE_NEGATIVE, -(10**4300 + 7), id="large-negative"),
        pytest.param(_LARGE_NEGATIVE, _LARGE_NEGATIVE, id="large-negative-text"),
        ("groß", " GROSS\t"),
        ("GROSS", " groß "),
    ],
    ids=repr,
)
def test_first_normalized_match_and_reversed_gap_order(
    label: str, kind: int | float | Decimal | str
) -> None:
    """Done 1–2. Taking the weakest or strongest match moves the three-token boundary."""
    conditions = (
        ConditionalSpec("category", f" {label} ", SubstanceSpec(min_tokens=3)),
        ConditionalSpec("category", label, SubstanceSpec(min_tokens=2)),
        ConditionalSpec("category", f"\t{label}", SubstanceSpec(min_tokens=4)),
    )
    gate = ComprehensivenessGate.from_requirements(
        [
            SubstanceRequirement("lock", "tail", detail="Tab", conditional_specs=conditions),
            SubstanceRequirement("fold", "wing", detail="Crease", conditional_specs=conditions),
        ]
    )
    row = {"category": kind, "wing": "Fold wing", "tail": "Lock tab"}
    assert gate.evaluate(row).to_dict() == {
        "verdict": "needs_info",
        "gaps": [{"rule_id": "lock", "detail": "Tab"}, {"rule_id": "fold", "detail": "Crease"}],
    }
    assert gate.evaluate(dict(row, tail="Lock the tab")).to_dict() == {
        "verdict": "needs_info",
        "gaps": [{"rule_id": "fold", "detail": "Crease"}],
    }


@pytest.mark.parametrize(
    "selector",
    [
        pytest.param({}, id="missing"),
        pytest.param({"kind": 8}, id="unlisted"),
        pytest.param({"kind": "02"}, id="leading-zero"),
        pytest.param({"kind": 2.0}, id="decimal"),
        pytest.param({"kind": True}, id="true"),
        pytest.param({"kind": False}, id="false"),
        pytest.param({"kind": 10**4300}, id="large-integer"),
        pytest.param({"kind": Fraction(10**4300, 3)}, id="large-numerator"),
        pytest.param({"kind": Fraction(1, 10**4300)}, id="large-denominator"),
    ],
)
def test_unmatched_and_boolean_selectors_use_base_spec(selector: dict[str, object]) -> None:
    """Done 1 and round 3. Unmatched numbers and booleans must still enforce two tokens."""
    limit = sys.get_int_max_str_digits()
    conditions = tuple(
        ConditionalSpec("kind", label, SubstanceSpec(min_tokens=3))
        for label in ("0", "1", "2", "true", "false")
    )
    gate = ComprehensivenessGate.from_requirements(
        [
            SubstanceRequirement(
                field, field, spec=SubstanceSpec(min_tokens=2), conditional_specs=conditions
            )
            for field in ("wing", "tail")
        ]
    )
    row = {**selector, "wing": "Fold", "tail": "Lock tab"}
    actual = gate.evaluate(row).to_dict()
    assert sys.get_int_max_str_digits() == limit
    assert actual == {
        "verdict": "needs_info",
        "gaps": [{"rule_id": "wing", "detail": ""}],
    }


@pytest.mark.parametrize(
    "description",
    [
        123456,
        2.5,
        Fraction(3, 4),
        pytest.param(10**4300, id="large-integer"),
        pytest.param(Fraction(1, 10**4300), id="large-denominator"),
        True,
        ["Fold", "wing"],
        None,
    ],
)
def test_non_string_descriptions_are_rejected(description: object) -> None:
    """Done 1. Stringifying the whole submission could turn invalid descriptions into words."""
    gate = _worksheet_gate(ConditionalSpec("kind", "0", SubstanceSpec(min_chars=1, min_tokens=1)))
    row = {"kind": 0, "wing": description, "tail": "Latch"}
    assert gate.evaluate(row).to_dict() == {
        "verdict": "needs_info",
        "gaps": [{"rule_id": "wing", "detail": ""}],
    }


@pytest.mark.parametrize("seed", range(10))
def test_worksheet_orders(seed: int) -> None:
    """Done 1–3. Reusing a prior category or counting an optional note would change a gap."""
    gate = _worksheet_gate(
        ConditionalSpec("kind", "0", SubstanceSpec(min_chars=5, min_tokens=1)),
        ConditionalSpec("kind", "1", SubstanceSpec(min_tokens=2)),
        ConditionalSpec("kind", "2", SubstanceSpec(min_tokens=3)),
    )
    worksheets = _worksheet_cases()
    Random(seed).shuffle(worksheets)

    # Check all 25 rows twice, even if an early mismatch would hide the reverse replay.
    mismatches = []
    for action, (row, expected) in enumerate(worksheets + worksheets[::-1], start=1):
        original = row.copy()
        actual = gate.evaluate(row).to_dict()
        assert row == original, f"{seed=} {action=} changed the caller's worksheet"
        if actual != expected:
            mismatches.append(f"{action=} {row=} {expected=} {actual=}")
    assert not mismatches, f"{seed=} {len(mismatches)} mismatches, first {mismatches[0]}"


def _worksheet_cases() -> list[tuple[dict[str, object], dict[str, object]]]:
    complete = {"verdict": "comprehensive", "gaps": []}
    wing = {"verdict": "needs_info", "gaps": [{"rule_id": "wing", "detail": ""}]}
    tail = {"verdict": "needs_info", "gaps": [{"rule_id": "tail", "detail": ""}]}
    both = {
        "verdict": "needs_info",
        "gaps": [{"rule_id": "wing", "detail": ""}, {"rule_id": "tail", "detail": ""}],
    }
    # Hand-counted limits. For zero, Fold and Lock have four characters and Latch has five.
    # For one and two, the phrases straddle the two- and three-token minima respectively.
    return [
        ({"kind": 0, "wing": "Fold", "tail": "Lock"}, both),
        ({"kind": "0", "wing": "Fold", "tail": "Lock"}, both),
        ({"kind": " 0 ", "wing": "Fold", "tail": "Latch"}, wing),
        ({"kind": 0, "wing": "Fold", "tail": "Latch", "note": "Ready"}, wing),
        ({"kind": 0, "wing": "Crease", "tail": "Lock"}, tail),
        ({"kind": 0, "wing": "Crease", "tail": "Latch"}, complete),
        ({"kind": 0, "wing": 123456, "tail": "Latch"}, wing),
        ({"kind": 1, "wing": "Fold", "tail": "Lock tab"}, wing),
        ({"kind": "1", "wing": "Fold", "tail": "Lock tab"}, wing),
        ({"kind": 1, "wing": "Fold wing", "tail": "Lock"}, tail),
        ({"kind": " 1 ", "wing": "Fold", "tail": "Lock"}, both),
        ({"kind": 1, "wing": "Fold wing", "tail": "Lock tab"}, complete),
        ({"kind": 1, "wing": "Fold wing", "tail": "Lock tab", "note": ""}, complete),
        ({"kind": 1, "wing": "Fold the wing", "tail": ["Lock", "tab"]}, tail),
        ({"kind": 2, "wing": "Fold wing", "tail": "Lock tab"}, both),
        ({"kind": "2", "wing": "Fold wing", "tail": "Lock tab"}, both),
        ({"kind": 2, "wing": "Fold wing", "tail": "Lock tab", "note": "Fold the wing"}, both),
        ({"kind": 2, "wing": "Fold wing", "tail": "Lock the tab"}, wing),
        ({"kind": " 2 ", "wing": "Fold the wing", "tail": "Lock tab"}, tail),
        ({"kind": 2, "wing": "Fold the wing", "tail": "Lock the tab"}, complete),
        ({"kind": 2, "wing": "Fold the wing", "tail": "Lock the tab", "note": "Ready"}, complete),
        ({"kind": 2, "wing": None, "tail": "Lock the rear tab"}, wing),
        ({"kind": 2, "tail": "Lock tab", "wing": "Fold wing"}, both),
        ({"kind": 9, "wing": "Fold wing", "tail": "Lock tab"}, complete),
        ({"wing": "Fold wing", "tail": "Lock tab"}, complete),
    ]
