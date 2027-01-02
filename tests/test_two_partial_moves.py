"""U-chiron-2436-1. Each distinct exact move consumes its own partial source."""

from tests.test_seed_move_orders import BEAN, GAP, IMPORT, PEA, POD, RYE, _compare


def test_two_partial_moves() -> None:
    """Leaving either assigned source eligible would incorrectly hide rye."""
    second = IMPORT * 2 + GAP
    report = _compare(
        {PEA: IMPORT + GAP, BEAN: second},
        {POD: IMPORT + GAP, "beds/vine.ts": second, RYE: IMPORT},
    )
    assert {
        row["identity"]["source_path"]: (row["status"], row["renamed_from"], row["reason"])
        for row in report["differential"]
    } == {
        POD: ("inherited", PEA, None),
        "beds/vine.ts": ("inherited", BEAN, None),
        RYE: ("new", None, None),
    }
