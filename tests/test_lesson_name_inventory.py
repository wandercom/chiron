"""Regression for U-chiron-3959-1. A synchronous copy can hide a missing async name."""

from random import Random
from typing import NamedTuple

import pytest

from sampler import product


class Page(NamedTuple):
    """The ticket's bare names and parse notes are specified independently of the scan."""

    path: str
    source: str
    names: tuple[str, ...] = ()
    note: str | None = None


TILES = Page(
    "tests/test_tiles.py",
    "import unittest\n"
    "class TestTiles(unittest.IsolatedAsyncioTestCase):\n"
    "    async def test_fold(self): assert 2 + 2 == 4\n",
    ("test_fold",),
)
ANGLES = Page(
    "tests/test_angles.py",
    "import unittest\n"
    "class TestAngles(unittest.IsolatedAsyncioTestCase):\n"
    "    async def test_turn(self): assert 90 + 90 == 180\n",
    ("test_turn",),
)
PLAIN_FOLD = Page(
    "tests/test_paper.py",
    "def test_fold(): assert 2 + 2 == 4\n",
    ("test_fold",),
)
SYNC_TURN = Page(
    "tests/test_rotation.py",
    "import unittest\n"
    "class TestRotation(unittest.IsolatedAsyncioTestCase):\n"
    "    def test_turn(self): assert 90 + 90 == 180\n",
    ("test_turn",),
)
MARKS = Page(
    "tests/test_marks.py",
    "import unittest\n"
    "async def test_stamp(): pass\n"
    "class TestMarks(unittest.IsolatedAsyncioTestCase):\n"
    "    async def test_dot(self): pass\n"
    "    async def test_dash(self): pass\n"
    "    async def reset_test_marks(self): pass\n"
    "    def test_line(self): pass\n"
    "raise AssertionError('the inventory executed the page')\n",
    ("test_stamp", "test_dot", "test_dash", "test_line"),
)
HELPERS = Page(
    "tests/test_tools.py",
    "def helper_test_edge(): pass\n"
    "def testable(): pass\n"
    "async def testing(): pass\n"
    "label = 'async def test_label(): pass'\n",
)
TEXT = Page("tests/test_notes.py.txt", "def test_margin(): pass\nasync def test_ink(): pass\n")
# The unclosed list on line 3 invalidates the whole page, even the complete test_border.
DRAFT = Page(
    "tests/test_sketch.py",
    "def test_border(): pass\nasync def test_sketch():\n    marks = [\n",
    note="tests/test_sketch.py can't be parsed ('[' was never closed (<unknown>, line 3))",
)


def assert_inventory(pages: list[Page], step: int = 0) -> None:
    files = {page.path: page.source for page in pages}
    expected = {name for page in pages for name in page.names}
    expected_notes = [page.note for page in pages if page.note is not None]
    notes: list[str] = []
    names = product.test_names(files, notes.append)
    assert isinstance(names, set)
    assert (names, notes) == (expected, expected_notes), f"{step=}, files={tuple(files)}"


@pytest.mark.parametrize(
    ("method", "duplicate"), [(TILES, PLAIN_FOLD), (ANGLES, SYNC_TURN)], ids=["fold", "turn"]
)
def test_async_name_survives_removing_its_sync_duplicate(method: Page, duplicate: Page) -> None:
    """Reversing the files or dropping only the synchronous copy must keep one bare name."""
    assert_inventory([duplicate])
    assert_inventory([duplicate, method])
    assert_inventory([method, duplicate])
    assert_inventory([method])
    assert_inventory([])


def test_interrupted_python_page_loses_its_note_when_repaired(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ignore text copies and helpers, keep scanning past a bad page and never run the code."""
    backup = Page("tests/test_sketch.txt", DRAFT.source)
    repaired = Page(
        DRAFT.path,
        "print('page ran')\ndef test_border(): print('exercise ran')\n",
        ("test_border",),
    )
    assert_inventory([HELPERS, TEXT, DRAFT, PLAIN_FOLD])
    assert_inventory([HELPERS, TEXT, backup, repaired, PLAIN_FOLD])
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4, 5, 6, 7, 8, 20])
def test_each_edit_preserves_the_current_names_and_notes(seed: int) -> None:
    """Catch names or diagnostics that disappear on reorder or linger after removal."""
    rng = Random(seed)
    pages: list[Page] = []
    for step in range(1, 51):
        if len(pages) > 1 and rng.randrange(5) == 0:
            pages.reverse()
        else:
            page = rng.choice((TILES, ANGLES, PLAIN_FOLD, SYNC_TURN, MARKS, HELPERS, TEXT, DRAFT))
            if page in pages:
                pages.remove(page)
            else:
                pages.append(page)
        assert_inventory(pages, step)
