"""U-chiron-3694-1 regression. A wait belongs to one item, even in a reordered batch."""

from random import Random

import pytest

from factory_core.engagement import Item, Routing, route

SCHEDULED_REASON = (
    "genuine impasse: no role knows what needs doing; sent to the human, and only this item waits"
)


@pytest.mark.parametrize("seed", range(10))
def test_postcard_schedule_orders(seed: int) -> None:
    """Catch a notification that denies the wait, or a wait that leaks to the next slot."""
    tie = Item(False, True, impasse=True)
    listed_slot = Item(True, True)
    # The ticket gives the scheduled message verbatim. For the other routes check
    # the explanation category, including how each genuine impasse is handled.
    cases = (
        ("scheduled", tie, "notify-channel", SCHEDULED_REASON, True),
        ("scheduled", listed_slot, "decide-locally", "determinable", False),
        ("interactive", tie, "block-for-human", "only this item waits on the human", True),
        ("autonomous", tie, "record-escalation", "nothing leaves the run", False),
    )
    batch = Random(seed).choices(cases, weights=(4, 2, 1, 1), k=50)

    # Finish both orders even when the first scheduled tie exposes the regression.
    failures = []
    for direction, steps in (("forward", batch), ("reverse", reversed(batch))):
        for index, (mode, item, action, explanation, blocks) in enumerate(steps, 1):
            result = route(mode, item)
            step = f"{direction} step {index} ({mode}, {action})"
            if result.action != action:
                failures.append(f"{step} got action {result.action!r}")
            if action == "notify-channel":
                reason_ok = result.reason == explanation
            elif action == "decide-locally":
                reason_ok = result.reason.startswith(explanation)
            else:
                reason_ok = (
                    result.reason.startswith("genuine impasse") and explanation in result.reason
                )
            if not reason_ok:
                failures.append(f"{step} expected {explanation!r}, got {result.reason!r}")
            if result.blocks is not blocks:
                failures.append(f"{step} expected blocks={blocks}, got {result.blocks!r}")
    if failures:
        pytest.fail(f"Seed {seed} had {len(failures)} mismatches. First was {failures[0]}")


@pytest.mark.parametrize(
    ("item", "action", "category", "blocks"),
    [
        (Item(True, True, impasse=True), "decide-locally", "determinable", False),
        (Item(True, False, impasse=True), "decide-locally", "determinable", False),
        (Item(False, False, impasse=True), "decide-locally", "another authority", False),
        (Item(False, True, basis="weak", impasse=True), "notify-channel", SCHEDULED_REASON, True),
        (Item(False, True, basis="weak"), "record-escalation", "weak basis", False),
        (Item(False, True), "record-assumption", "stated basis", False),
    ],
    ids=[
        "known-answer-before-impasse",
        "known-answer-before-ownership",
        "ownership-before-impasse",
        "impasse-before-weak-basis",
        "weak-basis-alone",
        "ordinary-assumption",
    ],
)
def test_scheduled_routing_priority(item: Item, action: str, category: str, blocks: bool) -> None:
    """A claimed tie cannot outrank a known answer or another owner. Risk alone never waits."""
    result = route("scheduled", item)
    assert result.action == action
    assert category in result.reason
    assert result.blocks is blocks


@pytest.mark.parametrize(
    ("action", "blocks"),
    [
        ("notify-channel", True),
        ("block-for-human", True),
        ("decide-locally", False),
        ("record-escalation", False),
        ("record-assumption", False),
    ],
)
def test_routing_wait_depends_on_action(action: str, blocks: bool) -> None:
    """Using the same neutral explanation catches a flag inferred from the word 'waits'."""
    assert Routing(action=action, reason="Postcard slot 7").blocks is blocks
