"""Regression for U-chiron-3943-1. Only the current pages determine a preview's contents.

The model changes one path in the chosen parent's page map. Its distinct values
are the expected texts, independent of how the snapshot assigns object IDs.
"""

from copy import deepcopy
from random import Random

import pytest

from factory_runtime.git_snapshot import ObjectSnapshot
from factory_runtime.refactor_objects import edited


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(b"Wash\n", b"Wash", id="remove-newline"),
        pytest.param(b"Wash", b"Wash\n", id="add-newline"),
    ],
)
def test_revision_and_restoration_discard_superseded_text(first: bytes, second: bytes) -> None:
    """Neither spelling of Wash may linger after its last page changes."""
    _check_history(
        [
            (0, "page-1.txt", first),
            (1, "page-1.txt", second),
            (2, "page-1.txt", b"Leaf\n"),
        ]
    )


def test_identical_edit_keeps_both_texts_in_a_fresh_mapping() -> None:
    """Repeating an edit must neither lose the shared original nor reuse the inventory."""
    _check_history([(0, "page-1.txt", b"Wash"), (1, "page-1.txt", b"Wash")])


def test_reapplying_original_text_cannot_hide_an_unreferenced_id() -> None:
    """Both pages can still read Leaf while an unused copy remains in the inventory."""
    _check_history([(0, "page-1.txt", b"Leaf\n"), (1, "page-2.txt", b"Leaf\n")])


def test_independent_previews_preserve_their_parent_and_siblings() -> None:
    """A new preview must not inherit another branch's edits or mutate it."""
    _check_history(
        [
            (0, "page-1.txt", b"Wash\n"),
            (0, "page-2.txt", b"Ink"),
            (0, "page-1.txt", b"Wash"),
            (1, "page-1.txt", b"Wash\n"),
        ]
    )


def test_shared_revision_survives_until_its_last_page_changes() -> None:
    """Dropping shared bytes too soon breaks a page. Keeping them too long leaks text."""
    _check_history(
        [
            (0, "page-1.txt", b"Wash\n"),
            (1, "page-2.txt", b"Wash\n"),
            (2, "page-1.txt", b"Wash"),
            (3, "page-2.txt", b"Wash"),
        ]
    )


@pytest.mark.parametrize("seed", range(1, 11))
def test_seeded_edits_preserve_exact_pages_modes_and_history(seed: int) -> None:
    """Catch stale or missing text as pages share, replace and revisit revisions."""
    rng = Random(seed)
    modes = {"page-1.txt": "100644", "page-2.txt": "100755", "page-3.txt": "100644"}
    texts = (b"Leaf\n", b"Leaf", b"Wash\n", b"Wash", b"", b"\n", b"Ink\r\n")
    actions = []
    for step in range(1, 51):
        parent = rng.randrange(step - 1) if step % 5 == 0 else step - 1
        actions.append((parent, rng.choice(tuple(modes)), rng.choice(texts)))
    _check_history(actions, modes)


def _check_history(
    actions: list[tuple[int, str, bytes]], modes: dict[str, str] | None = None
) -> None:
    """Each action names a parent by index, with zero denoting the original pages."""
    if modes is None:
        modes = {"page-1.txt": "100644", "page-2.txt": "100644"}
    original = "1" * 40
    base = ObjectSnapshot(
        None, "0" * 40, modes.copy(), dict.fromkeys(modes, original), {original: b"Leaf\n"}
    )
    snapshots = [base]
    saved = [deepcopy(base)]
    pages = [dict.fromkeys(modes, b"Leaf\n")]
    actual_texts = {}
    expected_texts = {}

    for step, (parent, path, data) in enumerate(actions, 1):
        expected = pages[parent] | {path: data}
        current = edited(snapshots[parent], path, data)

        assert snapshots == saved, f"edit {step} changed an earlier snapshot"
        assert all(current.contents is not old.contents for old in snapshots), step
        assert current.modes == modes, step
        actual = {name: current.contents[oid] for name, oid in current.objects.items()}
        assert actual == expected, step

        # Keep both discrepancies visible when the second edit and restoration fail.
        actual_texts[step] = sorted(set(current.contents.values()))
        expected_texts[step] = sorted(set(expected.values()))
        pages.append(expected)
        snapshots.append(current)
        saved.append(deepcopy(current))

    assert actual_texts == expected_texts
    # A stray ID can carry duplicate bytes and escape a distinct-text check.
    for step, snapshot in enumerate(snapshots[1:], 1):
        assert set(snapshot.contents) == set(snapshot.objects.values()), step
