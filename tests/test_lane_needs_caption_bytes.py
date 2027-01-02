"""Caption regression for U-chiron-3884-1, using the ticket's in-memory formatter."""

from collections.abc import Iterator
from random import Random
from unittest import TestCase

from harness import lane_needs

LIMIT = 16_384
NOTICE = "\n[truncated]"
PREFIX_BYTES = LIMIT - len(NOTICE.encode("utf-8"))
LINEN_PREFIX = "Blue linen. " * 1362 + "Leave the raw edge unturned."


class CaptionBytesTests(TestCase):
    def test_complete_instruction_fits_before_notice(self) -> None:
        """Reserving 40 bytes loses the last 28 bytes of this 16,385-byte caption."""
        self.check_caption(LINEN_PREFIX + " Press folds.", LINEN_PREFIX + NOTICE)

    def test_fitting_neighbors_are_unchanged(self) -> None:
        """Truncating at the prefix budget or at exactly the limit changes these captions."""
        for ending in ("", " Press fold", " Press folds", NOTICE):
            caption = LINEN_PREFIX + ending
            with self.subTest(ending=ending):
                self.check_caption(caption, caption)

    def test_blank_captions_raise_needs_error(self) -> None:
        """An empty or whitespace-only caption must never be returned as valid text."""
        for blank in ("", " ", "\t\n ", " " * (LIMIT + 1)):
            with self.subTest(length=len(blank)), self.assertRaises(lane_needs.NeedsError):
                lane_needs._text(blank, "caption")

    def test_seeded_utf8_boundaries(self) -> None:
        """Catch split, skipped or needlessly discarded letters at every byte alignment."""
        for seed in range(10):
            cases = caption_cases(Random(seed))
            for action, (caption, expected) in zip(range(50), cases, strict=True):
                with self.subTest(seed=seed, action=action):
                    self.check_caption(caption, expected)

    def check_caption(self, caption: str, expected: str) -> None:
        actual = lane_needs._text(caption, "caption")
        encoded = actual.encode("utf-8")
        self.assertLessEqual(len(encoded), LIMIT)
        self.assertEqual(encoded, expected.encode("utf-8"))
        self.assertEqual(lane_needs._text(actual, "caption"), actual)
        self.assertEqual(lane_needs._text("Pin the hem.", "caption"), "Pin the hem.")


def caption_cases(rng: Random) -> Iterator[tuple[str, str]]:
    """50 actions per seed, two fitting neighbors plus four endings at 3 + 4 + 5 alignments."""
    for size in (LIMIT - 1, LIMIT):
        caption = sample_text(rng, size)
        yield caption, caption

    for letter in ("é", "布", "𐐷"):
        width = len(letter.encode("utf-8"))
        for room in range(width + 1):
            # Whitespace and decomposed accents in a complete prefix also have to survive.
            for ending in ("", " ", "\n", "e\u0301"):
                size = PREFIX_BYTES - room - len(ending.encode("utf-8"))
                before = sample_text(rng, size) + ending
                caption = before + letter + " Press folds." * rng.randint(1, 64)
                # A partial letter leaves room unused, even with ASCII after it.
                kept = before + letter if room == width else before
                yield caption, kept + NOTICE


def sample_text(rng: Random, byte_count: int) -> str:
    """Build a known byte length from whole letters without truncating a byte string."""
    block = "".join(rng.choices("abcé布𐐷", k=8))
    repeats, extra = divmod(byte_count, len(block.encode("utf-8")))
    return "x" * extra + block * repeats
