"""S-chiron-389-1: delayed reviews must never regain a valid round identity."""

import sys
import unittest
from pathlib import Path
from uuid import UUID

# Safe-path discovery adds tests/ but may omit the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from harness.change_set import ChangeSet, Member
finally:
    sys.path.pop(0)


A, B, C = UUID(int=1), UUID(int=2), UUID(int=3)
OLD, NEW, FIXED = "a" * 40, "b" * 40, "c" * 40


def rounds(*generations):
    members = (Member("core", OLD, ready=True), Member("side", FIXED, ready=True))
    return ChangeSet(members, generation_factory=iter(generations).__next__)


class GenerationTests(unittest.TestCase):
    def test_immediate_reuse(self):
        original = rounds(A, A)
        with self.assertRaises(ValueError):
            original.advance("core", NEW, [])

    def test_older_reuse(self):
        original = rounds(A, B, A)
        advanced = original.advance("core", NEW, [])
        self.assertEqual(advanced.generation, B)
        with self.assertRaises(ValueError):
            advanced.reopen_review("side")

    def test_explicit_non_uuid(self):
        members = (Member("core", OLD),)
        with self.assertRaises(ValueError):
            ChangeSet(members, generation=str(A))

    def test_factory_non_uuid(self):
        with self.assertRaises(ValueError):
            rounds(str(A))

    def assert_round(self, group, generation, core_commit, core_ready, side_ready):
        self.assertEqual(group.generation, generation)
        self.assertCountEqual(
            [(m.name, m.commit, m.generation, m.ready) for m in group.members],
            [
                ("core", core_commit, generation, core_ready),
                ("side", FIXED, generation, side_ready),
            ],
        )

    def test_round_snapshots(self):
        """A replaced factory, unbound member or rewritten snapshot changes these rows."""
        original = rounds(A, B, C)
        self.assert_round(original, A, OLD, True, True)

        advanced = original.advance("core", NEW, [])
        self.assert_round(advanced, B, NEW, False, True)
        self.assert_round(original, A, OLD, True, True)

        reopened = advanced.reopen_review("side")
        self.assert_round(reopened, C, NEW, False, False)
        self.assert_round(advanced, B, NEW, False, True)
        self.assert_round(original, A, OLD, True, True)
