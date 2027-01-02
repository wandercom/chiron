"""Freshness requires complete, immutable observations even when no checks ran."""

from dataclasses import FrozenInstanceError
from unittest import TestCase

from harness.base_receipt import BaseReceipt, freshness


class TestReceiptBoundaries(TestCase):
    def setUp(self):
        self.saved = dict(
            base="a" * 64,
            head="b" * 64,
            tested_tree="c" * 64,
            command="check all",
            count=8,
            exit_code=0,
        )
        self.current = BaseReceipt(**self.saved)

    def test_empty_runs_still_require_matching_command_and_tree(self):
        for code in (0, 17):
            saved = dict(self.saved, count=0, exit_code=code)
            with self.subTest(exit_code=code, change="none"):
                self.assertEqual(freshness(saved, BaseReceipt(**saved)), "fresh")
            for field, value in (("command", "check one"), ("tested_tree", "d" * 64)):
                with self.subTest(exit_code=code, change=field):
                    current = BaseReceipt(**{**saved, field: value})
                    self.assertEqual(freshness(saved, current), "stale")

    def test_matching_valid_64_character_ids_are_fresh(self):
        self.assertEqual(freshness(self.saved, self.current), "fresh")

    def test_zero_64_character_id_on_either_side_is_unknown(self):
        for field in ("base", "head", "tested_tree"):
            invalid = {**self.saved, field: "0" * 64}
            with self.subTest(field=field, side="saved"):
                self.assertEqual(freshness(invalid, self.current), "unknown")
            with self.subTest(field=field, side="current"):
                self.assertEqual(freshness(self.saved, BaseReceipt(**invalid)), "unknown")

    def test_missing_current_attribute_is_unknown(self):
        object.__delattr__(self.current, "command")
        self.assertEqual(freshness(self.saved, self.current), "unknown")

    def test_extra_current_attribute_is_unknown(self):
        object.__setattr__(self.current, "extra", True)
        self.assertEqual(freshness(self.saved, self.current), "unknown")

    def test_receipt_rejects_field_assignment(self):
        with self.assertRaises(FrozenInstanceError):
            self.current.count = 9
