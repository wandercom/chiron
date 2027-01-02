"""U-chiron-3788-1 regression for CONTRACTS K8 and ARCHITECTURE A1.

A copied definition is still a gap. Only a different component claiming the
same fact can add an ownership gap. The ticket supplies the guide and messages.
"""

import json
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path

# Safe-path unittest discovery can put only tests/ on the import path.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    from harness.work_contract import gaps, revision
finally:
    sys.path.pop(0)

DUPLICATE = "sketch index: this component is defined more than once"
SHARED = "'sketch numbers' is owned by sketch index and caption list; one fact has one owner (A1)"
SCRIPT = ROOT / "harness" / "work_contract.py"
COMMANDS = (("check",), ("brief", "--role", "coder"), ("brief", "--role", "tester"))


def component(name, purpose, fact):
    return {
        "name": name,
        "purpose": purpose,
        "criticality": "Standard",
        "owns": [fact],
        "uses": [],
        "invariants": [],
        "operations": [],
    }


def guide():
    index = component("sketch index", "Index sketches.", "sketch numbers")
    return {
        "schema": "work-contract/1",
        "outcome": "Write a paper museum guide.",
        "done_when": [
            {"id": "D1", "statement": "Pages appear in order."},
            {"id": "D2", "statement": "Each sketch has a number."},
            {"id": "D3", "statement": "Each caption appears once."},
        ],
        "out_of_scope": [],
        "assumptions": [],
        "questions": [],
        "constraints": [],
        "components": [
            component("contents page", "List pages.", "page order"),
            index,
            deepcopy(index),
            component("caption list", "List captions.", "caption text"),
        ],
        "guidance": [],
    }


def conflict(fact, *names):
    return f"'{fact}' is owned by {' and '.join(names)}; one fact has one owner (A1)"


class TestGuideOwnerNames(unittest.TestCase):
    def assert_gaps(self, document, expected):
        before = deepcopy(document)
        first = deepcopy(gaps(document))
        self.assertEqual(document, before)
        second = gaps(document)
        self.assertEqual(document, before)
        self.assertEqual(first, expected)
        self.assertEqual(second, expected)

    def test_copied_index_only_reports_a_repeated_definition(self):
        self.assert_gaps(guide(), [DUPLICATE])

    def test_caption_list_shares_with_just_one_index_until_the_fact_moves(self):
        document = guide()
        rows = document["components"]
        rows[3]["owns"].append("sketch numbers")
        with self.subTest(stage="both copies claim"):
            self.assert_gaps(document, [DUPLICATE, SHARED])

        rows[1]["owns"].clear()
        with self.subTest(stage="only the later index still claims"):
            self.assert_gaps(document, [DUPLICATE, SHARED])

        rows[2]["owns"].clear()
        with self.subTest(stage="caption list alone owns the numbers"):
            self.assert_gaps(document, [DUPLICATE])

        del rows[2]
        self.assert_gaps(document, [])

    def test_mentions_in_one_definition_neither_create_nor_hide_a_conflict(self):
        document = guide()
        rows = document["components"]
        del rows[2]
        rows[1]["owns"].extend(["sketch numbers", "  Sketch\tNumbers "])
        rows[2]["owns"].extend(["sketchnumbers", "sketch number totals"])
        self.assert_gaps(document, [])
        # No verbatim match across owners. Case and spacing alone cannot hide a claim.
        rows[2]["owns"].extend(["SKETCH   NUMBERS", "SKETCH\tNUMBERS "])
        self.assert_gaps(document, [SHARED])

    def test_equivalent_names_keep_first_spelling_and_respect_word_boundaries(self):
        document = guide()
        document["components"] = [
            component("Sketch Book", "Index sketches.", "sketch numbers"),
            component("sketchbook", "Bind pages.", "sketch numbers"),
            component("  SKETCH\t book ", "Number the sketches.", "sketch numbers"),
        ]
        self.assert_gaps(
            document,
            [
                "Sketch Book: this component is defined more than once",
                conflict("sketch numbers", "Sketch Book", "sketchbook"),
            ],
        )

    def test_reordering_preserves_first_claim_order_per_fact_across_definitions(self):
        document = guide()
        contents, first, later, captions = document["components"]
        contents["owns"].append("sketch numbers")
        captions["owns"].append("sketch numbers")
        later["owns"] = ["  Caption\ttext ", "page order", "sketch numbers"]

        # Page order is mentioned first but challenged last. The first index
        # has no claim on caption text until its second definition.
        document["components"] = [contents, first, captions, later]
        with self.subTest(first="contents page"):
            self.assert_gaps(
                document,
                [
                    DUPLICATE,
                    conflict("page order", "contents page", "sketch index"),
                    conflict("sketch numbers", "contents page", "sketch index", "caption list"),
                    conflict("caption text", "caption list", "sketch index"),
                ],
            )

        document["components"] = [captions, later, contents, first]
        with self.subTest(first="caption list"):
            self.assert_gaps(
                document,
                [
                    DUPLICATE,
                    conflict("caption text", "caption list", "sketch index"),
                    conflict("sketch numbers", "caption list", "sketch index", "contents page"),
                    conflict("page order", "sketch index", "contents page"),
                ],
            )

    def test_seeded_edits_preserve_every_distinct_claim_in_order(self):
        start = time.perf_counter()
        for seed in range(10):
            rng = random.Random(seed)
            document = guide()
            rows = document["components"]
            for step in range(50):
                with self.subTest(seed=seed, edit=step):
                    edit(rows, rng)
                    self.assert_gaps(document, expected_gaps(rows))
        self.assertLess(time.perf_counter() - start, 30)


def edit(rows, rng):
    """Keep all three components available while adding and removing definitions."""
    index = rng.randrange(len(rows))
    row = rows[index]
    names = [r["name"] for r in rows]
    action = rng.randrange(5)
    if action == 0:
        rows.insert(rng.randrange(len(rows) + 1), deepcopy(row))
    elif action == 1 and names.count(row["name"]) > 1:
        rows.pop(index)
    elif action == 2:
        other = rng.choice([i for i, name in enumerate(names) if name != row["name"]])
        rows[index], rows[other] = rows[other], row
    elif action == 3 and row["owns"]:
        row["owns"].pop(rng.randrange(len(row["owns"])))
    else:
        row["owns"].append(rng.choice(["page order", "sketch numbers", "caption text"]))


def expected_gaps(rows):
    """For each fact, ask which names claim it anywhere, in first-claim order.

    Generated edits use canonical words so this model needs no text matching rules.
    """
    names = [row["name"] for row in rows]
    expected = [
        f"{name}: this component is defined more than once"
        for name in dict.fromkeys(names)
        if names.count(name) > 1
    ]
    for fact in dict.fromkeys(fact for row in rows for fact in row["owns"]):
        owners = dict.fromkeys(row["name"] for row in rows if fact in row["owns"])
        if len(owners) > 1:
            expected.append(conflict(fact, *owners))
    return expected


class TestGuideCommands(unittest.TestCase):
    def run_command(self, command, contents, exit_code):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "guide.json"
            if contents is not None:
                path.write_bytes(contents)
                modified = path.stat().st_mtime_ns
            verb, *options = command
            result = subprocess.run(
                [sys.executable, "-B", "-s", SCRIPT, verb, path, *options],
                env={"PATH": os.defpath},
                cwd=directory,
                text=True,
                capture_output=True,
                timeout=5,
            )
            self.assertEqual(result.returncode, exit_code, result)
            self.assertEqual(list(path.parent.iterdir()), [] if contents is None else [path])
            if contents is not None:
                self.assertEqual(path.read_bytes(), contents)
                self.assertEqual(path.stat().st_mtime_ns, modified)
            return result

    def test_check_and_both_briefs_refuse_only_the_remaining_gaps(self):
        document = guide()
        copied = json.dumps(document).encode()
        document["components"][3]["owns"].append("sketch numbers")
        shared = json.dumps(document).encode()
        del document["components"][2]
        document["components"][1]["owns"].clear()
        repaired = json.dumps(document).encode()
        repaired_revision = revision(document)
        self.assertTrue(repaired_revision)

        for command in COMMANDS:
            for contents, expected in [(copied, [DUPLICATE]), (shared, [DUPLICATE, SHARED])]:
                with self.subTest(command=command, gaps=len(expected)):
                    result = self.run_command(command, contents, 1)
                    self.assertEqual(result.stdout, "")
                    summary, *lines = result.stderr.splitlines()
                    self.assertIn("guide.json", summary)
                    self.assertIn(f": {len(expected)} to resolve ", summary)
                    self.assertEqual(lines, [f"- {gap}" for gap in expected])

            with self.subTest(command=command, gaps=0):
                result = self.run_command(command, repaired, 0)
                self.assertEqual(result.stderr, "")
                self.assertIn(repaired_revision, result.stdout)
                if command[0] == "brief":
                    self.assertIn(document["outcome"], result.stdout)
                    self.assertIn("sketch numbers", result.stdout)

    def test_missing_or_malformed_guide_is_an_input_error_without_a_brief(self):
        invalid = guide()
        invalid["components"][2]["owns"] = [None]
        errors = [(None, "read"), (b"{", "JSON"), (json.dumps(invalid).encode(), "owns")]
        for command in COMMANDS:
            for data, reason in errors:
                with self.subTest(command=command, reason=reason):
                    result = self.run_command(command, data, 2)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("guide.json", result.stderr)
                    self.assertIn(reason, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
